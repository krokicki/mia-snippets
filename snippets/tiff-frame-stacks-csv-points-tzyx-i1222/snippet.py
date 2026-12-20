"""A time series kept as one ImageJ TIFF z-stack per time point, as one `tzyx` array, and the points of a
comma-separated table of positions (detections, or the rows of tracks) marked on that array's grid.

The urls decide what is read:

- the stacks alone (`1_CH00_000000.tif` ... `1_CH00_000029.tif`): the raw, `tzyx`, in the files' own dtype. Frame i
  is the file with the i-th smallest number, the number being the last run of digits in the file's name before its
  extension; the rest of the name is the same in every file of one array.
- one table and the stacks its raw is bound with: a label on the raw's grid, `tzyx`. A row of the table is one
  point at one frame: its `t` is the number in a stack's file name, its `z`, `y`, `x` are voxel indices of that
  stack (plane, row, column; a voxel's centre is at its index), each rounded to the nearest. A point marks one
  voxel with `track_id + 1` where the table has a `track_id` column, else with the number of its row (from 1);
  every other voxel is 0. The table names its columns in its first line (`t,z,y,x,amp,int`), or, where its first
  line is numbers, `params.columns` names them (`[track_id, t, z, y, x]`).

A stack is an ImageJ TIFF whose first IFD describes the whole file: `images=` planes of one uncompressed strip
each, one after another behind the header, as ImageJ itself reads them. Of the first file the header is read at
open; every other file's header is read, and compared with the first's, when a plane of that frame is asked for
(the planes do not begin at the same byte in every file). `read` fetches the rows the region covers, of the planes
it covers, and no more. A table is read whole at open.
"""
import math
import re
import struct
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-frame-stacks-csv-points-tzyx-i1222"
STACK = re.compile(r"\.tiff?$", re.IGNORECASE)                  # a url with this name is a stack, any other a table
NUMBERED = re.compile(r"^(.*?)([0-9]+)(\.[A-Za-z0-9.]+)$")      # 1_CH00_000017.tif -> '1_CH00_', '000017', '.tif'
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
UNIT_NM = {"nm": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "microns": 1e3, "mm": 1e6, "cm": 1e7,
           "m": 1e9, "inch": 25.4e6}        # ImageJ's `unit=`, in nm; µ as U+00B5 and as the Greek letter
SAMPLE_KINDS = {1: "u", 2: "i", 3: "f"}     # TIFF SampleFormat -> numpy kind
BATCH = 64 << 20                # bytes of plane rows asked for in one call
TABLE_MAX = 64 << 20            # a row is under 100 bytes; more than this is not one recording's points
ID_MAX = 2**32 - 2              # track_id + 1 must fit uint32
SHOWN = 8                       # names, runs or columns that an error quotes at most
NEEDED = ("t", "z", "y", "x")
TRACK = "track_id"
READS = ("this snippet reads ImageJ TIFF z-stacks, one file per time point (the frame's number at the end of the "
         "file name), as a tzyx raw, and with them one comma-separated table of points (columns t, z, y, x and "
         "optionally track_id, named by its first line or by params.columns) as a tzyx label")
Index = int | slice


class _Stack(NamedTuple):
    """What one file's header says: `n` planes of `yx` pixels, stored as `stored`, plane 0 at byte `start` and the
    others behind it."""
    url: str
    n: int
    yx: tuple[int, int]
    stored: str                 # dtype as stored ('>u2')
    start: int
    voxel: dict[str, float] | None
    staged: bool                # fetched whole: the server does not answer ranges


def _split(url: str) -> tuple[str, str | None]:
    """(file url, member after `::`; None for a plain url)."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    """The file's name: what follows the last `/` of a url, without a query."""
    return url.partition("?")[0].rstrip("/").rsplit("/", 1)[-1]


def _some(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "") or "none"


