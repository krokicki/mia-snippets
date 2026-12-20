"""A TIFF time series as one array with a t axis, and the per-frame point tables made on it as a points label
with the same t.

A raw is one TIFF (a zip member or a plain URL), read with tifffile and presented with every axis it has: an
ImageJ stack with frames (tifffile TYX) is tyx, TCYX is tcyx, TZCYX is tzcyx. A read names one frame and reads
the pages of that frame only. A file whose pages have no named axis (tifffile Q or I: a plain multi-page TIFF)
says nothing about what its pages are, so `axes` names them (tyx: the pages are frames, in page order).
`channel` presents one channel, `dtype` the same whole numbers in an unsigned integer type, checked.

A label is the point tables of one movie: one .npy file per frame (`division_position<N>.npy`, N the 0-based
frame, taken from the name and checked against the file's third column), rows [row, column, frame] in pixels,
given with the movie they were made on. It is tyx on the movie's grid, 0 where no point is and the point's
1-based row number in its frame's file at its pixel. A frame's file is read when that frame is read."""
from __future__ import annotations

import operator
import re
from io import BytesIO
from pathlib import Path

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-time-series-npy-frame-points-i1224"
AXIS = {"T": "t", "Z": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}       # the tifffile letters that name an axis
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
DTYPES = ("uint8", "uint16", "uint32")      # what params.dtype may name, smallest first
JPEG = (6, 7, 34892)     # compressions whose strips are not decoded from their own bytes alone (the page's tables)
NUMBER = re.compile(r"(\d+)\.npy$", re.IGNORECASE)      # the frame a point file is of: the digits its name ends in
ID = np.dtype("uint16")                                 # a label's type: a point's row number in its file
SHOWN = 10                                              # how many names, numbers or points an error spells out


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


def _frame_of(region: dict[str, int | slice], frames: int, url: str) -> int:
    """The one frame a region names (SPEC §2: t is an index in every region)."""
    t = region.get("t")
    if t is None or isinstance(t, slice):
        raise ValueError(f"{url}: a read names one frame, t as an index in 0..{frames - 1}, not {t!r}")
    t = operator.index(t)
    if not 0 <= t < frames:
        raise IndexError(f"{url}: frame {t} is not one of 0..{frames - 1}")
    return t


def _runs(numbers: list[int]) -> str:
    """Sorted whole numbers as runs: 0..3, 7, 9..12."""
    out: list[str] = []
    for n in numbers:
        if out and n == last + 1:
            out[-1] = f"{first}..{n}"
        else:
            first = n
            out.append(str(n))
        last = n
    return ", ".join(out)


class _Tiff:
    """The first series of a TIFF with every axis longer than 1 (and y, x), frames along t."""

    def __init__(self, tif: tifffile.TiffFile, access: str, url: str, axes: str | None, channel: int | None,
                 dtype: str | None):
        self.tif, self.access, self._url = tif, access, url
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
        self.has = has
        if axes is None:
            axes = "".join(AXIS.get(s.axes[i], "?") for i in self._keep)
            if "?" in axes or len(set(axes)) != len(axes):
                unnamed = [f"{s.axes[i]!r} of {int(s.shape[i])}" for i in self._keep if s.axes[i] not in AXIS]
                what = (f"the file does not say what its axis {' and '.join(unnamed)} is (a plain multi-page TIFF "
                        "names no axis for its pages)" if unnamed else "two of its axes map to one letter")
                example = "tzc"[:len(full_shape) - 2] + "yx"
                raise ValueError(f"{url}: {has}: {what}; set params.axes, one letter of tczyx for each of the "
                                 f"{len(full_shape)} axes {full_shape}: {example!r} where the first is time (the "
                                 "pages are frames, in page order), with z in its place where the pages are the "
                                 "planes of a stack (with a reason in the binding)")
        elif not isinstance(axes, str) or not set(axes) <= set("tczyx") or len(set(axes)) != len(axes):
            raise ValueError(f"{url}: params.axes {axes!r} must be distinct letters from 'tczyx'; the file has "
                             f"{has}")
        if len(axes) != len(full_shape):
            raise ValueError(f"{url}: params.axes {axes!r} has {len(axes)} letters for the {len(full_shape)} axes "
                             f"{full_shape} of the file ({has})")
        if not {"y", "x"} <= set(axes):
            raise ValueError(f"{url}: params.axes {axes!r} names no y or no x; the file has {has}")
        self._full_axes = axes
        sizes = dict(zip(axes, full_shape))
        self._fixed: dict[str, int] = {}               # the axes the array does not present, and the index read on each
        if channel is not None:
            if "c" not in axes:
                raise ValueError(f"{url}: params.channel is set, but {has} map to {axes!r}, which has no channel "
                                 "axis; leave channel out")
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
        letter = dict(zip(self._keep, axes))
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
        if "t" in self.axes:
            full["t"] = _frame_of(region, self.shape[self.axes.index("t")], self._url)
        idx: list[int | slice] = [0] * self._ndim                  # dropped size-1 axes are index 0
        for i, a in zip(self._keep, self._full_axes):
            idx[i] = full.get(a, slice(None))
        n = len(self._outer)
        keys = np.arange(int(np.prod(self._outer))).reshape(self._outer)[tuple(idx[:n])]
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
        if start is not None:
            fh, n = self.tif.filehandle, (hi - lo) * self._slab
            with fh.lock:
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
        fh, parts = self.tif.filehandle, []
        for i in range(first, last + 1):
            with fh.lock:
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
    """From OME PhysicalSize* or ImageJ unit/spacing + X/YResolution; None when the file doesn't say."""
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


