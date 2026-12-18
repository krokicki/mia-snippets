"""A label only: the molecules that the tracks of a TrackIt result file (a MATLAB v5 MAT-file) place on one frame
of the movie they were found in, as `yx` instance points whose ids are the tracks' numbers.

TrackIt (a single-molecule tracking tool for MATLAB) saves its batch as the variable `batch`, a struct array with
one element per movie:

    batch(i).movieInfo   height, width, frames (the movie's rows, columns and frames), fileName (the movie's file
                         name, '15ms_Image (1).tif'), pathName, frameCycleTime (ms), fileName2, pathName2
    batch(i).results     tracks: a 1 x N cell array, one array per track with one row per detection:
                             column 1  the frame, counted from 1
                             column 2  x, in pixels along the columns, the centre of the first column being 1
                             column 3  y, in pixels along the rows, the centre of the first row being 1
                             columns 4 on: the fit's amplitude, background, width and flags, not read
                         subRegionResults: a struct array, one element per region, whose `name` is read: the
                             first is the tracking region ('Region 1 (tracking-region)'), the others the
                             sub-regions drawn in it ('Region 2': in the tested files the nuclei)
                         tracksSubRoi: one number per track, its region: 0 the tracking region outside every
                             sub-region, 1 the first sub-region, ... (the region's place in subRegionResults - 1)
                         and spotsAll, nonLinkedSpots, trackLengths, ... (not read)
    batch(i).params      the detection and tracking settings (not read)
    batch(i).ROI, batch(i).subROI   the polygons of the tracking region and of its sub-regions (not read)

A detection at frame f of track k (k from 1, its place in `tracks`) marks, on frame t = f - 1 of the movie,

    row floor(y - 0.5), column floor(x - 0.5)       the pixel the position lies in

with k. A track has no row on a frame it was not detected in (a gap), and marks nothing there. Of two tracks on
one pixel the lower number is painted. Every other pixel is 0.

`params.region` names the region (subRegionResults(i).name) whose tracks are marked, and a movie with sub-regions
needs it: TrackIt tracks the whole tracking region, and in the tested files the tracks outside the sub-regions
are mostly noise that the detector finds along the frame's border and in its corners, which the authors' own
track table leaves out. A track keeps its number (its place in `tracks`) whichever region is marked.

`urls` is the one MAT-file. The grid is the movie's as the file states it (movieInfo.height, movieInfo.width), so
the movie itself is not read. `params.movie` names the movie (movieInfo.fileName): it chooses the element of a
batch of several movies, and for a batch of one it is checked against that movie's name. The file is parsed here
(level 5 format: a 128-byte header, then one element per variable, each usually zlib-compressed) with numpy and
the standard library.
"""
import math
import struct
import zlib
from pathlib import Path
from typing import BinaryIO, NamedTuple

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "trackit-mat5-batch-track-points-frame-i1113"
BATCH, RESULTS, MOVIE, TRACKS = "batch", "results", "movieInfo", "tracks"
REGIONS, TRACK_REGION = "subRegionResults", "tracksSubRoi"
MAGIC = b"MATLAB 5.0 MAT-file"
HEADER = 128                        # descriptive text, subsystem offset, version, then the endian indicator
MI_INT8, MI_INT32, MI_UINT32, MI_UTF8, MI_MATRIX, MI_COMPRESSED = 1, 5, 6, 16, 14, 15
STORED = {1: "i1", 2: "u1", 3: "<i2", 4: "<u2", 5: "<i4", 6: "<u4", 7: "<f4", 9: "<f8", 12: "<i8", 13: "<u8",
          16: "u1", 17: "<u2", 18: "<u4"}
CLASSES = {1: "cell", 2: "struct", 3: "object", 4: "char", 5: "sparse", 6: "double", 7: "single", 8: "int8",
           9: "uint8", 10: "int16", 11: "uint16", 12: "int32", 13: "uint32", 14: "int64", 15: "uint64",
           16: "function handle", 17: "opaque"}
