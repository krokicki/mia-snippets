"""One TIFF (multi-page or single) from a zip member or a plain URL, read with tifffile, its rows and columns in
the order its Orientation tag gives them; optionally one channel of it (`channel`), only a run of its z planes
(`z_first`, `z_last`), only a run of its rows (`y_first`, `y_last`), and its whole numbers in an unsigned integer
dtype (`dtype`). A stack whose planes are stored one after another behind a single IFD (ImageJ over 4 GiB) is
read by byte offset.

As tiff-zip-member-krokicki-17, which it supersedes, except for the TIFF Orientation tag (274), which that
snippet and tifffile ignore. The tag says where the first stored row and column lie in the picture: TOPLEFT (1,
and a file without the tag) is the order every reader assumes, BOTLEFT (4) is a page whose rows are stored bottom
row first, TOPRIGHT (2) one whose columns are stored right to left, BOTRIGHT (3) both. The array here is always
the picture: row 0 is its top row and column 0 its left column, so a label stored bottom-up lies on a raw stored
top-down. A file with no tag or with TOPLEFT is read exactly as tiff-zip-member-krokicki-17 reads it.
`orientation` names the order to read the file in when its tag is wrong."""
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

AXIS = {"Z": "z", "Q": "z", "I": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}   # tifffile letter -> czyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
RUNS = {"z": "z planes", "y": "rows"}   # the axes a binding may give a run of, as `<axis>_first`/`<axis>_last`
DTYPES = ("uint8", "uint16", "uint32")  # what `dtype` may name
# TIFF Orientation (tag 274): where the first stored row and the first stored column lie in the picture
MIRRORS = {"topleft": (False, False), "topright": (False, True),     # name -> (rows are stored bottom row first,
           "botright": (True, True), "botleft": (True, False)}       #          columns are stored right to left)
TAGGED = {1: "topleft", 2: "topright", 3: "botright", 4: "botleft"}
TURNED = {5: "LEFTTOP", 6: "RIGHTTOP", 7: "RIGHTBOT", 8: "LEFTBOT"}  # stored rows are the picture's columns


