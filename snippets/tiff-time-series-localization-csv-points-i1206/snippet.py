"""A TIFF time series as one array with its t axis, and the localization table made on it as points.

One url, a TIFF (multi-page or single; a zip member or a plain URL), is the file's first series as tifffile reads
it, every axis kept: a TYX file is tyx, TCYX tcyx, TZCYX tzcyx, and a plain multi-page TIFF whose pages are frames
(tifffile IYX or QYX, which name no time axis) is tyx with `axes: tyx`. Frame i is index i of the file's time axis:
the order of the pages in the file. `channel` presents one channel, `dtype` returns whole, non-negative numbers
stored in another type as unsigned integers of that type, checked to be the numbers the file holds. Of an
uncompressed page only the rows a read asks for are read from the file, of a page compressed in strips only the
strips that hold those rows, and no page of another frame.

Two urls, a localization table and the movie it was made on (in either order, told apart by their first bytes),
are a label on the movie's grid, tyx uint32: the emitters of the table as points. The table is comma-separated
text whose first line names the columns, among them `frame`, `x [nm]` and `y [nm]` (the SimulatedDataset.csv of
ZeroCostDL4Mic's Deep-STORM simulator; the columns ThunderSTORM writes). Label frame i is the rows whose `frame`
is i + 1, and such a row marks column floor(x / pixel_size_nm), row floor(y / pixel_size_nm) with its id: its
number among the table's rows, from 1. Where several rows of a frame fall on one pixel the pixel has the id of
the first of them in the table. Of the movie only the header is read."""
from __future__ import annotations

import csv
import math
import operator
import re
from pathlib import Path
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-time-series-localization-csv-points-i1206"
AXIS = {"T": "t", "Z": "z", "Q": "z", "I": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}   # tifffile letter -> tczyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
DTYPES = ("uint8", "uint16", "uint32")      # what params.dtype may name, smallest first
JPEG = (6, 7, 34892)     # compressions whose strips are not decoded from their own bytes alone (the page's tables)
TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")
POSITION = re.compile(r"([xy]) \[(.+)\]")        # a position column: "x [nm]"
TABLE = ("a localization table: comma-separated text whose first line names the columns, among them frame, "
         "x [nm] and y [nm], one emitter in one frame per line")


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


def _frame_of(region: dict[str, int | slice], axes: str, frames: int) -> int | None:
    """The one frame a region names (SPEC §2: t is an index, never a range), None for an array without t."""
    if set(region) - set(axes):
        raise ValueError(f"region {sorted(region)} names axes the array ({axes}) does not have")
    if "t" not in axes:
        return None
    t = region.get("t")
    if isinstance(t, (bool, slice)) or t is None:
        raise ValueError(f"a region names one frame: t is an index 0..{frames - 1}, not {t!r}")
    t = operator.index(t)
    if not 0 <= t < frames:
        raise IndexError(f"t {t} is not a frame of the series, which has 0..{frames - 1}")
    return t


class _Tiff:
    """The first series of a TIFF, every axis kept but those of size 1 and a channel `channel` fixes."""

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
        self.has = f"tifffile axes {s.axes!r} {tuple(s.shape)}, {self._native.name}"
        has = self.has
        if axes is None:
            axes = "".join(AXIS.get(s.axes[i], "?") for i in self._keep)
            if "?" in axes or len(set(axes)) != len(axes):
                raise ValueError(f"{url}: {has}: the axes do not map to tczyx (T -> t, Z/Q/I -> z, C/S -> c, Y, "
                                 f"X); set params.axes, one letter of tczyx for each of the {len(full_shape)} axes "
                                 f"{full_shape} (with a reason in the binding)")
        elif not isinstance(axes, str) or not set(axes) <= set("tczyx") or len(set(axes)) != len(axes):
            raise ValueError(f"{url}: params.axes {axes!r} must be distinct letters from 'tczyx'; the file has "
                             f"{has}")
        if len(axes) != len(full_shape):
            raise ValueError(f"{url}: params.axes {axes!r} has {len(axes)} letters for the {len(full_shape)} axes "
                             f"{full_shape} of the file ({has})")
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
        self._frames = sizes.get("t", 1)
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
        _frame_of(region, self.axes, self._frames)
        full: dict[str, int | slice] = {**region, **self._fixed}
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


def _tag_pixel_nm(tif: tifffile.TiffFile) -> str:
    """What the first page's baseline resolution tags say a pixel is, as words for an error; they are not the
    array's voxel size (a TIFF written without a scale carries 1 or 72 there)."""
    tags = tif.pages[0].tags
    unit = {2: 25.4e6, 3: 1e7}.get(int(tags["ResolutionUnit"].value) if "ResolutionUnit" in tags else 2)
    said = []
    for a, tag in (("x", "XResolution"), ("y", "YResolution")):
        num, den = tags[tag].value if tag in tags else (0, 0)
        if unit and num and den:
            said.append(f"{a} {unit * den / num:g} nm")
    return ("its TIFF resolution tags say a pixel is " + ", ".join(said)) if said else \
        "its TIFF resolution tags state no pixel size"