CELL, STRUCT, CHAR, OPAQUE = 1, 2, 4, 17
NUMERIC = range(6, 16)
LOGICAL, COMPLEX = 0x02, 0x08       # bits of the array flags' second byte
HEAD = 4096                         # bytes of a variable inflated to learn its name, class and dimensions
FILE_MAX = 512 * 2**20              # a result file longer than this, or a batch that inflates to more than
BATCH_MAX = 2 * 2**30               # this, is not read (the tested batch of 27 movies: 13.8 MB, 24.7 MB inflated)
GRID_MAX = 65536                    # rows or columns of a movie
LISTED = 40                         # movies, fields or variables named in an error
SHOWN = 80                          # runs of frames named in an error
FRAME, X, Y = 0, 1, 2               # the columns of a track's array (MATLAB's 1, 2, 3)
WHAT = ("this snippet reads a TrackIt result file: a MATLAB v5 MAT-file whose variable 'batch' is a struct array "
        "with one element per movie, each with the fields 'movieInfo' (height, width, frames, fileName) and "
        "'results' (tracks: a cell array with one array per track, a row per detection: frame from 1, x, y in "
        "pixels from 1, ...)")
Index = int | slice
Buffer = bytes | memoryview


class _El(NamedTuple):
    """One array (a miMATRIX element) as its header gives it."""
    mclass: int
    flags: int
    dims: tuple[int, ...]
    name: str
    data: int           # offset of what follows the name
    after: int          # offset of the next element

    @property
    def count(self) -> int:
        return math.prod(self.dims)

    def kind(self) -> str:
        if self.mclass == 0:
            return "empty"
        what = "logical" if self.flags & LOGICAL else CLASSES.get(self.mclass, f"class {self.mclass}")
        return f"{what} {list(self.dims)}" if self.mclass != OPAQUE else "object"


EMPTY = _El(0, 0, (0, 0), "", 0, 0)


def _tag(buf: Buffer, pos: int) -> tuple[int, int, int, int]:
    """(type, byte count, data offset, next element's offset) of the sub-element whose tag is at `pos`. A small
    element (1 to 4 data bytes) packs type and count into the first word and the data into the second."""
    word, = struct.unpack_from("<I", buf, pos)
    if word >> 16:
        if word >> 16 > 4:
            raise ValueError(f"a small data element of {word >> 16} bytes")
        return word & 0xFFFF, word >> 16, pos + 4, pos + 8
    n, = struct.unpack_from("<I", buf, pos + 4)
    if pos + 8 + n > len(buf):
        raise ValueError(f"an element of {n} bytes at byte {pos} of {len(buf)}")
    return word, n, pos + 8, pos + 8 + n + (-n % 8)


def _el(buf: Buffer, pos: int, whole: bool = True) -> _El:
    """The miMATRIX element at `pos`, up to its data. An element without a body (a field never set) is EMPTY with
    its own `after`. An opaque object has no dimensions. `whole` False: `buf` holds only the element's start."""
    mtype, n = struct.unpack_from("<II", buf, pos)
    if mtype != MI_MATRIX:
        raise ValueError(f"an element of type {mtype} where a miMATRIX ({MI_MATRIX}) belongs")
    if whole and pos + 8 + n > len(buf):
        raise ValueError(f"a miMATRIX of {n} bytes at byte {pos} of {len(buf)}")
    after = pos + 8 + n + (-n % 8)
    if n == 0:
        return EMPTY._replace(after=after)
    t, n, start, pos = _tag(buf, pos + 8)
    if t != MI_UINT32 or n != 8:
        raise ValueError(f"array flags of type {t} and {n} bytes, not miUINT32 and 8")
    word, = struct.unpack_from("<I", buf, start)
    mclass, flags = word & 0xFF, (word >> 8) & 0xFF
    dims: tuple[int, ...] = ()
    if mclass != OPAQUE:
        t, n, start, pos = _tag(buf, pos)
        if t != MI_INT32 or n % 4:
            raise ValueError(f"dimensions of type {t} and {n} bytes, not miINT32")
        dims = struct.unpack_from(f"<{n // 4}i", buf, start)
        if min(dims, default=0) < 0:
            raise ValueError(f"dimensions {list(dims)}")
    t, n, start, pos = _tag(buf, pos)
    if t != MI_INT8:
        raise ValueError(f"a name of type {t}, not miINT8")
    return _El(mclass, flags, dims, bytes(buf[start:start + n]).decode("latin-1"), pos, after)


