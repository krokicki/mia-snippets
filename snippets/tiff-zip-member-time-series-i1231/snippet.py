"""One TIFF (multi-page or single) from a zip member or a plain URL, read with tifffile and presented whole: a
movie is one array with a `t` axis, every frame in it.

A TYX file is tyx, TCYX is tcyx, TZCYX is tzcyx. The frames are in the order of the file's own page index: frame
i is page i of a plain multi-page TIFF (the i-th IFD of its chain), and of an ImageJ hyperstack or an OME-TIFF the
pages its metadata give time point i. A read names one frame (`t` is an index) and takes from the file the rows
it asks for of that frame's pages and no other page.

A file that does not say what its pages are (a plain multi-page TIFF, tifffile I or Q) is not guessed at: the
binding names its axes (`axes: tyx`), and so it does for a file that names them wrongly (a movie that ImageJ saved
with `slices=`). `channel` presents one channel, and `dtype: uint8 | uint16 | uint32` returns whole, non-negative
numbers stored in another type (a float32 label movie) in that type, each value checked against the stored one.

Of an uncompressed page only the rows a read asks for are read from the file, and of a page compressed in strips
only the strips that hold those rows are decoded."""
from __future__ import annotations

import operator
import threading

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zip-member-time-series-i1231"
AXIS = {"T": "t", "Z": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}     # tifffile letter -> tczyx; I and Q name nothing
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
DTYPES = ("uint8", "uint16", "uint32")      # what params.dtype may name, smallest first
JPEG = (6, 7, 34892)     # compressions whose strips are not decoded from their own bytes alone (the page's tables)


def _rows_of(key: int | slice, n: int) -> tuple[int, int, int | slice]:
    """The rows lo..hi-1 that `key` needs of an axis of n, and `key` as an index into those rows."""
    if isinstance(key, slice):
        idx = range(n)[key]
        if not len(idx):
            return 0, 0, slice(0, 0)
        lo, hi = min(idx[0], idx[-1]), max(idx[0], idx[-1]) + 1
        stop = idx.stop - lo
        return lo, hi, slice(idx.start - lo, stop if stop >= 0 else None, idx.step)
    i = operator.index(key)
    i += n if i < 0 else 0
    if not 0 <= i < n:
        raise IndexError(f"index {key} out of range for an axis of {n}")
    return i, i + 1, 0


def _named(url: str, has: str, letters: str, shape: tuple[int, ...], given: object) -> str:
    """The tczyx letter of each axis of `shape` (the series without its size-1 axes other than y and x): `given`
    (params.axes) when the binding names them, else the file's own (`letters`, tifffile's). Raises a ValueError
    that says what the file has and which values fit when the file does not name them or `given` does not fit."""
    if given is None:
        axes = "".join(AXIS.get(a, "?") for a in letters)
        if "?" not in axes and len(set(axes)) == len(axes):
            return axes
        open_ = [a for a in "tzc" if a not in axes]
        if axes.count("?") == 1 and len(set(axes)) == len(axes) and open_:
            fits = ", ".join(f"{axes.replace('?', a)!r}" for a in open_)
            n = shape[axes.index("?")]
            raise ValueError(f"{url}: {has}: the file does not say what its {n} pages are (tifffile "
                             f"{letters[axes.index('?')]}: a multi-page TIFF without ImageJ or OME metadata that "
                             f"names them); set params.axes, one of {fits}: t when the pages are the frames of a "
                             "movie, z the planes of a stack, c channels (from the record, with a reason in the "
                             "binding)")
        raise ValueError(f"{url}: {has}: the axes do not map to tczyx (T -> t, Z -> z, C/S -> c, Y, X; I, Q and "
                         f"other letters name nothing); set params.axes, one letter of tczyx for each of the "
                         f"{len(shape)} axes {shape} (with a reason in the binding)")
    if not isinstance(given, str) or not set(given) <= set("tczyx") or len(set(given)) != len(given):
        raise ValueError(f"{url}: params.axes {given!r} must be distinct letters from 'tczyx'; the file has {has}")
    if len(given) != len(shape):
        raise ValueError(f"{url}: params.axes {given!r} has {len(given)} letters for the {len(shape)} axes "
                         f"{shape} of the file ({has})")
    if not {"y", "x"} <= set(given):
        raise ValueError(f"{url}: params.axes {given!r} names no y and x; the file has {has}, {len(shape)} axes "
                         f"{shape}")
    return given