class _Points:
    """The point tables of a movie's frames as a tyx label on its grid. A frame's file is fetched and checked at
    the first read of that frame and its points are kept; nothing but the frame asked for is read."""
    axes = "tyx"
    access = "plane"        # a file per frame: a box costs its frame's file

    def __init__(self, io: IO, files: dict[int, str], shape: tuple[int, int, int],
                 voxel_size_nm: dict[str, float] | None, drop: bool, movie: str):
        self._io, self._files, self._drop, self._movie = io, files, drop, movie
        self.shape, self.dtype, self.voxel_size_nm = shape, ID, voxel_size_nm
        self._points: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}    # frame -> rows, columns, ids

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region {sorted(region)} names axes the array ({self.axes}) does not have")
        t = _frame_of(region, self.shape[0], self._movie)
        if t not in self._points:
            self._points[t] = self._frame(t)
        rows, cols, ids = self._points[t]
        plane = np.zeros(self.shape[1:], ID)
        # two points on one pixel: the first of them (ids ascend with the rows) stays
        pixels, first = np.unique(rows * self.shape[2] + cols, return_index=True)
        plane.reshape(-1)[pixels] = ids[first]
        return plane[region.get("y", slice(None)), region.get("x", slice(None))]

    def _frame(self, t: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """The pixels (rows, columns) and ids of frame t's points, from its file; none for a frame without one
        (params.missing: empty) or with an empty file."""
        none = np.empty(0, np.int64)
        url = self._files.get(t)
        if url is None:
            return none, none, none
        try:
            a = np.load(BytesIO(Path(self._io.fetch(url)).read_bytes()), allow_pickle=False)
        except (ValueError, EOFError) as e:
            raise ValueError(f"{url}: not a .npy array that numpy reads without pickle ({e})") from None
        if not isinstance(a, np.ndarray):
            raise ValueError(f"{url}: an archive of arrays (.npz), not one .npy array")
        if a.size == 0:             # a frame without points: the tested files hold float64 arrays of shape (0,)
            return none, none, none
        if a.ndim != 2 or a.shape[1] != 3 or a.dtype.kind not in "iu":
            raise ValueError(f"{url}: {a.dtype.name} {a.shape}; a point file is a whole-number array of shape "
                             "(rows, 3), a row [row, column, frame] in pixels, or an empty array")
        if len(a) > np.iinfo(ID).max:
            raise ValueError(f"{url}: {len(a)} rows; a point's id is its row number, at most {np.iinfo(ID).max}")
        a = a.astype(np.int64)
        if np.any(a[:, 2] != t):
            others = sorted(set(a[:, 2].tolist()) - {t})
            raise ValueError(f"{url}: the file is named as frame {t}, but its third column holds "
                             f"{', '.join(str(v) for v in others[:SHOWN])}{' ...' if len(others) > SHOWN else ''} "
                             f"in {int(np.count_nonzero(a[:, 2] != t))} of its {len(a)} rows; the name and the "
                             "column do not agree on the frame, so the file is not read")
        rows, cols, ids = a[:, 0], a[:, 1], np.arange(1, len(a) + 1)
        inside = (rows >= 0) & (rows < self.shape[1]) & (cols >= 0) & (cols < self.shape[2])
        if not inside.all() and not self._drop:
            out = np.flatnonzero(~inside)
            shown = ", ".join(f"row {i + 1} [{rows[i]}, {cols[i]}]" for i in out[:SHOWN])
            raise ValueError(f"{url}: {len(out)} of {len(a)} points lie outside the frame of {self.shape[1]} rows "
                             f"x {self.shape[2]} columns ({shown}{' ...' if len(out) > SHOWN else ''}; row "
                             f"{rows.min()}..{rows.max()}, column {cols.min()}..{cols.max()}). Set params.outside: "
                             "drop to leave such points unmarked (they are on no pixel of the frame; with a "
                             "reason in the binding), where the points are otherwise on this movie's grid")
        return rows[inside], cols[inside], ids[inside]


def _int(params: dict, name: str, url: str) -> int | None:
    v = params.get(name)
    if v is not None and (isinstance(v, bool) or not isinstance(v, int)):
        raise ValueError(f"{url}: params.{name} must be an integer (0-based), got {v!r}")
    return v


def _choice(params: dict, name: str, choices: tuple[str, ...], url: str) -> str:
    v = params.get(name, choices[0])
    if v not in choices:
        raise ValueError(f"{url}: params.{name} {v!r} is not one of {', '.join(choices)} ({choices[0]} is the "
                         "default)")
    return v


def _tiff(io: IO, url: str, axes: str | None, channel: int | None, dtype: str | None) -> _Tiff:
    try:
        fh, access = io.open(url), "plane"
    except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
        fh, access = io.fetch(url), "file"
    try:
        tif = tifffile.TiffFile(fh)
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url}: not a TIFF ({e}). {NAME} reads one TIFF as a raw, and as a label the .npy point "
                         "files of a movie's frames with that movie (one TIFF)") from None
    return _Tiff(tif, access, url, axes, channel, dtype)