def _runs(values: list[int]) -> str:
    """Sorted whole numbers as runs: '0..29' or '0..3, 7, 9..12'."""
    runs: list[str] = []
    first = last = values[0]
    for v in values[1:] + [None]:
        if v is not None and v == last + 1:
            last = v
            continue
        runs.append(str(first) if first == last else f"{first}..{last}")
        first = last = v
    return _some(runs)


def _frames(urls: list[str]) -> list[tuple[int, str]]:
    """(frame number, url) of every stack, in frame order: the number is the last run of digits of the file's name
    before its extension, and the rest of the name is the same in every file."""
    kinds: dict[tuple[str, str], list[tuple[int, str]]] = {}
    for url in urls:
        got = NUMBERED.match(_name(url))
        if got is None:
            raise ValueError(f"{url}: the file's name {_name(url)!r} does not end in a number before its extension "
                             "(1_CH00_000017.tif); the number is the file's frame, and without it the order of "
                             f"the frames is not known. {READS}")
        kinds.setdefault((got.group(1), got.group(3)), []).append((int(got.group(2)), url))
    if len(kinds) > 1:
        raise ValueError(
            f"the {len(urls)} stacks are of {len(kinds)} series: "
            + _some([f"{len(v)} named {a}<frame>{b}" for (a, b), v in kinds.items()])
            + ". The files of one array differ in their frame number alone: bind each series (each channel) as its "
            "own array, and give a label the stacks of the raw it pairs with")
    frames = sorted(next(iter(kinds.values())))
    twice = [f"{a[1]} and {b[1]} (frame {a[0]})" for a, b in zip(frames, frames[1:]) if a[0] == b[0]]
    if twice:
        raise ValueError(f"two files are the same frame: {_some(twice)}")
    return frames


def _ifd(fh: BinaryIO, offset: int, order: str) -> tuple[dict[int, int | None], int] | None:
    """A classic TIFF's IFD at `offset`: each tag's value where it is one SHORT or LONG (held in the entry
    itself), else None; and the next IFD's offset. None when the file ends before the IFD does."""
    fh.seek(offset)
    head = fh.read(2)
    if len(head) != 2:
        return None
    n = struct.unpack(order + "H", head)[0]
    body = fh.read(12 * n + 4)
    if len(body) != 12 * n + 4:
        return None
    tags: dict[int, int | None] = {}
    for i in range(n):
        code, kind, count = struct.unpack_from(order + "HHI", body, 12 * i)
        value = None
        if count == 1 and kind in (3, 4):
            value = struct.unpack_from(order + ("H" if kind == 3 else "I"), body, 12 * i + 8)[0]
        tags.setdefault(code, value)
    return tags, struct.unpack_from(order + "I", body, 12 * n)[0]


def _strip(tags: dict[int, int | None], order: str) -> tuple[tuple[int, int], str, int] | None:
    """(yx, stored dtype, offset of the pixels) of an IFD whose image is one uncompressed strip of whole-byte,
    single-sample rows, else None."""
    nx, ny, bits, at, length = (tags.get(code) for code in (256, 257, 258, 273, 279))
    kind = SAMPLE_KINDS.get(tags.get(339, 1))
    plain = all(tags.get(code, 1) == 1 for code in (259, 266, 277, 317))    # compression, fill order, samples,
    if (not plain or 322 in tags or 324 in tags or kind is None            # predictor; no tiles
            or not nx or not ny or not at or bits not in (8, 16, 32, 64) or (kind == "f" and bits < 32)):
        return None
    dtype = np.dtype(f"{order}{kind}{bits // 8}")
    if length != ny * nx * dtype.itemsize:
        return None
    return (ny, nx), dtype.str, at


def _voxel(tif: tifffile.TiffFile, meta: dict) -> dict[str, float] | None:
    """What an ImageJ header says, as ImageJ reads it: X/YResolution are pixels per `unit`, `spacing` the z step
    in it. None when it names no unit of length (the tags then describe a print size, or nothing)."""
    unit = str(meta.get("unit", "")).strip().replace("\\u00B5", "µ").replace("\\u00b5", "µ")
    nm = UNIT_NM.get(unit) or UNIT_NM.get(unit.lower())
    if not nm:
        return None
    out: dict[str, float] = {}
    tags = tif.pages.first.tags
    for a, name in (("y", "YResolution"), ("x", "XResolution")):
        num, den = tags[name].value if name in tags else (0, 0)
        if num and den:
            out[a] = nm * den / num
    spacing = meta.get("spacing")
    if isinstance(spacing, (int, float)) and not isinstance(spacing, bool) and spacing > 0:
        out["z"] = nm * float(spacing)
    return out or None


