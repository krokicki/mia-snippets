"""One ImageJ TIFF z stack (zyx, one grey page per plane) at a plain URL or in a zip, read by range, presented on
the z planes of another ImageJ TIFF stack (`grid`, normally the raw it pairs with): a label volume kept on other
z planes than its raw.

The label volumes of Zenodo 6560759 (simulated nuclei, Cytopacq) are isotropic, 161 planes of 0.123806 um, where
their images have 100 planes of 0.2 um; y and x agree. Both files say so in their ImageJ description (`slices`,
`spacing`, `unit`), so the array has the grid file's z planes, and plane k of it is the stored plane nearest in
depth to grid plane k, the first planes of both stacks lying at the same depth: stored plane
floor(k * grid spacing / own spacing + 1/2). Stored values are never mixed and y and x are untouched.

Only the header and IFDs of the two files are read at open; a read fetches the strips its rows lie in.
"""
import math
from fractions import Fraction

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-imagej-stack-z-grid-i1013"
AXIS = {"Z": "z", "Q": "z", "I": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}   # tifffile letter -> czyx
NM = {"nm": 1, "nanometer": 1, "um": 1000, "µm": 1000, "μm": 1000, "\\u00B5m": 1000,    # micro sign, Greek mu,
      "micron": 1000, "micrometer": 1000, "mm": 1000000}                                # ImageJ's escaped form
JPEG = (6, 7, 34892)     # compressions whose strips are not decoded from their own bytes alone (the page's tables)
STATED = ("images", "slices", "channels", "frames", "unit", "spacing")      # ImageJ keys an error message quotes


def _text(v: object) -> str:
    """A value a file states, cut and without control characters: it goes into an error message."""
    return "".join(ch if ch.isprintable() else "?" for ch in str(v))[:60]


def _positive(v: object) -> Fraction | None:
    """A number a header gives, as the exact fraction its decimal text is; None unless it is a positive number."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
        return None
    return Fraction(repr(v))


class _Header:
    """What one TIFF states about its grid: the axes and shape of its first series as czyx letters (axes of
    length 1 other than y and x dropped, as the tiff-zip-member readers present a file), and from its ImageJ
    description the distance between z planes and, with X/YResolution, the pixel size in y and x, in nm as exact
    fractions (None where the file does not state it, or in a unit that is not nm, um or mm)."""

    def __init__(self, tif: tifffile.TiffFile, url: str):
        self.url = url
        s = tif.series[0]           # an ImageJ stack with a page per plane: walks the IFDs
        keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"]
        self.axes = "".join(AXIS.get(s.axes[i], "?") for i in keep)
        self.shape = tuple(int(s.shape[i]) for i in keep)
        self.series = f"tifffile axes {s.axes!r} {tuple(s.shape)}, {s.dtype}, {len(tif.pages)} pages"
        meta = tif.imagej_metadata if tif.is_imagej else None
        self.meta: dict | None = dict(meta) if isinstance(meta, dict) else None
        tags = tif.pages[0].tags
        self.resolution = {a: tags[t].value for a, t in (("y", "YResolution"), ("x", "XResolution")) if t in tags}
        unit = (self.meta or {}).get("unit")
        scale = NM[unit] if isinstance(unit, str) and unit in NM else None
        spacing = _positive((self.meta or {}).get("spacing"))
        self.nm: dict[str, Fraction | None] = {"z": spacing * scale if spacing and scale else None}
        for a in "yx":
            v = self.resolution.get(a)
            ok = (scale and isinstance(v, tuple) and len(v) == 2 and all(isinstance(n, int) and n > 0 for n in v))
            self.nm[a] = Fraction(v[1], v[0]) * scale if ok else None

    def size(self, a: str) -> int | None:
        """The length of axis `a` (z, y or x); None when the file has no such axis, or more than one."""
        return self.shape[self.axes.index(a)] if self.axes.count(a) == 1 else None

    def states(self) -> str:
        """The file's sizes as it gives them, for an error message."""
        said = ("no ImageJ description" if self.meta is None else
                "ImageJ " + (", ".join(f"{k}={_text(self.meta[k])}" for k in STATED if k in self.meta) or "(no sizes)"))
        res = ", ".join(f"{a.upper()}Resolution {_text(v)}" for a, v in self.resolution.items())
        return f"{self.url} has {self.series}, {said}, {res or 'no X/YResolution'}"