def _numbers(buf: Buffer, el: _El) -> np.ndarray | None:
    """A real numeric array's values as float64 in its dimensions, None for anything else. MATLAB stores the
    values column by column, and in a narrower type than the array's class when they fit."""
    if el.mclass not in NUMERIC or el.flags & COMPLEX:
        return None
    if not el.count:
        return np.zeros(el.dims, np.float64)
    t, n, start, _ = _tag(buf, el.data)
    if t not in STORED:
        raise ValueError(f"data of type {t}, not a numeric type")
    stored = np.dtype(STORED[t])
    if n != el.count * stored.itemsize:
        raise ValueError(f"{n} bytes of {stored} where {el.count} values belong")
    return np.frombuffer(buf, stored, el.count, start).astype(np.float64).reshape(el.dims, order="F")


def _number(buf: Buffer, el: _El) -> float | None:
    """The one value of a real numeric scalar."""
    values = _numbers(buf, el) if el.count == 1 else None
    return None if values is None else float(values.reshape(-1)[0])


def _text(buf: Buffer, el: _El) -> str | None:
    """A char array's text (one row), None for anything else."""
    if el.mclass != CHAR:
        return None
    if not el.count:
        return ""
    t, n, start, _ = _tag(buf, el.data)
    if t == MI_UTF8:
        return bytes(buf[start:start + n]).decode("utf-8", "replace")
    if t not in STORED:
        raise ValueError(f"text of type {t}")
    stored = np.dtype(STORED[t])
    return "".join(chr(int(c)) for c in np.frombuffer(buf, stored, n // stored.itemsize, start))


def _cells(buf: Buffer, el: _El) -> list[int]:
    """The offsets of a cell array's cells, in MATLAB's order (columns first)."""
    out, pos = [], el.data
    for _ in range(el.count):
        out.append(pos)
        pos = _el(buf, pos).after
    return out


def _fields(buf: Buffer, el: _El) -> list[dict[str, int]]:
    """A struct array's elements in MATLAB's order, each as the offsets of its fields by name."""
    t, n, start, pos = _tag(buf, el.data)
    if t != MI_INT32 or n != 4:
        raise ValueError(f"a field name length of type {t} and {n} bytes")
    length, = struct.unpack_from("<i", buf, start)
    t, n, start, pos = _tag(buf, pos)
    if t != MI_INT8 or length < 1 or n % length:
        raise ValueError(f"field names of type {t} and {n} bytes, {length} bytes each")
    names = [bytes(buf[start + i * length:start + (i + 1) * length]).split(b"\0")[0].decode("latin-1")
             for i in range(n // length)]
    out = []
    for _ in range(el.count):
        one = {}
        for name in names:
            one[name] = pos
            pos = _el(buf, pos).after
        out.append(one)
    return out


def _listed(items: list[str]) -> str:
    more = f", … ({len(items)} in all)" if len(items) > LISTED else ""
    return ", ".join(items[:LISTED]) + more


def _offers(buf: Buffer, fields: dict[str, int]) -> str:
    """A struct's fields with what each is, for an error."""
    return _listed([f"{name} ({_el(buf, at).kind()})" for name, at in fields.items()]) or "no fields"


def _runs(values: np.ndarray) -> str:
    """Sorted whole numbers as runs, '11..603' or '3, 7..9, ...', at most SHOWN of them."""
    runs: list[list[int]] = []
    for v in np.unique(values).tolist():
        if runs and v == runs[-1][1] + 1:
            runs[-1][1] = v
        else:
            runs.append([v, v])
    text = [str(a) if a == b else f"{a}..{b}" for a, b in runs[:SHOWN]]
    if len(runs) > SHOWN:
        a, b = runs[-1]
        text.append(f"... ({len(runs) - SHOWN} more runs, the last {a if a == b else f'{a}..{b}'})")
    return ", ".join(text)


class _Movie(NamedTuple):
    """One element of the batch: a movie as the file states it, and its tracks' detections."""
    number: int                 # its place in the batch, from 1
    name: str | None            # movieInfo.fileName
    height: int | None
    width: int | None
    frames: int | None
    tracks: list[int] | None    # offsets of the cells of results.tracks; None where the element has none
    regions: list[str | None] | None    # results.subRegionResults(i).name in order; None where results has none
    region_of: np.ndarray | None        # results.tracksSubRoi as whole numbers; None where it is not such
    why: str                    # what is missing, for an error

    def describe(self) -> str:
        size = (f"{self.frames} frames of {self.height} x {self.width}"
                if None not in (self.frames, self.height, self.width) else "no size")
        tracks = f"{len(self.tracks)} tracks" if self.tracks is not None else "no tracks read"
        return f"{self.name!r} ({size}, {tracks})"


def _whole(value: float | None) -> int | None:
    if value is None or not math.isfinite(value) or value != int(value) or value < 0:
        return None
    return int(value)


def _movie(buf: Buffer, number: int, fields: dict[str, int]) -> _Movie:
    """What one element of the batch says; nothing raises here, so that an error can list every movie."""
    name = height = width = frames = tracks = regions = region_of = None
    why = []
    info = _el(buf, fields[MOVIE]) if MOVIE in fields else None
    if info is None or info.mclass != STRUCT or info.count != 1:
        why.append(f"it has no 1 x 1 struct {MOVIE!r}" + (f" ({MOVIE} is {info.kind()})" if info else ""))
    else:
        inner = _fields(buf, info)[0]
        name = _text(buf, _el(buf, inner["fileName"])) if "fileName" in inner else None
        height, width, frames = (_whole(_number(buf, _el(buf, inner[k]))) if k in inner else None
                                 for k in ("height", "width", "frames"))
        if name is None or None in (height, width, frames):
            why.append(f"its {MOVIE} does not give fileName as text and height, width and frames as whole "
                       f"numbers; {MOVIE} has {_offers(buf, inner)}")
    res = _el(buf, fields[RESULTS]) if RESULTS in fields else None
    if res is None or res.mclass != STRUCT or res.count != 1:
        why.append(f"it has no 1 x 1 struct {RESULTS!r}" + (f" ({RESULTS} is {res.kind()}: a movie that was "
                                                           "not analysed)" if res else ""))
    else:
        inner = _fields(buf, res)[0]
        cell = _el(buf, inner[TRACKS]) if TRACKS in inner else None
        if cell is not None and cell.mclass == CELL:
            tracks = _cells(buf, cell)
        elif cell is not None and cell.count == 0:
            tracks = []                                     # MATLAB's [] where no track was found
        else:
            why.append(f"its {RESULTS} has no cell array {TRACKS!r}; {RESULTS} has {_offers(buf, inner)}")
        sub = _el(buf, inner[REGIONS]) if REGIONS in inner else None
        if sub is not None and sub.mclass == STRUCT and sub.count:
            regions = [_text(buf, _el(buf, one["name"])) if "name" in one else None for one in _fields(buf, sub)]
        try:
            of = _numbers(buf, _el(buf, inner[TRACK_REGION])) if TRACK_REGION in inner else None
        except ValueError:
            of = None                                       # _chosen says what is missing, with the regions
        if of is not None and np.isfinite(of).all() and (of == np.floor(of)).all():
            region_of = of.reshape(-1).astype(np.int64)
    return _Movie(number, name, height, width, frames, tracks, regions, region_of, "; ".join(why))


def _tracks(n: int) -> str:
    return f"{n} track{'' if n == 1 else 's'}"


def _chosen(movie: _Movie, region: str | None, url: str) -> np.ndarray:
    """Which of the movie's tracks are marked, one bool per track: those of the region named. A movie without
    sub-regions has one region, the tracking region, and all its tracks are in it."""
    n, names, of = len(movie.tracks or []), movie.regions, movie.region_of
    if names is None:
        if region is not None:
            raise ValueError(f"params.region {region!r}: {url} names no regions for {movie.name!r} (its {RESULTS} "
                             f"have no struct array {REGIONS!r}), so every track is marked: leave region out")
        return np.ones(n, bool)
    sound = of is not None and of.size == n and (not n or (of.min() >= 0 and of.max() < len(names)))
    listed = _listed([f"{name!r} ({_tracks(int((of == i).sum()))})" if sound else repr(name)
                      for i, name in enumerate(names)])
    offers = (f"{movie.name!r} in {url} has {_tracks(n)} in {len(names)} "
              f"region{'s' if len(names) > 1 else ''} ({RESULTS}.{REGIONS}(i).name): {listed}. The first is the "
              "tracking region, with the tracks that begin outside every sub-region drawn in it; the others are "
              f"the sub-regions (batch.subROI), each with the tracks that begin in it ({RESULTS}.{TRACK_REGION})")
    if len(names) > 1 and not sound:
        raise ValueError(f"{RESULTS}.{TRACK_REGION} does not give a region (0..{len(names) - 1}, its place in "
                         f"{REGIONS} less 1) for each track, so a region's tracks cannot be told apart. {offers}")
    if region is None:
        if len(names) == 1:
            return np.ones(n, bool)
        raise ValueError("params.region is not set, and the movie has sub-regions: set it to the name of the "
                         f"region whose tracks are the molecules to mark. {offers}")
    at = [i for i, name in enumerate(names) if name == region]
    if len(at) != 1:
        found = "is not a region"
        if at:
            found = f"is the name of {len(at)} regions, which this snippet cannot tell apart"
        raise ValueError(f"params.region {region!r} {found}. {offers}")
    return of == at[0] if len(names) > 1 else np.ones(n, bool)


def _batch(data: bytes, url: str) -> tuple[Buffer, list[dict[str, int]]]:
    """The inflated variable `batch` and its elements' fields."""
    view, pos = memoryview(data), HEADER
    found: tuple[int, int, bool] | None = None
    names = []
    while pos < len(data):
        try:
            mtype, n = struct.unpack_from("<II", data, pos)
            if pos + 8 + n > len(data):
                raise ValueError(f"its {n} bytes run past the end of the file ({len(data)} bytes)")
            if mtype == MI_COMPRESSED:
                el = _el(zlib.decompressobj().decompress(view[pos + 8:pos + 8 + n], HEAD), 0, False)
            elif mtype == MI_MATRIX:
                el = _el(view[pos:pos + min(8 + n, HEAD)], 0, False)
            else:
                raise ValueError(f"type {mtype}, neither miMATRIX ({MI_MATRIX}) nor miCOMPRESSED ({MI_COMPRESSED})")
        except (ValueError, struct.error, zlib.error) as e:
            raise ValueError(f"{url}: the element at byte {pos} is not a MAT v5 variable: {e}") from None
        if el.name:                                         # an unnamed element is MATLAB's own (subsystem data)
            names.append(f"{el.name!r} ({el.kind()})")
            if el.name == BATCH and el.mclass == STRUCT and found is None:
                found = (pos, n, mtype == MI_COMPRESSED)
        pos += 8 + n            # top-level elements follow each other without padding
    if found is None:
        raise ValueError(f"{url} has no struct variable {BATCH!r}; {WHAT}. The file holds "
                         f"{_listed(names) or 'no variables'}")
    pos, n, compressed = found
    buf: Buffer = view[pos:pos + 8 + n]
    if compressed:
        try:
            buf = zlib.decompressobj().decompress(view[pos + 8:pos + 8 + n], BATCH_MAX + 1)
        except zlib.error as e:
            raise ValueError(f"{url}: variable {BATCH!r} is damaged: {e}") from None
        if len(buf) > BATCH_MAX:
            raise ValueError(f"{url}: variable {BATCH!r} inflates to more than {BATCH_MAX} bytes, which this "
                             "snippet does not read")
    return buf, _fields(buf, _el(buf, 0))


def _detections(buf: Buffer, movie: _Movie, url: str) -> tuple[np.ndarray, np.ndarray]:
    """Every detection of the movie's tracks as (track number from 1, [frame, x, y])."""
    ids, rows = [], []
    for k, at in enumerate(movie.tracks or [], start=1):
        el = _el(buf, at)
        if not el.count:
            continue                                        # an empty cell keeps its number and marks nothing
        values = _numbers(buf, el)
        if values is None or values.ndim != 2 or values.shape[1] < 3:
            raise ValueError(f"{url}: track {k} of {movie.name!r} is {el.kind()}, not a real array with a row per "
                             "detection and the columns frame, x, y, ... as TrackIt writes it")
        ids.append(np.full(len(values), k, np.int64))
        rows.append(values[:, :3])
    if not ids:
        return np.zeros(0, np.int64), np.zeros((0, 3))
    return np.concatenate(ids), np.concatenate(rows)


class _Points:
    """yx instance ids: each track's number at the pixel of its detection on one frame, every other pixel 0."""
    axes: str = "yx"
    access: str = "plane"       # a plane costs no bytes (the file is read at open): the harness may search it whole
    voxel_size_nm: dict[str, float] | None = None       # the file gives no pixel size

    def __init__(self, shape: tuple[int, int], rows: np.ndarray, cols: np.ndarray, ids: np.ndarray) -> None:
        self.shape: tuple[int, ...] = shape
        self.dtype: np.dtype = np.dtype("uint32")
        self._rows, self._cols, self._ids = rows, cols, ids     # one entry per marked pixel

    def read(self, region: dict[str, Index]) -> np.ndarray:
        ny, nx = self.shape
        y, x = (region.get(a, slice(None)) for a in self.axes)
        rows, cols = np.arange(ny)[y], np.arange(nx)[x]         # an int out of range raises
        ys, xs = np.atleast_1d(rows), np.atleast_1d(cols)
        out = np.zeros((ys.size, xs.size), self.dtype)
        if out.size and self._ids.size:
            # where each row and column of the grid lies in the region, -1 outside it
            at_y, at_x = np.full(ny, -1), np.full(nx, -1)
            at_y[ys], at_x[xs] = np.arange(ys.size), np.arange(xs.size)
            j, i = at_y[self._rows], at_x[self._cols]
            inside = (j >= 0) & (i >= 0)
            out[j[inside], i[inside]] = self._ids[inside]
        return out.reshape(rows.shape + cols.shape)


def _read(io: IO, url: str) -> bytes:
    """The file's bytes, by range where it can be read so, staged whole where not (a deflated zip member). Its
    first bytes are looked at before the rest is read, so that a file that is not a result costs its header."""
    try:
        file: BinaryIO | Path = io.open(url)
    except NeedsFetch:
        file = io.fetch(url)
    with (open(file, "rb") if isinstance(file, Path) else file) as fh:
        head = fh.read(HEADER)
        if head[:8] == b"\x89HDF\r\n\x1a\n" or head[:10] == b"MATLAB 7.3":
            raise ValueError(f"{url} is a MATLAB v7.3 MAT-file (HDF5), which this snippet does not read (the "
                             f"files of the tool MatlabTrack are such, and are not TrackIt results); {WHAT}")
        if len(head) < HEADER or head[:len(MAGIC)] != MAGIC:
            raise ValueError(f"{url} is not a MATLAB v5 MAT-file: it starts {head[:20]!r}; {WHAT}")
        if head[126:128] != b"IM":
            raise ValueError(f"{url}: endian indicator {head[126:128]!r}, not b'IM': a big-endian (b'MI') or "
                             "damaged MAT-file, which this snippet does not read")
        size = fh.seek(0, 2)
        if size > FILE_MAX:
            raise ValueError(f"{url} has {size} bytes, more than the {FILE_MAX} this snippet reads of a result "
                             "file")
        fh.seek(0)
        return fh.read()


def open_array(src: Source, io: IO) -> Array:
    t, wanted, region = src.params.get("t"), src.params.get("movie"), src.params.get("region")
    if t is not None and (isinstance(t, bool) or not isinstance(t, int)):
        raise ValueError(f"params.t must be a whole number (a 0-based frame of the movie), got {t!r}")
    if wanted is not None and not isinstance(wanted, str):
        raise ValueError(f"params.movie must be text (a movie's file name, movieInfo.fileName), got {wanted!r}")
    if region is not None and not isinstance(region, str):
        raise ValueError(f"params.region must be text (a region's name, {RESULTS}.{REGIONS}(i).name), got "
                         f"{region!r}")
    if len(src.urls) != 1:
        raise ValueError(f"{NAME}: urls is one TrackIt result file (.mat; the movie is not read: its size is "
                         f"taken from the file's movieInfo); got {', '.join(src.urls) or 'no urls'}")
    url = src.urls[0]
    data = _read(io, url)
    try:
        buf, elements = _batch(data, url)
        movies = [_movie(buf, n, fields) for n, fields in enumerate(elements, start=1)]
    except (struct.error, IndexError) as e:
        raise ValueError(f"{url}: variable {BATCH!r} is damaged: {e}") from None
    if not movies:
        raise ValueError(f"{url}: {BATCH!r} is an empty struct array: a batch without movies; {WHAT}")
    holds = (f"{url} holds the tracks of {len(movies)} movie{'s' if len(movies) > 1 else ''} (batch(i)."
             f"movieInfo.fileName): {_listed([m.describe() for m in movies])}")

    if wanted is None and len(movies) > 1:
        raise ValueError(f"params.movie is not set, and a label is one movie's: set it to the file name of the "
                         f"movie the paired raw reads. {holds}")
    chosen = movies if wanted is None else [m for m in movies if m.name == wanted]
    if len(chosen) != 1:
        found = "is not a movie of this file"
        if chosen:
            found = (f"is the name of {len(chosen)} movies of this file "
                     f"({', '.join(f'batch({m.number})' for m in chosen)}), which this snippet cannot tell apart")
        raise ValueError(f"params.movie {wanted!r} {found}. {holds}")
    movie = chosen[0]
    if movie.why:
        fields = elements[movie.number - 1]
        raise ValueError(f"{url}: batch({movie.number}) is not a movie with tracks: {movie.why}. batch has the "
                         f"fields {_offers(buf, fields)}; {WHAT}")
    h, w, frames = movie.height, movie.width, movie.frames
    if not (1 <= h <= GRID_MAX and 1 <= w <= GRID_MAX and frames >= 1):
        raise ValueError(f"{url}: {MOVIE} of {movie.name!r} gives height {h}, width {w} and frames {frames}, "
                         "which is not a movie's size")

    keep = _chosen(movie, region, url)
    whose = _tracks(int(keep.sum())) + (f" of region {region!r}" if region is not None else "")
    try:
        ids, det = _detections(buf, movie, url)
    except (struct.error, IndexError) as e:
        raise ValueError(f"{url}: {RESULTS}.{TRACKS} of {movie.name!r} is damaged: {e}") from None
    ids, det = ids[keep[ids - 1]], det[keep[ids - 1]]       # the region's tracks, under their own numbers
    if not ids.size:
        raise ValueError(f"{url}: the {whose} of {movie.name!r} have no detection ({RESULTS}.{TRACKS} holds "
                         f"{len(movie.tracks)} tracks), so no frame of it has a label")
    if not np.isfinite(det).all() or (det[:, FRAME] != np.floor(det[:, FRAME])).any():
        bad = int(np.flatnonzero(~np.isfinite(det).all(axis=1) | (det[:, FRAME] != np.floor(det[:, FRAME])))[0])
        raise ValueError(f"{url}: a detection of track {int(ids[bad])} of {movie.name!r} has frame, x, y "
                         f"{det[bad].tolist()}: the frame is not a whole number or a value is not finite")
    frame = det[:, FRAME].astype(np.int64) - 1              # TrackIt counts frames from 1
    # MATLAB counts pixels from 1 and a pixel's index is its centre's position, so pixel 1 spans 0.5 to 1.5
    row, col = (np.floor(det[:, k] - 0.5).astype(np.int64) for k in (Y, X))
    outside = np.flatnonzero((frame < 0) | (frame >= frames) | (row < 0) | (row >= h) | (col < 0) | (col >= w))
    if outside.size:
        i = int(outside[0])
        lo, hi = det.min(axis=0), det.max(axis=0)
        raise ValueError(f"{outside.size} of the {ids.size} detections of the {whose} of {movie.name!r} in {url} "
                         f"lie outside the movie, which has {frames} frames of {h} rows and {w} columns ({MOVIE}): "
                         f"the first "
                         f"is of track {int(ids[i])} at frame {det[i, FRAME]:g}, x {det[i, X]:.2f}, y "
                         f"{det[i, Y]:.2f}. The detections span frames {lo[FRAME]:g} to {hi[FRAME]:g}, x "
                         f"{lo[X]:.2f} to {hi[X]:.2f} and y {lo[Y]:.2f} to {hi[Y]:.2f}, counted from 1 (a pixel "
                         "spans its number - 0.5 to + 0.5). A detection outside the movie is refused, not dropped")

    have = (f"The {whose} of {movie.name!r} have detections on {np.unique(frame).size} of its {frames} frames, "
            f"counted from 0 as t is: {_runs(frame)}")
    if t is None and frames > 1:
        raise ValueError(f"params.t is not set: {movie.name!r} has {frames} frames (t 0..{frames - 1}) and a "
                         f"label is one frame, the t of the raw it pairs with. {have}")
    t = t or 0
    if not 0 <= t < frames:
        raise ValueError(f"params.t {t} is not a frame of {movie.name!r}, which has {frames} (0..{frames - 1}). "
                         f"{have}")
    here = np.flatnonzero(frame == t)
    if not here.size:
        raise ValueError(f"{url}: none of the {whose} of {movie.name!r} has a detection on frame {t} (params.t; "
                         f"TrackIt's frame {t + 1}), so the label would be empty. {have}")
    here = here[np.argsort(ids[here], kind="stable")]       # of two tracks on one pixel the lower number stays
    _, kept = np.unique(row[here] * w + col[here], return_index=True)
    here = here[kept]
    return _Points((h, w), row[here], col[here], ids[here].astype(np.uint32))