class _Points:
    """The rows of a localization table on the grid of their movie: one frame a read, built from the table."""
    access = "plane"         # a read costs nothing but the table, which open holds
    dtype = np.dtype("uint32")

    def __init__(self, axes: str, shape: tuple[int, ...], voxel_size_nm: dict[str, float] | None,
                 frame: np.ndarray, row: np.ndarray, col: np.ndarray, ids: np.ndarray):
        """frame (0-based), row, col and ids of the rows that are shown, sorted by frame."""
        self.axes, self.shape, self.voxel_size_nm = axes, shape, voxel_size_nm
        self._frames = shape[0] if "t" in axes else 1
        self._row, self._col, self._ids = row, col, ids
        self._starts = np.searchsorted(frame, np.arange(self._frames + 1))    # frame i: rows starts[i]..starts[i+1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        t = _frame_of(region, self.axes, self._frames) or 0
        plane = np.zeros(self.shape[-2:], self.dtype)
        rows = slice(self._starts[t], self._starts[t + 1])
        plane[self._row[rows], self._col[rows]] = self._ids[rows]
        return plane[region.get("y", slice(None)), region.get("x", slice(None))].copy()


def _table(text: str, url: str) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    """frame, x and y of every row of the table, in the order of the file, and the nm of one unit of x and y."""
    reader = csv.reader(text.splitlines())
    head = [name.strip() for name in next(reader, [])]
    lower = [name.lower() for name in head]
    where: dict[str, int] = {}
    units: dict[str, str] = {}
    for i, name in enumerate(lower):
        m = POSITION.fullmatch(name)
        key = "frame" if name == "frame" else m.group(1) if m else None
        if key is None:
            continue
        if key in where:
            where[key] = -1                        # named twice
        else:
            where[key] = i
            units[key] = m.group(2).strip() if m else ""
    if sorted(where) != ["frame", "x", "y"] or -1 in where.values():
        raise ValueError(f"{url}: the first line names the columns {head}, not frame, x [unit] and y [unit] once "
                         f"each, separated by commas; {NAME} reads, beside a TIFF, {TABLE}")
    if units["x"] != units["y"] or units["x"] not in NM:
        raise ValueError(f"{url}: the columns {head[where['x']]!r} and {head[where['y']]!r} are not both in one "
                         f"of the units {', '.join(sorted(NM))}")
    columns = [where["frame"], where["x"], where["y"]]
    values: list[list[float]] = []
    for line in reader:
        if not any(field.strip() for field in line):
            continue                                   # an empty line
        try:
            if len(line) != len(head):
                raise ValueError
            values.append([float(line[i]) for i in columns])
        except ValueError:
            raise ValueError(f"{url}: line {reader.line_num} has {len(line)} fields ({line[:8]}), not a number "
                             f"in each of frame, x and y among the {len(head)} columns {head}") from None
    if not values:
        raise ValueError(f"{url}: the table has the columns {head} and no rows")
    table = np.array(values, dtype=np.float64)
    if not np.all(np.isfinite(table)):
        bad = int(np.flatnonzero(~np.isfinite(table).all(axis=1))[0]) + 1
        raise ValueError(f"{url}: row {bad} of the table has a frame, x or y that is NaN or infinite")
    return table[:, 0], table[:, 1], table[:, 2], NM[units["x"]]