def _z_planes(own: _Header, grid: _Header) -> np.ndarray:
    """For each z plane of the grid file, the stored plane of the array's own file that is presented there: the
    one nearest in depth, plane k of either stack lying k times that stack's spacing below its first plane and
    the two first planes at one depth (a grid plane midway between two stored planes takes the deeper). Raises,
    with what both files state, unless both state their z spacing, have the same y and x grid, and end at the
    same depth: last planes less than half a plane of the coarser stack apart."""
    both = f"{own.states()}; params.grid {grid.states()}"
    for h, what in ((own, "the file"), (grid, "params.grid")):
        if h.size("z") is None or h.size("y") is None or h.size("x") is None or "?" in h.axes:
            raise ValueError(f"{NAME} places the z planes of two z stacks, and {what} is not one (no z axis, or "
                             f"an axis that is not c, z, y or x; time points are not read): {both}")
        if h.nm["z"] is None:
            raise ValueError(f"{NAME} places the z planes by both files' ImageJ spacing and unit (nm, um, "
                             f"micron or mm), and {what} does not state them: {both}")
    for a in "yx":
        if own.size(a) != grid.size(a):
            raise ValueError(f"the two files are not on one {a} grid ({own.size(a)} and {grid.size(a)} pixels); "
                             f"{NAME} changes z only: {both}")
        if own.nm[a] is not None and grid.nm[a] is not None:
            apart = abs(own.size(a) * own.nm[a] - grid.size(a) * grid.nm[a])
            if apart * 2 >= min(own.nm[a], grid.nm[a]):
                raise ValueError(f"the two files do not cover the same extent in {a}: "
                                 f"{float(own.size(a) * own.nm[a]):.6g} nm and "
                                 f"{float(grid.size(a) * grid.nm[a]):.6g} nm, half a pixel or more apart; {NAME} "
                                 f"changes z only: {both}")
    n_own, n_grid, d_own, d_grid = own.size("z"), grid.size("z"), own.nm["z"], grid.nm["z"]
    apart = abs((n_own - 1) * d_own - (n_grid - 1) * d_grid)
    if apart * 2 >= max(d_own, d_grid):
        raise ValueError(f"the two stacks do not end at the same depth: from the first plane to the last the "
                         f"file spans {n_own - 1} x {float(d_own):.6g} = {float((n_own - 1) * d_own):.6g} nm and "
                         f"params.grid {n_grid - 1} x {float(d_grid):.6g} = {float((n_grid - 1) * d_grid):.6g} "
                         f"nm, {float(apart):.6g} nm apart, which is half a plane of the coarser stack "
                         f"({float(max(d_own, d_grid)) / 2:.6g} nm) or more; {NAME} places the planes of two "
                         f"stacks that span one depth and does not crop, pad or stretch one: {both}")
    step = d_grid / d_own           # stored planes per grid plane, exact
    return np.array([min(int(k * step + Fraction(1, 2)), n_own - 1) for k in range(n_grid)], dtype=np.intp)


