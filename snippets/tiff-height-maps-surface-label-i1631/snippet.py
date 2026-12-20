"""Height maps z = h(y, x), one single-plane TIFF per surface, as one zyx label on the planes of the stack the
surfaces were traced in: voxel (z, y, x) is i where surface i (the i-th url, from 1) lies in plane z at (y, x).

The ground truth of Zenodo 6376566 (Zellige, Drosophila pupa) is four float32 OME-TIFF maps of 1200 x 1200
pixels for a raw stack of 51 x 1200 x 1200: each pixel holds the z plane of one surface, 0 where the surface
is absent, and half of the heights lie between two planes (27.5). A height v is plane floor(v + 1/2) - base:
the nearest plane, a height midway between two planes taking the deeper one. 0 and NaN are no surface. Where
two surfaces fall on one voxel the later url keeps it.

Nothing but headers is read at open. A read decodes, once, the strips of each map that hold the rows asked for.
"""
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-height-maps-surface-label-i1631"
AXIS = {"Z": "z", "Q": "z", "I": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}   # tifffile letter -> czyx
JPEG = (6, 7, 34892)     # compressions whose strips are not decoded from their own bytes alone (the page's tables)
NEED = ("the height maps do not say how many z planes their stack has: set params.grid to the url of the TIFF "
        "stack the surfaces lie in (the raw this label pairs with, as the binding's raw entry gives it), or "
        "params.planes to its number of z planes (the z size smoke reports for that raw) where it is not a TIFF")


def _open(url: str, io: IO) -> tuple[tifffile.TiffFile, bool]:
    """The TIFF at `url`, and whether it is read by range; where it cannot be (a deflated zip member, a server
    without Range) it is staged whole."""
    try:
        return tifffile.TiffFile(io.open(url)), True
    except NeedsFetch:
        return tifffile.TiffFile(io.fetch(url)), False


def _states(tif: tifffile.TiffFile, url: str) -> str:
    """The sizes of a file's first series as tifffile gives them, for an error message."""
    s = tif.series[0]
    return f"{url} has tifffile axes {s.axes!r} {tuple(s.shape)}, {s.dtype}, {len(tif.pages)} page(s)"


def _grid(url: str, io: IO) -> tuple[int, int, int]:
    """The z, y and x sizes of the TIFF stack at `url`, from the header and IFDs of its first series."""
    tif, _ = _open(url, io)
    with tif:
        s = tif.series[0]
        keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"]
        axes = "".join(AXIS.get(s.axes[i], "?") for i in keep)
        if "?" in axes or any(axes.count(a) != 1 for a in "zyx"):
            raise ValueError(f"params.grid is not a z stack (it needs one z, one y and one x axis, and may have "
                             f"channels; time points are not read): {_states(tif, url)}. Give params.planes, the "
                             "number of z planes, where the stack is not such a TIFF")
        return tuple(int(s.shape[keep[axes.index(a)]]) for a in "zyx")