def _parse(fh: BinaryIO, url: str, staged: bool) -> _Stack:
    """The header of one stack. ImageJ writes the planes of a stack one after another behind the first IFD and
    the IFDs of planes 1.. after the last plane; reading a file whose description states `images=`, it takes plane
    i at the first data offset + i * plane size. This asks for the same, and so reads no IFD but the first."""
    try:
        size = fh.seek(0, 2)
        fh.seek(0)
        head = fh.read(8)
        order = {b"II": "<", b"MM": ">"}.get(head[:2])
        if order is None or len(head) != 8 or head[:4] not in TIFF:
            raise ValueError(f"{url}: not a TIFF (it begins {head[:8]!r}); {READS}")
        fh.seek(0)                  # tifffile takes the handle's position as the file's start
        with tifffile.TiffFile(fh) as tif:
            meta = tif.imagej_metadata if tif.is_imagej else None
            if not meta or tif.is_bigtiff:
                page = tif.pages.first
                raise ValueError(f"{url}: not an ImageJ TIFF ({'BigTIFF, ' if tif.is_bigtiff else ''}first page "
                                 f"{page.dtype} {tuple(page.shape)}, no ImageJ description); {READS}")
            got = _ifd(fh, tif.pages.first.offset, order)
            first = _strip(got[0], order) if got is not None else None
            said = ", ".join(f"{k}={meta[k]}" for k in ("images", "channels", "slices", "frames") if k in meta)
            counts = [meta.get(key, 1) for key in ("slices", "frames", "channels")]
            if any(isinstance(v, bool) or not isinstance(v, int) or v < 1 for v in counts):
                raise ValueError(f"{url}: its ImageJ description states {said}, which are not counts")
            n, frames, channels = counts
            images = meta.get("images", n)
            if frames == 1 and channels == 1 and n == 1 and isinstance(images, int) and images > 1:
                n = images          # `images=` alone: ImageJ reads them as slices
            if frames != 1 or channels != 1:
                raise ValueError(f"{url}: an ImageJ hyperstack ({said}); a file of this array is the z-stack of "
                                 f"one channel at one time point (images = slices). {READS}")
            if images != n:
                raise ValueError(f"{url}: its ImageJ description states {said}, which do not agree")
            if got is None or first is None:
                page = tif.pages.first
                raise ValueError(f"{url}: its first page ({page.dtype} {tuple(page.shape)}, compression "
                                 f"{page.compression.name}) is not one uncompressed strip of whole rows of one "
                                 "sample; the planes of such a stack are not read by range")
            yx, stored, start = first
            end = start + n * yx[0] * yx[1] * np.dtype(stored).itemsize
            if end > size or (got[1] and got[1] < end):
                raise ValueError(f"{url}: {n} planes of {yx[0]}x{yx[1]} {np.dtype(stored).name} from byte {start} "
                                 f"end at byte {end}, and the file has {size} bytes with its second IFD at byte "
                                 f"{got[1]}: the planes are not one run behind the header (the file is cut short, "
                                 "or was not written by ImageJ)")
            return _Stack(url, n, yx, stored, start, _voxel(tif, meta), staged)
    finally:
        fh.close()


def _stack(io: IO, url: str) -> _Stack:
    """The header of the stack at `url`, by range; of the file staged whole where its server answers no range."""
    try:
        return _parse(io.open(url), url, False)
    except NeedsFetch:
        return _parse(open(io.fetch(url), "rb"), url, True)