class _Tiff:
    def __init__(self, tif: tifffile.TiffFile, access: str, url: str, axes: str | None, channel: int | None,
                 runs: dict[str, tuple[int | None, int | None]], dtype: str | None, orientation: str | None):
        self.tif, self.access, self._url = tif, access, url
        s = tif.series[0]
        page = tuple(s.keyframe.shape)
        if tuple(s.shape[len(s.shape) - len(page):]) != page:
            raise ValueError(f"series shape {s.shape} does not end in its page shape {page}")
        # the axes of the series (index -> size) whose stored order is the reverse of the picture's
        self._mirrored = {i: int(s.shape[i]) for i in _mirrored(s, len(s.shape) - len(page), orientation)}
        self._stored = np.dtype(s.dtype)                           # the file's dtype
        if dtype is not None and self._stored.kind not in "biuf":
            raise ValueError(f"params.dtype {dtype} is set, but the file's dtype is {self._stored}; it converts "
                             "whole numbers held in an integer or a float dtype. Leave it out")
        self._convert = dtype is not None
        self.dtype = np.dtype(dtype) if self._convert else self._stored
        self._outer = tuple(s.shape[:len(s.shape) - len(page)])   # dims that index pages
        self._page = page
        planes = int(np.prod(self._outer))
        # truncated: one page for several planes, which follow page 0's data (ImageJ over 4 GiB); else a page each
        self._plane0: int | None = _plane0_offset(tif, planes) if s.is_truncated and planes > 1 else None
        self._ndim = len(s.shape)
        self._keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"]
        full_shape = tuple(s.shape[i] for i in self._keep)
        if axes is None:
            axes = "".join(AXIS.get(s.axes[i], "?") for i in self._keep)
            if "?" in axes or len(set(axes)) != len(axes):
                raise ValueError(f"tifffile axes {s.axes!r} {tuple(s.shape)} do not map to czyx; "
                                 "set params.axes (with a reason in the binding)")
        if len(axes) != len(full_shape):
            raise ValueError(f"params.axes {axes!r} has {len(axes)} letters for {len(full_shape)} axes {full_shape}")
        self._full_axes = axes
        sizes = dict(zip(axes, full_shape))
        self._channel = channel
        if channel is not None:
            if "c" not in axes:
                raise ValueError(f"params.channel is set, but tifffile axes {s.axes!r} {tuple(s.shape)} map to "
                                 f"{axes!r}, which has no channel axis")
            if not 0 <= channel < sizes["c"]:
                raise ValueError(f"params.channel {channel} out of range for {sizes['c']} channels")
            del sizes["c"]
        self._first: dict[str, int] = {}               # axis -> the file index of the array's index 0 on it
        for a, (first, last) in runs.items():
            if first is None and last is None:
                continue
            if a not in sizes:
                raise ValueError(f"params.{a}_first/{a}_last are set, but tifffile axes {s.axes!r} "
                                 f"{tuple(s.shape)} map to {axes!r}, which has no {a} axis")
            lo, hi = first or 0, sizes[a] - 1 if last is None else last
            if not 0 <= lo <= hi < sizes[a]:
                raise ValueError(f"params.{a}_first {lo} .. {a}_last {hi} is not a run of the file's "
                                 f"{sizes[a]} {RUNS[a]} (0-based, both ends included)")
            self._first[a], sizes[a] = lo, hi - lo + 1
        self.axes = "".join(sizes)      # check_array (run by the harness) checks letters and length
        self.shape = tuple(sizes.values())
        self.voxel_size_nm = _voxel_size(tif, self.axes)

    def __del__(self):          # the harness never closes arrays; a staged file's handle goes with the array
        self.tif.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        full: dict[str, int | slice] = dict(region)
        for a, first in self._first.items():
            full[a] = _shift(a, full.get(a, slice(None)), first, self.shape[self.axes.index(a)])
        if self._channel is not None:
            full["c"] = self._channel
        idx: list[int | slice] = [0] * self._ndim                  # dropped size-1 axes are index 0
        for i, a in zip(self._keep, self._full_axes):
            idx[i] = full.get(a, slice(None))
        for i, size in self._mirrored.items():                     # the picture's rows or columns as the stored ones
            idx[i] = _mirror(idx[i], size)
        n = len(self._outer)
        keys = np.arange(int(np.prod(self._outer))).reshape(self._outer)[tuple(idx[:n])]
        if self._plane0 is None:
            pages = [self._whole(self.tif.asarray(key=int(k), series=0), int(k))[tuple(idx[n:])]
                     for k in np.ravel(keys)]
        else:
            pages = [self._plane(int(k), idx[n], tuple(idx[n + 1:])) for k in np.ravel(keys)]
        return np.stack(pages).reshape(np.shape(keys) + pages[0].shape)

    def _plane(self, k: int, sel: int | slice, rest: tuple[int | slice, ...]) -> np.ndarray:
        """Plane k of a stack stored behind one IFD, indexed by `sel` on the page's first axis (its rows) and by
        `rest` on the others: one read of the rows from the first to the last asked for, at the plane's place in
        the file."""
        rows = self._page[0]
        picked = range(rows)[sel] if isinstance(sel, slice) else [range(rows)[sel]]   # an int out of range raises
        if len(picked) == 0:
            return np.empty((0,) + self._page[1:], self.dtype)[(slice(None),) + rest]
        lo, hi = min(picked[0], picked[-1]), max(picked[0], picked[-1]) + 1
        row = int(np.prod(self._page[1:])) * self._stored.itemsize
        fh = self.tif.filehandle
        with fh.lock:
            fh.seek(self._plane0 + k * rows * row + lo * row)
            data = fh.read((hi - lo) * row)
        if len(data) != (hi - lo) * row:
            raise OSError(f"plane {k}: {len(data)} of {(hi - lo) * row} bytes read; the file ends early")
        block = np.frombuffer(data, self._stored.newbyteorder(self.tif.byteorder))
        block = block.reshape((hi - lo,) + self._page[1:])
        block = self._whole(block.astype(self._stored, copy=False), k)   # native byte order, as tifffile's pages
        if not isinstance(sel, slice):
            return block[0][rest]
        return (block if picked.step == 1 else block[np.asarray(picked) - lo])[(slice(None),) + rest]

    def _whole(self, a: np.ndarray, k: int) -> np.ndarray:
        """What was decoded of plane k (a page, or the rows read of a plane stored behind one IFD): as it is
        without params.dtype, else in that dtype, each value compared with its conversion. One that differs raises."""
        if not self._convert or a.dtype == self.dtype:
            return a
        if np.can_cast(a.dtype, self.dtype):        # e.g. uint8 as uint16: every value fits
            return a.astype(self.dtype)
        with np.errstate(invalid="ignore", over="ignore"):   # a NaN or a number outside the dtype fails the
            b = a.astype(self.dtype)                         # comparison, whatever the cast made of it
        if not np.array_equal(b, a):
            raise ValueError(f"{self._url}: plane {k}: {_why(a, self.dtype)}")
        return b