class _Series:
    def __init__(self, tif: tifffile.TiffFile, access: str, url: str, axes: object, channel: int | None,
                 dtype: object):
        self.tif, self.access, self._url = tif, access, url
        self._lock = threading.Lock()       # one seek and read of the file at a time
        s = tif.series[0]
        self._page_shape = tuple(int(v) for v in s.keyframe.shape)
        if tuple(s.shape[len(s.shape) - len(self._page_shape):]) != self._page_shape or not self._page_shape:
            raise ValueError(f"{url}: series shape {tuple(s.shape)} does not end in its page shape "
                             f"{self._page_shape}")
        self._native = np.dtype(s.dtype).newbyteorder("=")              # as tifffile decodes a page
        self._disk = np.dtype(s.dtype).newbyteorder(tif.byteorder)      # as an uncompressed page lies in the file
        self._outer = tuple(int(v) for v in s.shape[:len(s.shape) - len(self._page_shape)])   # dims that index pages
        self._ndim = len(s.shape)
        self._keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"]
        full_shape = tuple(int(s.shape[i]) for i in self._keep)
        has = f"tifffile axes {s.axes!r} {tuple(s.shape)}, {self._native.name}"
        self._full_axes = _named(url, has, "".join(s.axes[i] for i in self._keep), full_shape, axes)
        sizes = dict(zip(self._full_axes, full_shape))
        self._fixed: dict[str, int] = {}               # the axes the array does not present, and the index read on each
        if channel is not None:
            if "c" not in sizes:
                raise ValueError(f"{url}: params.channel is set, but {has} map to {self._full_axes!r}, which has "
                                 "no channel axis; leave channel out")
            if not 0 <= channel < sizes["c"]:
                raise ValueError(f"{url}: params.channel {channel} is not a channel of the file, which has {has}: "
                                 f"channel is 0..{sizes['c'] - 1}")
            self._fixed["c"] = channel
            del sizes["c"]
        self.axes = "".join(sizes)      # check_array (run by the harness) checks letters and length
        self.shape = tuple(sizes.values())
        if dtype is not None and (not isinstance(dtype, str) or dtype not in DTYPES):
            raise ValueError(f"{url}: params.dtype {dtype!r} is not one of {', '.join(DTYPES)}; the file has "
                             f"{has}. Leave params.dtype out to get the values as stored")
        if dtype is not None and self._native.kind not in "buif":
            raise ValueError(f"{url}: params.dtype {dtype} is set, but the file has {has}, which are not real "
                             "numbers; leave params.dtype out to get the values as stored")
        self._convert = dtype is not None
        self.dtype = np.dtype(dtype) if self._convert else self._native
        # which of a page's own axes the array fixes: a dropped axis of size 1, a channel that is the page's samples
        letter = dict(zip(self._keep, self._full_axes))
        first = len(self._outer)
        self._cut = [letter.get(i) is None or letter[i] in self._fixed for i in range(first, self._ndim)]
        key = s.keyframe
        self._final = bool(key.is_final and not key.is_tiled)   # uncompressed, stored as read; byte order aside
        self._slab = int(np.prod(self._page_shape[1:])) * self._disk.itemsize    # bytes of one row of a page
        self._start: int | None = None      # where the first page begins when the file has one IFD for all pages
        if s.is_truncated:                  # an ImageJ stack over 4 GB: the pages follow each other without IFDs
            n, size = int(np.prod(self._outer)), tif.filehandle.size
            start = s.dataoffset
            if start is None or not self._final or start + n * self._page_shape[0] * self._slab > size:
                raise ValueError(f"{url}: {has}, stored behind one IFD, but not as {n} uncompressed pages in a "
                                 f"row within the file's {size} bytes; {NAME} cannot find its pages")
            self._start = int(start)
        self.voxel_size_nm = _voxel_size(tif, self.axes)

    def __del__(self) -> None:      # the harness never closes arrays; a staged file's handle goes with the array
        if hasattr(self, "tif"):
            self.tif.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region {sorted(region)} names axes the array ({self.axes}) does not have")
        full: dict[str, int | slice] = {**region, **self._fixed}
        idx: list[int | slice] = [0] * self._ndim                  # dropped size-1 axes are index 0
        for i, a in zip(self._keep, self._full_axes):
            idx[i] = full.get(a, slice(None))
        n = len(self._outer)
        keys = np.arange(int(np.prod(self._outer))).reshape(self._outer)[tuple(idx[:n])]   # the pages of the region
        inner = idx[n:]
        if not np.size(keys):       # no page is asked for: the shape the selection has, nothing read
            shape = np.broadcast_to(np.empty((), self.dtype), self._page_shape)[tuple(inner)].shape
            return np.empty(np.shape(keys) + shape, self.dtype)
        pages = [self._page(int(k), inner) for k in np.ravel(keys)]
        out = np.stack(pages).reshape(np.shape(keys) + pages[0].shape)
        return np.array(out, dtype=self.dtype)      # a copy, in the native byte order

    def _page(self, k: int, inner: list[int | slice]) -> np.ndarray:
        """`inner` of page k of the series, in the array's values. Only the rows (indices of the page's first
        axis) that `inner` covers are taken from the file; the part of them that belongs to the array is checked
        (`_same`) before it is cut to what was asked for."""
        lo, hi, first = _rows_of(inner[0], self._page_shape[0])
        with self._lock:
            block = self._rows(k, lo, hi)
        cut = [key if fixed else slice(None) for key, fixed in zip(inner, self._cut)]     # the array's part
        rest = [key for key, fixed in zip(inner, self._cut) if not fixed]                 # the region's part
        if self._cut[0]:
            cut[0] = first
        else:
            rest[0] = first
        return self._same(block[tuple(cut)], k)[tuple(rest)]

    def _rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of page k along the page's first axis, whole in the others, as stored: read from the
        file as bytes when the page is one uncompressed run (`_run`), else decoded from the strips that hold them
        (`_strips`), else cut from the whole page as tifffile decodes it."""
        if hi <= lo:
            return np.empty((0,) + self._page_shape[1:], self._native)
        start = self._run(k)
        fh = self.tif.filehandle
        if start is not None:
            n = (hi - lo) * self._slab
            fh.seek(start + lo * self._slab)
            data = fh.read(n)
            if len(data) != n:
                raise OSError(f"{self._url}: page {k} ends after {len(data)} of the {n} bytes of rows "
                              f"{lo}..{hi - 1}")
            return np.frombuffer(data, self._disk).reshape((hi - lo,) + self._page_shape[1:])
        page = self.tif.series[0].pages[k]
        rps = None if page is None else _strips(page)
        if rps is None:
            return np.asarray(self.tif.asarray(key=k, series=0))[lo:hi]
        key = page.keyframe
        height = key.shape[0]
        first, last = lo // rps, (hi - 1) // rps
        parts = []
        for i in range(first, last + 1):
            fh.seek(page.dataoffsets[i])
            data = fh.read(page.databytecounts[i])
            if len(data) != page.databytecounts[i]:
                raise OSError(f"{self._url}: page {k} strip {i}: {len(data)} of {page.databytecounts[i]} bytes read")
            segment, _, shape = key.decode(data, i)
            rows = min(rps, height - i * rps)
            if segment is None or shape[1] != rows:
                raise ValueError(f"{self._url}: page {k} strip {i} decodes to {shape[1]} rows, not its {rows}")
            parts.append(np.asarray(segment).reshape((rows,) + tuple(key.shape[1:])))
        return np.concatenate(parts)[lo - first * rps:hi - first * rps]

    def _run(self, k: int) -> int | None:
        """Where page k's pixels begin in the file when they lie there as one uncompressed run in the order they
        are read (rows of the page's first axis one after the other), else None. Byte order aside."""
        if not self._final:
            return None
        nbytes = self._page_shape[0] * self._slab
        if self._start is not None:             # one IFD for all pages
            return self._start + k * nbytes
        page = self.tif.series[0].pages[k]
        if page is None:
            return None
        offsets, counts = page.dataoffsets, page.databytecounts       # this page's own, not its keyframe's
        if not offsets or len(offsets) != len(counts) or sum(counts) != nbytes:
            return None
        if any(offsets[i] + counts[i] != offsets[i + 1] for i in range(len(offsets) - 1)):
            return None
        return int(offsets[0])

    def _same(self, a: np.ndarray, k: int) -> np.ndarray:
        """`a`, values of page k as stored, in the array's dtype. With params.dtype, raises ValueError unless
        every value is the same number after the conversion: whole, not negative, finite and within the type."""
        if not self._convert:
            return a
        with np.errstate(invalid="ignore", over="ignore"):      # a NaN or a number outside the type: caught below
            out = a.astype(self.dtype)
        if np.array_equal(out, a):
            return out
        a = a.astype(a.dtype.newbyteorder("="))
        finite = a[np.isfinite(a)]
        whole = finite.size == a.size and bool(np.all(finite == np.trunc(finite)))
        lo, hi = (finite.min().item(), finite.max().item()) if finite.size else (0, 0)   # Python numbers: exact
        has = f"{a.dtype.name} values from {lo} to {hi}" if finite.size else f"{a.dtype.name} values"
        if finite.size != a.size:
            has += f", {a.size - finite.size} of {a.size} NaN or infinite"
        elif not whole:
            has += f", {int(np.count_nonzero(finite != np.trunc(finite)))} of {a.size} not whole numbers"
        fits = [d for d in DTYPES if whole and finite.size and lo >= 0 and hi <= np.iinfo(d).max]
        advice = (f"the smallest of {', '.join(DTYPES)} that holds them is {fits[0]}" if fits else
                  f"none of {', '.join(DTYPES)} holds them; leave params.dtype out to get them as stored")
        raise ValueError(f"{self._url}: page {k} has {has} in the rows read, which params.dtype "
                         f"{self.dtype.name} would change; {advice}")


def _strips(page: tifffile.TiffPage | tifffile.TiffFrame) -> int | None:
    """Rows per strip of a page whose strips can be decoded one by one, each a run of whole rows: not tiled, one
    plane, samples of a pixel together, every strip present, and no JPEG (its strips need the page's tables). None
    for any other page, which is decoded whole."""
    key = page.keyframe
    if key.is_tiled or key.dtype is None or key.imagedepth != 1 or key.compression in JPEG:
        return None
    if key.samplesperpixel != 1 and key.planarconfig != 1:
        return None
    if key.shape[0] != key.imagelength or len(key.shape) != (2 if key.samplesperpixel == 1 else 3):
        return None
    rps = min(int(key.rowsperstrip), key.imagelength)
    offsets, counts = page.dataoffsets, page.databytecounts
    if rps < 1 or len(offsets) != len(counts) or len(offsets) != -(-key.imagelength // rps):
        return None
    if not all(offsets) or not all(counts):
        return None
    return rps


def _voxel_size(tif: tifffile.TiffFile, axes: str) -> dict[str, float] | None:
    """From OME PhysicalSize* or ImageJ unit/spacing + X/YResolution; None when the file doesn't say. Time has no
    entry."""
    out: dict[str, float] = {}
    if tif.is_ome:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        for a in "zyx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if a in axes and isinstance(v, (int, float)) and v > 0 and unit in NM:
                out[a] = float(v) * NM[unit]
    elif tif.is_imagej and (tif.imagej_metadata or {}).get("unit") in NM:
        meta = tif.imagej_metadata
        scale, tags = NM[meta["unit"]], tif.pages[0].tags
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = tags[tag].value if tag in tags else (0, 0)
            if num and den:
                out[a] = den / num * scale
        if "z" in axes and isinstance(meta.get("spacing"), (int, float)) and meta["spacing"] > 0:
            out["z"] = float(meta["spacing"]) * scale
    return out or None


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file (a movie is one array, its frames the file's pages), got "
                         f"{len(src.urls)} urls")
    url = src.urls[0]
    channel = src.params.get("channel")
    if channel is not None and (isinstance(channel, bool) or not isinstance(channel, int)):
        raise ValueError(f"{url}: params.channel must be an integer (0-based), got {channel!r}")
    try:
        tif, access = tifffile.TiffFile(io.open(url)), "plane"
    except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
        tif, access = tifffile.TiffFile(io.fetch(url)), "file"
    return _Series(tif, access, url, src.params.get("axes"), channel, src.params.get("dtype"))