def _same(file: _Stack, first: _Stack) -> None:
    """Raise unless `file` has the planes, the page size and the dtype of the array's first file."""
    kind = (file.n, file.yx, np.dtype(file.stored).newbyteorder("="))
    if kind != (first.n, first.yx, np.dtype(first.stored).newbyteorder("=")):
        raise ValueError(f"{file.url}: {file.n} planes of {file.yx[0]}x{file.yx[1]} {np.dtype(file.stored).name}, "
                         f"and the first frame ({first.url}) has {first.n} planes of {first.yx[0]}x{first.yx[1]} "
                         f"{np.dtype(first.stored).name}. The frames of one array have one shape and dtype: bind "
                         "the frames of another shape as their own array")


def _picks(axes: str, shape: tuple[int, ...], region: dict[str, Index]) -> tuple[tuple[int, ...], list[range]]:
    """A region as (the shape numpy gives it, the indices it takes along each axis). An index out of range raises
    IndexError, as numpy does."""
    picks = [range(n)[region.get(a, slice(None))] for a, n in zip(axes, shape)]
    return (tuple(len(p) for p in picks if isinstance(p, range)),
            [p if isinstance(p, range) else range(p, p + 1) for p in picks])


class _Series:
    """The stacks as tzyx: frame i is the i-th file in frame order."""

    axes = "tzyx"

    def __init__(self, io: IO, urls: list[str], first: _Stack):
        self._io, self._urls = io, urls
        self._files: list[_Stack | None] = [first] + [None] * (len(urls) - 1)
        self.shape: tuple[int, ...] = (len(urls), first.n, *first.yx)
        self.dtype = np.dtype(first.stored).newbyteorder("=")
        self.voxel_size_nm = first.voxel
        # rows are read by range: a read costs what its box touches. A server without ranges: the frame's file
        self.access = "frame" if first.staged else "chunk"

    def _file(self, f: int) -> _Stack:
        """Frame f's header, read on its first use and compared with the first frame's."""
        if self._files[f] is None:
            file = _stack(self._io, self._urls[f])
            _same(file, self._files[0])
            self._files[f] = file
        return self._files[f]

    def _get(self, file: _Stack, spans: list[tuple[int, int]]) -> list[bytes | None]:
        """The bytes [a, b) of each span of one file: in one call where io reads several at once."""
        many = getattr(self._io, "read_many", None)
        if many is not None and not file.staged:
            return many([(file.url, a, b) for a, b in spans])
        out: list[bytes | None] = []
        with (open(self._io.fetch(file.url), "rb") if file.staged else self._io.open(file.url)) as fh:
            for a, b in spans:
                fh.seek(a)
                out.append(fh.read(b - a))
        return out

    def read(self, region: dict[str, Index]) -> np.ndarray:
        shape, (frames, planes, rows, cols) = _picks(self.axes, self.shape, region)
        out = np.empty((len(frames), len(planes), len(rows), len(cols)), self.dtype)
        if not out.size:
            return out.reshape(shape)
        ny, nx = self.shape[2:]
        y0, y1 = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1     # the rows fetched, at full width
        take = np.ix_(np.asarray(rows) - y0, np.asarray(cols))
        for i, f in enumerate(frames):
            file = self._file(f)
            stored = np.dtype(file.stored)
            row = nx * stored.itemsize
            band = (y1 - y0) * row
            step = max(1, BATCH // band)
            for j in range(0, len(planes), step):
                some = planes[j:j + step]
                spans = [(file.start + k * ny * row + y0 * row, file.start + k * ny * row + y1 * row) for k in some]
                for m, (k, data) in enumerate(zip(some, self._get(file, spans))):
                    if data is None or len(data) != band:
                        raise ValueError(f"{file.url}: plane {k} rows {y0}..{y1 - 1} came back as "
                                         f"{'no file' if data is None else f'{len(data)} bytes'}, not {band} bytes")
                    out[i, j + m] = np.frombuffer(data, stored).reshape(y1 - y0, nx)[take]
        return out.reshape(shape)


def _whole(text: str) -> int | None:
    """A whole number written as an integer or as a decimal without a fraction ('12', '12.0'); else None."""
    try:
        value = float(text)
    except ValueError:
        return None
    return int(value) if math.isfinite(value) and value == math.floor(value) else None


def _finite(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


class _Table:
    """Every row of one table of points: its frame, its z y x, its track_id where the table has that column, and
    its line."""

    def __init__(self, io: IO, url: str, named: list[str] | None) -> None:
        try:
            with io.open(url) as fh:
                data = fh.read(TABLE_MAX + 1)
        except NeedsFetch:
            with open(io.fetch(url), "rb") as fh:
                data = fh.read(TABLE_MAX + 1)
        if len(data) > TABLE_MAX:
            raise ValueError(f"{url}: more than {TABLE_MAX} bytes, not a table of one recording's points; {READS}")
        try:
            if data[:4] in TIFF or b"\x00" in data[:4096]:
                raise UnicodeDecodeError("utf-8", data[:16], 0, 1, "binary")
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ValueError(f"{url}: not text (it begins {data[:16]!r}). A url whose name does not end in .tif or "
                             f".tiff is taken as the table; {READS}") from None
        lines = text.split("\n")
        first = next((n for n, line in enumerate(lines) if line.strip()), None)
        if first is None:
            raise ValueError(f"{url}: the file is empty; {READS}")
        self.url = url
        head = [c.strip().strip('"') for c in lines[first].rstrip("\r").split(",")]
        shown = repr(lines[first].strip()[:160])
        if "," not in lines[first]:
            raise ValueError(f"{url}: line {first + 1} is {shown}, which has no comma: not a comma-separated table "
                             "(a tab-separated track table with a header line is read by "
                             f"track-tsv-points-tiff-stack-i831); {READS}")
        self.header = not all(_finite(c) is not None for c in head)
        if self.header and named is not None:
            raise ValueError(f"{url}: params.columns is set ({', '.join(named)}), and the table names its columns "
                             f"itself in line {first + 1}: {shown}. Leave columns out: it is for a table whose "
                             "first line is numbers")
        if not self.header and named is None:
            raise ValueError(f"{url}: line {first + 1} is {shown}: {len(head)} numbers and no column names, so the "
                             f"table does not say which column is what. Set params.columns to the {len(head)} "
                             "names in the file's order, as the deposit's documents give them, among them t, z, y "
                             "and x once each and track_id where a column is the row's track (e.g. [track_id, t, "
                             "z, y, x]); a column of any other name is not read")
        self.columns: list[str] = head if self.header else named
        what = f"line {first + 1} ({shown})" if self.header else f"params.columns ({', '.join(named)})"
        absent = [c for c in NEEDED if self.columns.count(c) != 1] + ([TRACK] if self.columns.count(TRACK) > 1 else [])
        if absent:
            raise ValueError(f"{url}: {what} does not name {', '.join(absent)} exactly once; it names "
                             f"{_some([repr(c[:40]) for c in self.columns])}. A row is a point at t, z, y, x, and "
                             f"track_id where it has one; {READS}")
        if not self.header and len(named) != len(head):
            raise ValueError(f"{url}: params.columns names {len(named)} columns ({', '.join(named)}) and line "
                             f"{first + 1} has {len(head)} fields: {shown}; name every column of the file, in order")
        at = [self.columns.index(c) for c in NEEDED]
        track_at = self.columns.index(TRACK) if TRACK in self.columns else None
        width = len(self.columns)
        times: list[int] = []
        coords: list[tuple[float, float, float]] = []
        tracks: list[int] = []
        numbers: list[int] = []
        for number, line in enumerate(lines[first + self.header:], first + self.header + 1):
            fields = line.rstrip("\r").split(",")
            if fields == [""] or not line.strip():
                continue
            if len(fields) != width:
                found = f"it has {len(fields)} comma-separated fields and the table {width} columns"
            else:
                time = _whole(fields[at[0]])
                z, y, x = (_finite(fields[k]) for k in at[1:])
                track = _whole(fields[track_at]) if track_at is not None else 0
                if time is None or time < 0:
                    found = f"its t {fields[at[0]]!r} is not a whole number from 0"
                elif z is None or y is None or x is None:
                    found = f"its z y x {[fields[k] for k in at[1:]]} are not three finite numbers"
                elif track is None or not 0 <= track <= ID_MAX:
                    found = f"its track_id {fields[track_at]!r} is not a whole number from 0 to {ID_MAX}"
                else:
                    times.append(time)
                    coords.append((z, y, x))
                    tracks.append(track)
                    numbers.append(number)
                    continue
            raise ValueError(f"{url} line {number}: {line.strip()[:160]!r}: {found} (columns: "
                             f"{', '.join(self.columns)}); {READS}")
        if not times:
            raise ValueError(f"{url}: no rows (columns: {', '.join(self.columns)}); {READS}")
        self.times = np.array(times, np.int64)
        self.coords = np.array(coords, np.float64).reshape(-1, 3)
        self.tracks = np.array(tracks, np.int64) if track_at is not None else None
        self.lines = np.array(numbers, np.int64)


class _Points:
    """tzyx ids: each point's value at its voxel of its frame, every other voxel 0."""

    axes = "tzyx"
    access = "plane"            # a read costs no bytes (the table is read at open): the harness may search a plane

    def __init__(self, shape: tuple[int, ...], voxel: dict[str, float] | None, dtype: np.dtype, frame: np.ndarray,
                 at: np.ndarray, values: np.ndarray) -> None:
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm = voxel
        self.dtype = dtype
        order = np.argsort(frame, kind="stable")
        self._at, self._values = at[order], values[order]
        self._first = np.searchsorted(frame[order], np.arange(shape[0] + 1))    # frame f: rows first[f]..first[f + 1]

    def read(self, region: dict[str, Index]) -> np.ndarray:
        shape, (frames, *box) = _picks(self.axes, self.shape, region)
        out = np.zeros((len(frames), *(len(r) for r in box)), self.dtype)
        if not out.size:
            return out.reshape(shape)
        for i, f in enumerate(frames):
            at = self._at[self._first[f]:self._first[f + 1]]
            keep = np.ones(len(at), bool)
            index = []
            for k, r in enumerate(box):         # where each point lies along the axis, in steps of the region
                steps, off = np.divmod(at[:, k] - r.start, r.step)
                keep &= (off == 0) & (steps >= 0) & (steps < len(r))
                index.append(steps)
            out[(i, *(steps[keep] for steps in index))] = self._values[self._first[f]:self._first[f + 1]][keep]
        return out.reshape(shape)


def _label(table: _Table, numbers: list[int], grid: _Stack, stacks: str) -> _Points:
    """The table's points on the frames `numbers` (the stacks' frame numbers, sorted) of `grid`'s shape."""
    shape = (grid.n, *grid.yx)
    at_frames = sorted(set(table.times.tolist()))
    covered = (f"{table.url} has {len(table.times)} rows at t {_runs(at_frames)}; the stacks are the frames "
               f"{_runs(numbers)} ({stacks})")
    frame = np.searchsorted(numbers, table.times)
    stray = np.flatnonzero(np.asarray(numbers)[np.minimum(frame, len(numbers) - 1)] != table.times)
    if stray.size:
        raise ValueError(f"{stray.size} rows of the table are at a t that is no stack's frame number, the first "
                         f"line {int(table.lines[stray[0]])} (t {int(table.times[stray[0]])}). {covered}. A row's t "
                         "is the number at the end of a stack's file name: give the label every stack of its raw, "
                         "and a table of other frames is not this series'")

    def row(i: int) -> str:
        z, y, x = table.coords[i].tolist()
        track = f"track_id {int(table.tracks[i])}, " if table.tracks is not None else ""
        return f"line {int(table.lines[i])} ({track}t {int(table.times[i])}, z {z:g}, y {y:g}, x {x:g})"

    at = np.floor(table.coords + 0.5)           # a voxel's centre is at its index: the nearest, a tie going up
    outside = np.flatnonzero(np.any((at < 0) | (at >= np.array(shape)), axis=1))
    if outside.size:
        found = ", ".join(f"{a} {table.coords[:, k].min():g} to {table.coords[:, k].max():g}"
                          for k, a in enumerate("zyx"))
        raise ValueError(f"{outside.size} of the {len(at)} rows of {table.url} lie outside the stacks' {shape[0]} "
                         f"planes of {shape[1]} rows and {shape[2]} columns ({stacks}), the first "
                         f"{row(int(outside[0]))}. z is a plane from 0 to {shape[0] - 1}, y a row from 0 to "
                         f"{shape[1] - 1} and x a column from 0 to {shape[2] - 1}, each rounded to the nearest; the "
                         f"table's run {found}. A point outside the stack is refused, not dropped: the table is "
                         "not of these stacks, or its columns are not voxel indices in this order")
    at = at.astype(np.int64)

    def twice(keys: np.ndarray) -> tuple[int, int] | None:
        order = np.argsort(keys, kind="stable")
        same = np.flatnonzero(keys[order][1:] == keys[order][:-1])
        return (int(order[same[0]]), int(order[same[0] + 1])) if same.size else None

    if table.tracks is not None:
        values = table.tracks + 1               # a track_id of 0 is a track, and 0 the label's background
        pair = twice(table.tracks * len(numbers) + frame)
        if pair:
            raise ValueError(f"{table.url}: a track_id is on two rows of one frame: {row(pair[0])} and "
                             f"{row(pair[1])}; a track is at one place at a time")
    else:
        values = np.arange(1, len(at) + 1, dtype=np.int64)      # the row's number among the table's rows, from 1
    pair = twice(((frame * shape[0] + at[:, 0]) * shape[1] + at[:, 1]) * shape[2] + at[:, 2])
    if pair:
        raise ValueError(f"{table.url}: two rows of one frame fall in one voxel, zyx {at[pair[0]].tolist()}: "
                         f"{row(pair[0])} and {row(pair[1])}; a voxel holds one id, so one of them would be lost")
    dtype = np.dtype("uint16" if int(values.max()) <= 65535 else "uint32")
    return _Points((len(numbers), *shape), grid.voxel, dtype, frame, at, values)


def open_array(src: Source, io: IO) -> Array:
    named = src.params.get("columns")
    if named is not None and (not isinstance(named, list) or not named
                              or not all(isinstance(c, str) and c.strip() for c in named)):
        raise ValueError(f"params.columns must be the list of the table's column names in the file's order, e.g. "
                         f"[track_id, t, z, y, x], got {named!r}")
    named = [c.strip() for c in named] if named is not None else None
    if not src.urls:
        raise ValueError(f"{NAME} needs urls; {READS}")
    urls = [u for url in src.urls for u in io.expand(url)]
    members = [u for u in urls if _split(u)[1] is not None]
    if members:
        raise ValueError(f"{NAME} reads files at plain urls, not members of an archive: {_some(members)}")
    stacks = [u for u in urls if STACK.search(_name(u))]
    tables = [u for u in urls if not STACK.search(_name(u))]
    if not stacks or len(tables) > 1:
        raise ValueError(f"the urls name {len(stacks)} stacks (names ending in .tif or .tiff) and {len(tables)} "
                         f"other files ({_some(tables)}). The raw is the stacks alone; a label is one table and "
                         f"the stacks of the raw it pairs with, so that it has the raw's frames and grid. {READS}")
    frames = _frames(stacks)
    first = _stack(io, frames[0][1])
    if not tables:
        if named is not None:
            raise ValueError("params.columns is set and the urls name no table: it names the columns of a "
                             "label's table, and a raw has none")
        return _Series(io, [url for _, url in frames], first)
    table = _Table(io, tables[0], named)
    span = f"{len(frames)} files, {_name(frames[0][1])}" + (f" to {_name(frames[-1][1])}" if len(frames) > 1 else "")
    return _label(table, [number for number, _ in frames], first, span)