def _points(table_url: str, text: str, movie: _Tiff, movie_url: str, pixel_size_nm: object) -> _Points:
    if movie.axes not in ("tyx", "yx"):
        raise ValueError(f"{movie_url}: the movie has {movie.has}, presented as {movie.axes} {movie.shape}; a "
                         "localization table is marked on a movie of frames (tyx). Where the pages are the frames "
                         "and the file does not say so (tifffile IYX or QYX), set params.axes: tyx, as on the raw")
    frames = movie.shape[0] if "t" in movie.axes else 1
    height, width = movie.shape[-2:]
    frame, x, y, unit = _table(text, table_url)
    lo, hi = float(frame.min()), float(frame.max())
    numbers = f"{len(frame)} rows whose frame is {lo:g}..{hi:g} ({len(np.unique(frame))} distinct values)"
    if not np.all(frame == np.floor(frame)):
        raise ValueError(f"{table_url}: {numbers}, not all whole numbers; the frame of a row is the 1-based "
                         f"number of a page of the movie ({movie_url}: {frames} frames)")
    if lo != 1 or hi != frames:
        raise ValueError(f"{table_url}: {numbers}, and the movie ({movie_url}) has {frames} frames: the table's "
                         f"frames are numbered from 1 and must span 1..{frames}, so that frame i of the label "
                         "is the rows whose frame is i + 1. These two files are not a table and its movie, or the "
                         "table counts its frames otherwise")
    spans = (f"x spans {x.min() * unit:.6g}..{x.max() * unit:.6g} nm and y {y.min() * unit:.6g}.."
             f"{y.max() * unit:.6g} nm; a frame of the movie is {width} columns by {height} rows")
    if isinstance(pixel_size_nm, bool) or not isinstance(pixel_size_nm, (int, float)) or \
            not (math.isfinite(pixel_size_nm) and pixel_size_nm > 0):
        raise ValueError(f"{table_url}: params.pixel_size_nm, the size of one movie pixel in nm, is required to "
                         f"place the table's rows (column floor(x / pixel_size_nm), row floor(y / pixel_size_nm)),"
                         f" got {pixel_size_nm!r}. {spans}, so the rows fit the frame from a pixel of "
                         f"{max(x.max() * unit / width, y.max() * unit / height):.6g} nm on; the movie: "
                         f"{_tag_pixel_nm(movie.tif)}. Take the value from the record (voxel_size_nm) or the "
                         "dataset's parameter table, with a reason in the binding")
    col = np.floor(x * unit / pixel_size_nm).astype(np.int64)
    row = np.floor(y * unit / pixel_size_nm).astype(np.int64)
    outside = (col < 0) | (col >= width) | (row < 0) | (row >= height)
    if outside.any():
        raise ValueError(f"{table_url}: with params.pixel_size_nm {pixel_size_nm:g}, {int(outside.sum())} of the "
                         f"{len(col)} rows fall outside the frame: columns {col.min()}..{col.max()}, rows "
                         f"{row.min()}..{row.max()}. {spans}")
    if len(frame) > np.iinfo(np.uint32).max:
        raise ValueError(f"{table_url}: {len(frame)} rows are more ids than uint32 holds")
    ids = np.arange(1, len(frame) + 1, dtype=np.uint32)        # a row's number in the table, from 1
    pixel = ((frame.astype(np.int64) - 1) * height + row) * width + col
    _, shown = np.unique(pixel, return_index=True)             # per pixel of a frame the first of its rows, and
    return _Points(movie.axes, movie.shape, movie.voxel_size_nm,      # sorted by frame, since pixel is
                   frame[shown].astype(np.int64) - 1, row[shown], col[shown], ids[shown])


def _file(io: IO, url: str) -> tuple[BinaryIO | Path, str, bytes]:
    """A file as a range-backed handle, or staged whole where it cannot be read by range (a deflated zip
    member), with the access that makes of a TIFF and its first four bytes."""
    try:
        fh = io.open(url)
    except NeedsFetch:
        path = io.fetch(url)
        with path.open("rb") as staged:
            return path, "file", staged.read(4)
    fh.seek(0)
    head = fh.read(4)
    fh.seek(0)
    return fh, "plane", head


def _int(params: dict, name: str, url: str) -> int | None:
    v = params.get(name)
    if v is not None and (isinstance(v, bool) or not isinstance(v, int)):
        raise ValueError(f"{url}: params.{name} must be an integer (0-based), got {v!r}")
    return v


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) not in (1, 2):
        raise ValueError(f"{NAME} reads one TIFF (the series), or a localization table and its TIFF movie (the "
                         f"table's points), got {len(src.urls)} urls")
    params = src.params
    files = [(url, *_file(io, url)) for url in src.urls]
    tiffs = [f for f in files if f[3] in TIFF_MAGIC]
    if len(src.urls) == 1:
        url, source, access, head = files[0]
        if not tiffs:
            raise ValueError(f"{url}: starts with {head!r}, which is not a TIFF. {NAME} reads one TIFF as a "
                             f"series; with a second url, the TIFF movie it was made on, it reads {TABLE}")
        if params.get("pixel_size_nm") is not None:
            raise ValueError(f"{url}: params.pixel_size_nm places the rows of a localization table; this entry "
                             "has one url, a TIFF, and no table. Leave it out, or give the table as a second url")
        return _Tiff(tifffile.TiffFile(source), access, url, params.get("axes"), _int(params, "channel", url),
                     params.get("dtype"))
    if len(tiffs) != 1:
        starts = ", ".join(f"{url} starts with {head!r}" for url, _, _, head in files)
        raise ValueError(f"{NAME} reads two urls as a localization table and the TIFF movie it was made on: one "
                         f"TIFF and one text file. {starts}")
    movie_url, source, access, _ = tiffs[0]
    table_url, table, _, _ = next(f for f in files if f[3] not in TIFF_MAGIC)
    for name in ("channel", "dtype"):
        if params.get(name) is not None:
            raise ValueError(f"{table_url}: params.{name} is for a TIFF read as a series; the points of a table "
                             "are uint32 on a movie without channels. Leave it out")
    if isinstance(table, Path):
        data = table.read_bytes()
    else:
        with table:
            data = table.read()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{table_url}: starts with {data[:16]!r} and is not UTF-8 text ({e}); {NAME} reads, "
                         f"beside a TIFF, {TABLE}") from None
    movie = _Tiff(tifffile.TiffFile(source), access, movie_url, params.get("axes"), None, None)
    return _points(table_url, text, movie, movie_url, params.get("pixel_size_nm"))