def _frames(tables: list[str], frames: int, missing: str, movie: str) -> dict[int, str]:
    """The point file of each frame, by the number its name ends in (the 0-based frame), checked against the
    movie's frames. Names sorted as text are not that order (…1, …10, …2), so the order is never taken from them."""
    files: dict[int, str] = {}
    unnumbered = [u for u in tables if not NUMBER.search(u)]
    if unnumbered:
        raise ValueError(f"{len(unnumbered)} of the {len(tables)} point files have a name that does not end in a "
                         f"number before .npy ({', '.join(unnumbered[:SHOWN])}{' ...' if len(unnumbered) > SHOWN else ''}"
                         "); the frame of a file is that number, 0 for the first frame")
    for u in tables:
        n = int(NUMBER.search(u).group(1))
        if n in files:
            raise ValueError(f"two point files are numbered {n}: {files[n]} and {u}; bind the files of one movie, "
                             "one per frame")
        files[n] = u
    numbers = sorted(files)
    if numbers[-1] >= frames:
        raise ValueError(f"the {len(numbers)} point files are numbered {_runs(numbers)} and {movie} has {frames} "
                         f"frames, 0..{frames - 1}: a file's number is its 0-based frame, so these are not the "
                         "files of this movie (or count its frames another way)")
    absent = sorted(set(range(frames)) - set(files))
    if absent and missing == "error":
        raise ValueError(f"{movie} has {frames} frames and {len(absent)} of them have no point file: frame "
                         f"{_runs(absent)} (the {len(numbers)} files are numbered {_runs(numbers)}). Set "
                         "params.missing: empty to present those frames without points, where the deposit shows "
                         "that a frame without a file has none (with a reason in the binding)")
    if not absent and missing == "empty":
        raise ValueError(f"params.missing is 'empty', but every frame 0..{frames - 1} of {movie} has a point file; "
                         "leave missing out")
    return files


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    urls = [u for given in src.urls for u in io.expand(given)]
    tables = [u for u in urls if u.lower().endswith(".npy")]
    others = [u for u in urls if not u.lower().endswith(".npy")]
    if len(others) != 1:
        raise ValueError(f"{NAME} reads one TIFF (a raw), or the .npy point files of a movie's frames with that "
                         f"one TIFF movie (a label); got {len(tables)} .npy files and {len(others)} other urls"
                         f"{': ' + ', '.join(others[:SHOWN]) if others else ''}")
    url = others[0]
    channel = _int(params, "channel", url)
    if not tables:
        for name in ("missing", "outside"):
            if name in params:
                raise ValueError(f"{url}: params.{name} is for a label (.npy point files with their movie); the "
                                 "urls name one TIFF, a raw: leave it out")
        return _tiff(io, url, params.get("axes"), channel, params.get("dtype"))
    for name in ("channel", "dtype"):
        if params.get(name) is not None:
            raise ValueError(f"{url}: params.{name} is for a raw (one TIFF); the urls name {len(tables)} .npy "
                             "point files and their movie, a label: leave it out")
    missing = _choice(params, "missing", ("error", "empty"), url)
    outside = _choice(params, "outside", ("error", "drop"), url)
    movie = _tiff(io, url, params.get("axes"), None, None)
    sizes = dict(zip(movie.axes, movie.shape))
    if "t" not in sizes or "z" in sizes:
        raise ValueError(f"{url}: {movie.has} opens as {movie.axes} {movie.shape}; the point files are one per "
                         "frame of a movie with t, y and x and no z"
                         + ("" if "t" in sizes else " (params.axes names the pages of a plain multi-page TIFF)"))
    files = _frames(tables, sizes["t"], missing, url)
    voxel = {a: v for a, v in (movie.voxel_size_nm or {}).items() if a in "yx"} or None
    return _Points(io, files, (sizes["t"], sizes["y"], sizes["x"]), voxel, outside == "drop", url)