def _plane0_offset(tif: tifffile.TiffFile, planes: int) -> int:
    """The file offset of plane 0 of a truncated series: its `planes` planes are stored one after another
    behind the file's only page. Raises ValueError unless the page is plain contiguous samples and the file is
    long enough to hold every plane."""
    s = tif.series[0]
    page = s.keyframe
    what = f"series 0 has one page for its {planes} planes (shape {tuple(s.shape)}, axes {s.axes!r})"
    if s.dataoffset is None or not page.is_final:
        raise ValueError(f"{what}, and the page is not stored as plain contiguous samples: the planes after "
                         "the first cannot be found by offset")
    offset, size, end = int(s.dataoffset), tif.filehandle.size, int(s.dataoffset) + planes * page.nbytes
    if end > size:
        raise ValueError(f"{what}; at {page.nbytes} bytes a plane from offset {offset} they end at byte {end}, "
                         f"but the file has {size} bytes")
    return offset


def _why(a: np.ndarray, want: np.dtype) -> str:
    """Why the values of `a` are not whole numbers that `want` holds, and what the binding should do instead."""
    out = f"leave params.dtype out (the array then has the file's dtype, {a.dtype})"
    if a.dtype.kind == "f":
        finite = np.isfinite(a)
        if not finite.all():
            return (f"{a.size - int(finite.sum())} of its {a.size} {a.dtype} values are NaN or infinite, so they "
                    f"are not whole numbers stored as floats and params.dtype {want.name} would change them; {out}")
        part = a != np.trunc(a)
        if part.any():
            return (f"{int(part.sum())} of its {a.size} {a.dtype} values are not whole numbers (the first is "
                    f"{float(a[part][0])!r}; all run from {float(a.min())!r} to {float(a.max())!r}), so "
                    f"params.dtype {want.name} would change them; {out}")
    lo, hi = a.min().item(), a.max().item()
    fits = [d for d in DTYPES if lo >= 0 and hi <= np.iinfo(d).max]
    return (f"its {a.dtype} values are whole numbers from {lo:.0f} to {hi:.0f}, which params.dtype {want.name} "
            f"(0 to {np.iinfo(want).max}) does not hold; "
            + (f"of {', '.join(DTYPES)}, {fits[0]} is the smallest that holds them" if fits else
               f"none of {', '.join(DTYPES)} holds them, so {out}"))


def _orientation(page: tifffile.TiffPage) -> int:
    """The page's Orientation tag as a number; 1 (TOPLEFT) when the page has none."""
    tag = page.tags.get("Orientation")
    return 1 if tag is None else int(tag.value)