def _strips(page: tifffile.TiffPage) -> int | None:
    """Rows per strip of a grey page whose strips can be decoded one by one, each a run of whole rows: not tiled,
    one plane, every strip present, and no JPEG (its strips need the page's tables). None for any other page,
    which is decoded whole."""
    if page.is_tiled or page.imagedepth != 1 or page.samplesperpixel != 1 or page.compression in JPEG:
        return None
    if len(page.shape) != 2 or page.shape[0] != page.imagelength:
        return None
    rps = min(int(page.rowsperstrip), page.imagelength)
    offsets, counts = page.dataoffsets, page.databytecounts
    if rps < 1 or len(offsets) != len(counts) or len(offsets) != -(-page.imagelength // rps):
        return None
    if not all(offsets) or not all(counts):
        return None
    return rps


class _Stack:
    def __init__(self, tif: tifffile.TiffFile, access: str, url: str, grid: _Header | None):
        self.tif, self.access, self._url = tif, access, url
        own = _Header(tif, url)
        s = tif.series[0]
        key = s.keyframe
        if own.axes != "zyx" or key.axes != "YX" or tuple(s.shape[-2:]) != tuple(key.shape) or key.dtype is None:
            raise ValueError(f"{own.states()}; its pages are {tuple(key.shape)} {key.axes!r}. {NAME} reads a stack "
                             "of z planes of one channel, one grey page per plane (zyx); "
                             "tiff-zip-member-dtype-i351 reads a TIFF with channels or of one plane")
        if s.is_truncated:
            raise ValueError(f"{own.states()}, stored behind one IFD (an ImageJ stack over 4 GB); {NAME} reads a "
                             "page per plane, tiff-zip-member-4 reads such a stack")
        absent = [k for k, page in enumerate(s.pages) if page is None]
        if len(s.pages) != own.shape[0] or absent:
            raise ValueError(f"{own.states()}, and of its {own.shape[0]} planes {len(s.pages) - len(absent)} have "
                             "a page in this file")
        self._key, self._page_shape = key, own.shape[1:]
        self._pages: dict[int, tifffile.TiffPage] = {}      # stored plane -> its page, read whole and checked once
        self.dtype = np.dtype(key.dtype)
        # stored plane of each plane of the array: the grid file's z planes, or the file's own
        self._z = np.arange(own.shape[0], dtype=np.intp) if grid is None else _z_planes(own, grid)
        self.axes = "zyx"
        self.shape = (len(self._z),) + self._page_shape
        sizes = {"z": (own if grid is None else grid).nm["z"], "y": own.nm["y"], "x": own.nm["x"]}
        self.voxel_size_nm = {a: float(v) for a, v in sizes.items() if v is not None} or None

    def __del__(self) -> None:      # the harness never closes arrays; the file's handle goes with the array
        tif = getattr(self, "tif", None)
        if tif is not None:
            tif.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        keys = self._z[region.get("z", slice(None))]        # an int drops the axis
        sel = (region.get("y", slice(None)), region.get("x", slice(None)))
        if np.size(keys) == 0:
            return np.empty(np.shape(keys) + self._page_shape, self.dtype)[(Ellipsis,) + sel]
        once = {int(k): self._plane(int(k), sel) for k in np.unique(keys)}      # a stored plane may be asked twice
        planes = [once[int(k)] for k in np.ravel(keys)]
        return np.stack(planes).reshape(np.shape(keys) + planes[0].shape)

    def _page(self, k: int) -> tifffile.TiffPage:
        """The page of stored plane k with all its tags, checked against the first page: tifffile reads the pages
        after the first as frames that are assumed to be stored like it."""
        if k not in self._pages:
            page = self.tif.series[0].pages[k].aspage()
            key = self._key
            same = (tuple(page.shape) == self._page_shape and page.dtype == key.dtype
                    and page.compression == key.compression and page.predictor == key.predictor)
            if not same:
                raise ValueError(f"{self._url}: page {page.index} (plane {k}) is {tuple(page.shape)} {page.dtype} "
                                 f"compression {int(page.compression)}, not {self._page_shape} {key.dtype} "
                                 f"compression {int(key.compression)} as page {key.index}")
            self._pages[k] = page
        return self._pages[k]

    def _plane(self, k: int, sel: tuple[int | slice, int | slice]) -> np.ndarray:
        """`sel` (rows, columns) of stored plane k: from the strips that hold the rows asked for when the page is
        stored in strips (`_strips`), else from the whole page as tifffile decodes it."""
        page = self._page(k)
        rps = _strips(page)
        if rps is None:
            return page.asarray()[sel]
        height, width = self._page_shape
        picked = np.arange(height)[sel[0]]          # the rows asked for, in the order asked; an int, one row
        if picked.size == 0:
            return np.empty((0, width), self.dtype)[:, sel[1]]
        first, last = int(picked.min()) // rps, int(picked.max()) // rps
        fh, parts = self.tif.filehandle, []
        for i in range(first, last + 1):
            with fh.lock:
                fh.seek(page.dataoffsets[i])
                data = fh.read(page.databytecounts[i])
            if len(data) != page.databytecounts[i]:
                raise OSError(f"{self._url}: page {page.index} strip {i}: {len(data)} of "
                              f"{page.databytecounts[i]} bytes read")
            segment, _, shape = page.decode(data, i)
            rows = min(rps, height - i * rps)
            if segment is None or shape[1] != rows:
                raise ValueError(f"{self._url}: page {page.index} strip {i} does not decode to its {rows} rows")
            parts.append(np.asarray(segment).reshape(rows, width))
        block = np.concatenate(parts).astype(self.dtype, copy=False)        # native byte order, as asarray gives
        return block[picked - first * rps][(slice(None),) * picked.ndim + (sel[1],)]


def _open(url: str, io: IO) -> tuple[tifffile.TiffFile, str]:
    """The TIFF at `url` and how it is read: by range ("plane"), or staged whole ("file") where it cannot be (a
    deflated zip member, a server without Range)."""
    try:
        return tifffile.TiffFile(io.open(url)), "plane"
    except NeedsFetch:
        return tifffile.TiffFile(io.fetch(url)), "file"


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, got {len(src.urls)} urls; the file whose z planes the array is "
                         "presented on is params.grid, not a second url")
    url = src.urls[0]
    grid, grid_url = None, src.params.get("grid")
    if grid_url is not None:
        if not isinstance(grid_url, str) or not grid_url:
            raise ValueError(f"{NAME}: params.grid is the url of one TIFF stack (the raw this array pairs with, "
                             f"as the binding's raw entry gives it), not {grid_url!r}")
        g, _ = _open(grid_url, io)
        with g:
            grid = _Header(g, grid_url)
    tif, access = _open(url, io)
    try:
        return _Stack(tif, access, url, grid)
    except BaseException:
        tif.close()
        raise