def _strips(page: tifffile.TiffPage) -> int | None:
    """Rows per strip of a grey page whose strips can be decoded one by one, each a run of whole rows stored in
    the order of the rows: not tiled, one plane, every strip present, no JPEG (its strips need the page's
    tables). None for any other page, which is decoded whole."""
    if page.is_tiled or page.imagedepth != 1 or page.samplesperpixel != 1 or page.compression in JPEG:
        return None
    rps = min(int(page.rowsperstrip), page.imagelength)
    offsets, counts = page.dataoffsets, page.databytecounts
    if rps < 1 or len(offsets) != len(counts) or len(offsets) != -(-page.imagelength // rps):
        return None
    if not all(offsets) or not all(counts):
        return None
    if any(offsets[i] + counts[i] > offsets[i + 1] for i in range(len(offsets) - 1)):
        return None
    return rps


class _Map:
    """One height map: a TIFF of one grey plane whose pixel (y, x) is the height of a surface there. `planes`
    gives the z plane of the surface per pixel, -1 where there is none, decoding each row once."""

    def __init__(self, tif: tifffile.TiffFile, url: str, by_range: bool):
        self.tif, self.url, self.by_range = tif, url, by_range
        s = tif.series[0]
        page = s.keyframe
        shape = tuple(int(n) for a, n in zip(s.axes, s.shape) if n > 1 or a in "YX")
        if (len(s.pages) != 1 or len(shape) != 2 or page is None or page.dtype is None
                or tuple(page.shape) != shape or page.samplesperpixel != 1 or page.dtype.kind not in "fiu"):
            raise ValueError(f"{NAME} reads height maps, each a TIFF of one grey plane of numbers (yx), and "
                             f"{_states(tif, url)}")
        self.shape, self._page, self._rps = shape, page, _strips(page)
        self._plane: np.ndarray | None = None       # per pixel the z plane of the surface, -1 for none
        self._done = np.zeros(shape[0], bool)       # the rows of it that are decoded

    def close(self) -> None:
        self.tif.close()

    def planes(self, rows: np.ndarray, base: int, depth: int) -> np.ndarray:
        """The z plane of the surface on each pixel of `rows` (row indices), -1 where the map has no surface."""
        if self._plane is None:
            self._plane = np.full(self.shape, -1, np.int32)
        todo = np.unique(rows[~self._done[rows]])
        if todo.size and self._rps is None:
            self._keep(0, self._page.asarray().reshape(self.shape), base, depth)
        elif todo.size:
            strips = np.unique(todo // self._rps)
            for run in np.split(strips, np.nonzero(np.diff(strips) > 1)[0] + 1):
                self._keep(int(run[0]) * self._rps, self._decode(int(run[0]), int(run[-1])), base, depth)
        return self._plane[rows]

    def _decode(self, first: int, last: int) -> np.ndarray:
        """The rows of strips first..last, which lie one after the other in the file: one read."""
        page, (height, width), rps = self._page, self.shape, self._rps
        offsets, counts = page.dataoffsets, page.databytecounts
        start, end = offsets[first], offsets[last] + counts[last]
        fh = self.tif.filehandle
        with fh.lock:
            fh.seek(start)
            data = fh.read(end - start)
        if len(data) != end - start:
            raise OSError(f"{self.url}: strips {first}..{last}: {len(data)} of {end - start} bytes read")
        parts = []
        for i in range(first, last + 1):
            segment, _, shape = page.decode(data[offsets[i] - start:offsets[i] - start + counts[i]], i)
            n = min(rps, height - i * rps)
            if segment is None or shape[1] != n:
                raise ValueError(f"{self.url}: strip {i} does not decode to its {n} rows")
            parts.append(np.asarray(segment).reshape(n, width))
        return np.concatenate(parts)

    def _keep(self, row0: int, heights: np.ndarray, base: int, depth: int) -> None:
        """Rows row0.. as planes: height v is plane floor(v + 1/2) - base; 0 and NaN are no surface. A height
        that is no plane of the stack raises."""
        v = heights.astype(np.float64)
        absent = (v == 0) | np.isnan(v)
        plane = np.floor(np.where(absent, 0, v) + 0.5) - base
        bad = ~absent & ~((plane >= 0) & (plane < depth))
        if bad.any():
            y, x = (int(i[0]) for i in np.nonzero(bad))
            raise ValueError(
                f"{self.url}: {int(bad.sum())} heights in rows {row0}..{row0 + len(v) - 1} are not a plane of the "
                f"stack. With params.base {base} a height v is plane floor(v + 1/2) - {base}, the stack has the "
                f"planes 0..{depth - 1} (params.grid or params.planes), and the heights of these rows run from "
                f"{v[~absent].min():g} to {v[~absent].max():g} (0 and NaN, no surface, left out); the first is "
                f"{v[y, x]:g} at y {row0 + y}, x {x}")
        self._plane[row0:row0 + len(v)] = np.where(absent, -1, plane).astype(np.int32)
        self._done[row0:row0 + len(v)] = True


class _Surfaces:
    axes = "zyx"
    voxel_size_nm = None    # a height map states the calibration of a map, not of the stack: the raw's reader has it

    def __init__(self, maps: list[_Map], depth: int, base: int):
        self._maps, self._base = maps, base
        self.shape = (depth,) + maps[0].shape
        self.dtype = np.dtype(np.uint8)             # the ids 1..len(maps), at most 255
        # a box costs the rows it lies in where every map is read by range and stored in strips of rows
        self.access = "chunk" if all(m.by_range and m._rps is not None for m in maps) else "file"

    def __del__(self) -> None:      # the harness never closes arrays; the files' handles go with the array
        for m in getattr(self, "_maps", ()):
            m.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        zs, ys, xs = (np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape))
        out = np.zeros((np.size(zs), np.size(ys), np.size(xs)), self.dtype)
        if out.size:
            rows, cols = np.ravel(ys), np.ravel(xs)
            index = np.full(self.shape[0], -1, np.intp)     # plane of the stack -> its place along z in `out`
            index[np.ravel(zs)] = np.arange(np.size(zs))
            for i, m in enumerate(self._maps, 1):           # in url order: a later surface keeps a shared voxel
                plane = m.planes(rows, self._base, self.shape[0])[:, cols]
                k = np.where(plane >= 0, index[np.maximum(plane, 0)], -1)
                y, x = np.nonzero(k >= 0)
                out[k[y, x], y, x] = i
        return out.reshape(np.shape(zs) + np.shape(ys) + np.shape(xs))      # an int drops its axis


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    base, planes, grid = params.get("base", 0), params.get("planes"), params.get("grid")
    if isinstance(base, bool) or base not in (0, 1):
        raise ValueError(f"{NAME}: params.base is the height of the first plane of the stack, 0 (a height is the "
                         f"index of a plane, the default) or 1 (planes counted from 1, as ImageJ numbers its "
                         f"slices), not {base!r}")
    if not 1 <= len(src.urls) <= 255:
        raise ValueError(f"{NAME} reads 1 to 255 height maps, one url per surface in the order of the ids "
                         f"1, 2, ...; got {len(src.urls)} urls")
    maps: list[_Map] = []
    try:
        for url in src.urls:
            tif, by_range = _open(url, io)
            try:
                maps.append(_Map(tif, url, by_range))
            except BaseException:
                tif.close()
                raise
        offer = "; ".join(f"{m.url} is yx {list(m.shape)} {m._page.dtype}" for m in maps)
        if len({m.shape for m in maps}) != 1:
            raise ValueError(f"the height maps are not on one yx grid: {offer}")
        if (planes is None) == (grid is None):
            raise ValueError(f"{NAME}: {'give one of params.grid and params.planes, not both' if grid else NEED}. "
                             f"The maps: {offer}")
        if grid is not None:
            if not isinstance(grid, str) or not grid:
                raise ValueError(f"{NAME}: params.grid is the url of one TIFF stack, not {grid!r}. {NEED}")
            depth, height, width = _grid(grid, io)
            if (height, width) != maps[0].shape:
                raise ValueError(f"the height maps are not on the yx grid of params.grid {grid}, which is zyx "
                                 f"{[depth, height, width]}: {offer}")
        else:
            if isinstance(planes, bool) or not isinstance(planes, int) or planes < 1:
                raise ValueError(f"{NAME}: params.planes is the number of z planes of the stack, a whole number "
                                 f"from 1, not {planes!r}")
            depth = planes
        return _Surfaces(maps, depth, base)
    except BaseException:
        for m in maps:
            m.close()
        raise