def _mirrored(s: tifffile.TiffPageSeries, outer: int, orientation: str | None) -> tuple[int, ...]:
    """The indices of the series' axes that are stored in the reverse of the picture's order: its rows (tifffile
    Y), its columns (X), both or neither, by `orientation` (params.orientation) or else by the Orientation tag of
    the series' first page. `outer` is the number of axes before the page's. Raises ValueError for a param that is
    not an orientation, and for a tag that this snippet cannot follow."""
    said = _orientation(s.keyframe)
    tag = (f"the file's Orientation tag is {said} ({TAGGED.get(said, TURNED.get(said, 'not an orientation'))})"
           if "Orientation" in s.keyframe.tags else "the file has no Orientation tag, which means topleft")
    choices = ("topleft (rows top to bottom, columns left to right, as stored), topright (columns stored right "
               "to left), botright (both reversed), botleft (rows stored bottom row first)")
    if orientation is not None:
        if orientation not in MIRRORS:
            raise ValueError(f"params.orientation {orientation!r} is not one of {choices}; {tag}, and without "
                             "the param the tag is followed")
        name = orientation
    elif said in TAGGED:
        name = TAGGED[said]
    elif said in TURNED:
        raise ValueError(f"{tag}: its stored rows are the picture's columns, and this snippet mirrors rows and "
                         f"columns but does not exchange them. To read the page as it is stored set "
                         f"params.orientation to topleft, or to another of {choices}")
    else:
        raise ValueError(f"{tag} (1 to 8 are); set params.orientation to one of {choices}")
    rows, columns = MIRRORS[name]
    if not (rows or columns):
        return ()
    axes = s.keyframe.axes
    if len(axes) != len(s.shape) - outer or "Y" not in axes or "X" not in axes:
        raise ValueError(f"orientation {name} mirrors the page's rows or columns, but the page's axes {axes!r} "
                         f"{tuple(s.keyframe.shape)} do not name them; set params.orientation to topleft to read "
                         "the page as it is stored")
    return tuple(outer + axes.index(a) for a, flip in (("Y", rows), ("X", columns)) if flip)


def _mirror(sel: int | slice, n: int) -> int | slice:
    """A selection on an axis of n rows or columns in the picture's order as the same selection, in the same
    order, on the stored axis, which runs the other way: the picture's index k is the stored index n - 1 - k."""
    if not isinstance(sel, slice):
        k = int(sel) + n if int(sel) < 0 else int(sel)
        if not 0 <= k < n:
            raise IndexError(f"index {sel} is out of range for an axis of {n}")
        return n - 1 - k
    r = range(n)[sel]
    if len(r) == 0:
        return slice(0, 0)
    stop = n - 1 - r[-1] - r.step                                  # one step past the last, on the stored axis
    return slice(n - 1 - r[0], stop if stop >= 0 else None, -r.step)


def _shift(axis: str, sel: int | slice, first: int, n: int) -> int | slice:
    """A selection on the array's n planes or rows as the same selection on the file's, whose index `first` is
    the array's index 0."""
    if not isinstance(sel, slice):
        k = int(sel) + n if int(sel) < 0 else int(sel)
        if not 0 <= k < n:
            raise IndexError(f"{axis} {sel} is out of range for {n} {RUNS[axis]}")
        return k + first
    r = range(n)[sel]
    if len(r) == 0:
        return slice(0, 0)
    stop = r.stop + first
    return slice(r.start + first, stop if stop >= 0 else None, r.step)   # a reversed slice down to file index 0


def _voxel_size(tif: tifffile.TiffFile, axes: str) -> dict[str, float] | None:
    """From OME PhysicalSize* or ImageJ unit/spacing + X/YResolution; None when the file doesn't say."""
    out = {}
    if tif.is_ome:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        for a in "zyx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if a in axes and v and unit in NM:
                out[a] = float(v) * NM[unit]
    elif tif.is_imagej and tif.imagej_metadata.get("unit") in NM:
        scale, tags = NM[tif.imagej_metadata["unit"]], tif.pages[0].tags
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = tags[tag].value if tag in tags else (0, 0)
            if num:
                out[a] = den / num * scale
        if "z" in axes and tif.imagej_metadata.get("spacing"):
            out["z"] = float(tif.imagej_metadata["spacing"]) * scale
    return out or None


def _int(params: dict, name: str) -> int | None:
    v = params.get(name)
    if v is not None and (isinstance(v, bool) or not isinstance(v, int)):
        raise ValueError(f"params.{name} must be an integer, got {v!r}")
    return v


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"tiff-zip-member-krokicki-577 reads one file, got {len(src.urls)} urls")
    channel = _int(src.params, "channel")
    runs = {a: (_int(src.params, f"{a}_first"), _int(src.params, f"{a}_last")) for a in RUNS}
    dtype = src.params.get("dtype")
    if dtype is not None and dtype not in DTYPES:
        raise ValueError(f"params.dtype must be one of {DTYPES}, got {dtype!r}")
    try:
        tif, access = tifffile.TiffFile(io.open(src.urls[0])), "plane"
    except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
        tif, access = tifffile.TiffFile(io.fetch(src.urls[0])), "file"
    return _Tiff(tif, access, src.urls[0], src.params.get("axes"), channel, runs, dtype,
                 src.params.get("orientation"))
