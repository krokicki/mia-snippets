"""A time series whose frames are JPEG members of a zip, as one array with a t axis, or the cell centres that CSV
tables give for some of its frames, painted on the same t grid.

`urls` are plain zip urls. `params.glob` picks the frames among their members, one JPEG per time point
(`exp0001.jpg` ... `exp0540.jpg`). The frames are ordered by the number in their names, never by the names as
text: the last run of digits of the file name is the frame's number, the names must be the same apart from it,
and the numbers must run without a gap. Frame t is the t-th number.

Without `params.tables` the array is the frames: `tyx` uint8 for grey JPEGs, `tcyx` for colour ones.

With `params.tables`, a pattern for the CSV members that hold the points (`cells0001.csv`, in the same zip or in
another one of the urls), the array is the label on the same frames, `tyx` uint16. A table is comma-separated
with the header `,frame,x,y`:

    ,frame,x,y
    0,100.0,331.0175336996967,47.8747751299934

The unnamed first column is the point's 0-based index, `frame` the number of the frame as its image's name has it
(100.0 is `exp0100.jpg`), `x` and `y` the point in pixels, x across and y down. A row marks the pixel nearest to
(y, x), or a disc of `params.radius` pixels around it, on its frame with its index + 1. A frame no table has a
row for is 0 throughout.

`open_array` reads the zips' directories, the first frame's file (for its frame header; nothing is decoded) and,
for a label, the tables. `read` reads and decodes the one frame it is asked for, or paints it.
"""
from __future__ import annotations

import csv
import math
import re
from fnmatch import fnmatchcase
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

COLUMNS = ("", "frame", "x", "y")       # the unnamed first column is the point's index
MAX_RADIUS = 255                        # keeps a squared distance inside uint16
MAX_ID = 65535                          # the label is uint16
SHOWN = 8                               # names, numbers or lines an error lists at most
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
NUMBER = re.compile(r"\d+(?=\D*$)")     # the last run of digits

Point = tuple[int, int, int]            # id, row, column


class _Zip:
    """One zip of the urls, read by range: its member names, and a member's bytes as zipfile inflates them and
    checks them against their CRC. The ranges come in the blocks `io` keeps (1 MiB), so members that lie side by
    side in the zip share a request, about 30 of the tested frames to a block: a host that limits requests, as
    Zenodo does, is asked 17 times for the whole tested series and not once per frame. A zip whose server gives
    no ranges is staged whole and read in place."""

    def __init__(self, io: IO, url: str):
        self.url = url
        try:
            self._zip = ZipFile(io.open(url))
        except NeedsFetch:
            self._zip = ZipFile(io.fetch(url))
        self.names = [n for n in self._zip.namelist() if not n.endswith("/")]

    def read(self, name: str) -> bytes:
        return self._zip.read(name)


Member = tuple[_Zip, str]               # a zip and the name of one of its members


def _where(member: Member) -> str:
    return f"{member[0].url}::{member[1]}"


def _numbered(name: str) -> tuple[str, int] | None:
    """(the name with the last run of digits of its file name as '#', that number), or None when the file name
    has no digit. Folders and the extension are not searched: 'run2/exp0001.jpg' is ('run2/exp#.jpg', 1)."""
    folder, _, base = name.rpartition("/")
    stem, dot, ext = base.rpartition(".")
    if not dot:
        stem, ext = base, ""
    found = NUMBER.search(stem)
    if not found:
        return None
    return (folder + "/" if folder else "") + stem[:found.start()] + "#" + stem[found.end():] + dot + ext, int(found[0])


def _runs(numbers: list[int]) -> str:
    """Whole numbers as runs, '1..540' or '1..99, 101..540', at most SHOWN of them."""
    runs: list[list[int]] = []
    for v in sorted(set(numbers)):
        if runs and v == runs[-1][1] + 1:
            runs[-1][1] = v
        else:
            runs.append([v, v])
    text = [str(a) if a == b else f"{a}..{b}" for a, b in runs[:SHOWN]]
    return ", ".join(text) + (f", ... ({len(runs) - SHOWN} more runs)" if len(runs) > SHOWN else "")


def _offers(zips: list[_Zip]) -> str:
    """What the zips hold, for an error: per zip, the numbered names as patterns with their numbers, and the
    other names."""
    out = []
    for z in zips:
        series: dict[str, list[int]] = {}
        plain: list[str] = []
        for name in z.names:
            numbered = _numbered(name)
            if numbered:
                series.setdefault(numbered[0], []).append(numbered[1])
            else:
                plain.append(name)
        items = [f"{pattern!r} x{len(numbers)} (# = {_runs(numbers)})" for pattern, numbers in sorted(series.items())]
        items += [repr(name) for name in sorted(plain)]
        more = f", ... ({len(items) - 2 * SHOWN} more)" if len(items) > 2 * SHOWN else ""
        out.append(f"{z.url} holds {', '.join(items[:2 * SHOWN]) or 'no file'}{more}")
    return "; ".join(out)


def _pattern(params: dict, key: str, example: str, zips: list[_Zip]) -> str:
    value = params.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"params.{key} must be a pattern over the zips' member names (fnmatch, `*` also crosses "
                         f"`/`) such as {example!r}, got {value!r}. {_offers(zips)}")
    return value


def _matches(zips: list[_Zip], pattern: str, key: str) -> list[Member]:
    found = [(z, name) for z in zips for name in sorted(z.names) if fnmatchcase(name, pattern)]
    if not found:
        raise ValueError(f"params.{key} {pattern!r} matches no member of the zips. {_offers(zips)}")
    return found


def _frames(zips: list[_Zip], glob: str) -> tuple[list[Member], dict[int, int]]:
    """The frames in the order they were taken, and {the number in a frame's name: its index t}. The order is
    the number, so the names must differ in nothing else and the numbers must leave no gap."""
    found = _matches(zips, glob, "glob")
    patterns: dict[str, list[tuple[int, Member]]] = {}
    for member in found:
        numbered = _numbered(member[1])
        if numbered is None:
            raise ValueError(f"{_where(member)}, which params.glob {glob!r} matches, has no number in its file "
                             "name: the order of the frames is the number in their names, and nothing else in "
                             f"the files says it. {_offers(zips)}")
        patterns.setdefault(numbered[0], []).append((numbered[1], member))
    if len(patterns) > 1:
        seen = ", ".join(f"{p!r} x{len(v)}" for p, v in sorted(patterns.items())[:SHOWN])
        raise ValueError(f"params.glob {glob!r} matches names that differ in more than their number ({seen}): the "
                         "frames of one series are named alike apart from the frame's number. Narrow the glob to "
                         "one of them")
    ordered = sorted(next(iter(patterns.values())), key=lambda pair: pair[0])
    numbers = [number for number, _ in ordered]
    twice = sorted({a for a, b in zip(numbers, numbers[1:]) if a == b})
    if twice:
        names = [_where(m) for n, m in ordered if n == twice[0]]
        raise ValueError(f"params.glob {glob!r} matches several files with one frame number ({twice[:SHOWN]}), "
                         f"e.g. {names[:SHOWN]}: which of them is the frame is not said")
    if numbers[-1] - numbers[0] + 1 != len(numbers):
        missing = sorted(set(range(numbers[0], numbers[-1] + 1)) - set(numbers))
        raise ValueError(f"params.glob {glob!r} matches {len(numbers)} frames numbered {_runs(numbers)}: the "
                         f"numbers {_runs(missing)} have no file, so the matches are not every frame of one "
                         "series and frame t would not be time point t")
    return [member for _, member in ordered], {number: t for t, number in enumerate(numbers)}


def _jpeg_header(data: bytes, name: str) -> tuple[int, int, int]:
    """(Y, X, samples) from the start-of-frame segment; nothing is decoded."""
    if data[:2] != b"\xff\xd8":
        raise ValueError(f"{name} is not a JPEG (starts {data[:4]!r})")
    pos = 2
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xFF:                              # a fill byte before the marker
            pos += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:    # markers without a length
            pos += 2
            continue
        if marker in SOF and pos + 10 <= len(data):
            bits, ny, nx, ns = (data[pos + 4], int.from_bytes(data[pos + 5:pos + 7], "big"),
                                int.from_bytes(data[pos + 7:pos + 9], "big"), data[pos + 9])
            if bits != 8 or ns not in (1, 3) or ny == 0 or nx == 0:
                raise ValueError(f"{name}: a {bits}-bit JPEG of {ny}x{nx} with {ns} samples; this snippet reads "
                                 "8-bit grey and three-sample JPEGs only")
            return ny, nx, ns
        if marker in SOF or marker == 0xDA:             # a cut frame header, or a scan before any frame header
            break
        pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    raise ValueError(f"{name}: no JPEG start-of-frame segment found")


class _Series:
    """One plane per frame, axes t[c]yx. Subclasses give `_frame(t)`: frame t as (Y, X) or (C, Y, X)."""

    def __init__(self, frames: int, ny: int, nx: int, nc: int, dtype: type):
        self.axes = "t" + ("c" if nc > 1 else "") + "yx"
        self.shape = (frames,) + ((nc,) if nc > 1 else ()) + (ny, nx)
        self.dtype = np.dtype(dtype)
        self.voxel_size_nm = None       # a JPEG's JFIF density is a print size, not a pixel size
        self.access = "plane"           # a file per frame: any box costs that frame's whole image
        self._last: tuple[int, np.ndarray] | None = None    # the last frame made: its boxes are read in turn

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region {sorted(region)} names axes the array ({self.axes}) does not have")
        frames = self.shape[0]
        t = region.get("t", 0 if frames == 1 else None)
        if isinstance(t, bool) or not isinstance(t, (int, np.integer)):
            raise ValueError(f"a read is of one frame: region['t'] must be an index 0..{frames - 1}, got {t!r}")
        t = range(frames)[int(t)]                       # IndexError when out of range, as numpy
        if self._last is None or self._last[0] != t:
            self._last = (t, self._frame(t))
        return np.array(self._last[1][tuple(region.get(a, slice(None)) for a in self.axes[1:])])

    def _frame(self, t: int) -> np.ndarray:
        raise NotImplementedError


class _Images(_Series):
    def __init__(self, files: list[Member], ny: int, nx: int, ns: int):
        super().__init__(len(files), ny, nx, ns, np.uint8)
        self._files = files
        self._file_shape = (ny, nx) if ns == 1 else (ny, nx, ns)

    def _frame(self, t: int) -> np.ndarray:
        """The decoded image of frame t, checked against the first frame's header."""
        z, name = self._files[t]
        data = z.read(name)
        if data[:2] != b"\xff\xd8":
            raise ValueError(f"{_where(self._files[t])} is not a JPEG (starts {data[:4]!r})")
        a = np.asarray(imagecodecs.jpeg_decode(data))
        if a.shape != self._file_shape or a.dtype != self.dtype:
            raise ValueError(f"{_where(self._files[t])}: decoded as {a.dtype} {a.shape}, not the uint8 "
                             f"{self._file_shape} of the first frame's header; the frames of one series agree")
        return np.moveaxis(a, 2, 0) if a.ndim == 3 else a


class _Points(_Series):
    def __init__(self, frames: int, ny: int, nx: int, points: dict[int, list[Point]], radius: int):
        super().__init__(frames, ny, nx, 1, np.uint16)
        self._points = points           # frame index -> its points, in table order
        d = np.arange(-radius, radius + 1, dtype=np.int32) ** 2
        self._radius, self._d2 = radius, (d[:, None] + d[None, :]).astype(np.uint16)

    def _frame(self, t: int) -> np.ndarray:
        """Frame t with every point's disc (squared distance <= radius**2) filled with the point's id. A pixel
        inside several discs takes the nearest point's id; the earlier row wins a tie. 0 is background."""
        ny, nx = self.shape[-2:]
        r = self._radius
        out = np.zeros((ny, nx), np.uint16)
        points = self._points.get(t)
        if not points:
            return out
        best = np.full((ny, nx), r * r + 1, np.uint16)      # squared distance to the nearest point so far
        for value, y, x in points:
            y0, y1, x0, x1 = max(y - r, 0), min(y + r + 1, ny), max(x - r, 0), min(x + r + 1, nx)
            d2 = self._d2[y0 - y + r:y1 - y + r, x0 - x + r:x1 - x + r]
            near = d2 < best[y0:y1, x0:x1]
            out[y0:y1, x0:x1][near] = value
            best[y0:y1, x0:x1][near] = d2[near]
        return out


def _number(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _rows(data: bytes, name: str) -> list[tuple[int, int, int, float, float]]:
    """(line, index, frame, x, y) per data row of one table, in file order."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{name} is not UTF-8 text ({e}); a table is comma-separated text with the header "
                         "',frame,x,y'") from None
    reader = csv.reader(text.splitlines())
    at: list[int] | None = None
    width = 0
    out = []
    for cells in reader:
        cells = [c.strip() for c in cells]
        if not any(cells):
            continue                                    # a blank line
        if at is None:
            if any(cells.count(c) != 1 for c in COLUMNS):
                raise ValueError(f"{name}: the first line names the columns {[c[:40] for c in cells[:40]]}; a "
                                 "table has an unnamed column (the point's index) and the columns frame, x and "
                                 "y, each once, separated by commas: ',frame,x,y'")
            at, width = [cells.index(c) for c in COLUMNS], len(cells)
            continue
        if len(cells) != width:
            raise ValueError(f"{name} line {reader.line_num}: {len(cells)} fields, the header has {width}")
        index, frame, x, y = (_number(cells[i]) for i in at)
        if index is None or not index.is_integer() or index < 0:
            raise ValueError(f"{name} line {reader.line_num}: the unnamed first column is the point's index, a "
                             f"whole number from 0, got {cells[at[0]][:40]!r}")
        if frame is None or not frame.is_integer():
            raise ValueError(f"{name} line {reader.line_num}: frame is the whole number in the name of the "
                             f"frame's image, got {cells[at[1]][:40]!r}")
        if x is None or y is None:
            raise ValueError(f"{name} line {reader.line_num}: x and y are finite numbers of pixels, got "
                             f"{[cells[i][:40] for i in at[2:]]}")
        out.append((reader.line_num, int(index), int(frame), x, y))
    if at is None:
        raise ValueError(f"{name} is empty; a table is comma-separated text with the header ',frame,x,y'")
    return out


def _points(tables: list[Member], number_to_t: dict[int, int], ny: int, nx: int) -> dict[int, list[Point]]:
    """The points of every table by frame index, in table order: (index + 1, row, column), the pixel whose
    centre is nearest to (y, x)."""
    out: dict[int, list[Point]] = {}
    ids: set[tuple[int, int]] = set()
    low, high = min(number_to_t), max(number_to_t)
    for table in tables:
        name = _where(table)
        for line, index, frame, x, y in _rows(table[0].read(table[1]), name):
            if frame not in number_to_t:
                raise ValueError(f"{name} line {line}: frame {frame} is not the number of a frame; the frames "
                                 f"params.glob matches are numbered {low}..{high} in their names")
            col, row = math.floor(x + 0.5), math.floor(y + 0.5)
            if not (0 <= col < nx and 0 <= row < ny):
                raise ValueError(f"{name} line {line}: the point x={x:.6g} y={y:.6g} is outside the frame, {nx} "
                                 f"columns by {ny} rows (x across, y down, in pixels). Points are not shifted or "
                                 "clipped: the table is in another unit or of another series")
            if index + 1 > MAX_ID:
                raise ValueError(f"{name} line {line}: index {index} gives an id above {MAX_ID}, the label's "
                                 "uint16")
            if (frame, index) in ids:
                raise ValueError(f"{name} line {line}: index {index} is on frame {frame} twice (in one table or "
                                 "in two); a point's id is its index + 1, once on a frame")
            ids.add((frame, index))
            out.setdefault(number_to_t[frame], []).append((index + 1, row, col))
    return out


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    if not src.urls or len(set(src.urls)) != len(src.urls) or any("::" in url for url in src.urls):
        raise ValueError(f"the urls must name at least one zip, each once, as plain urls (params.glob picks the "
                         f"frames among their members, params.tables the tables), got {list(src.urls)}")
    zips = [_Zip(io, url) for url in src.urls]
    glob = _pattern(p, "glob", "exp[0-9][0-9][0-9][0-9].jpg", zips)
    labelled = p.get("tables") is not None
    radius = p.get("radius")
    if not labelled and radius is not None:
        raise ValueError("params.radius applies to the points only: set params.tables, or drop it to read the "
                         f"frames. {_offers(zips)}")
    if labelled:
        tables = _matches(zips, _pattern(p, "tables", "cells[0-9][0-9][0-9][0-9].csv", zips), "tables")
        radius = 0 if radius is None else radius
        if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= MAX_RADIUS:
            raise ValueError(f"params.radius must be a whole number of pixels from 0 to {MAX_RADIUS} (0, the "
                             f"default, marks the one pixel), got {radius!r}")
    files, number_to_t = _frames(zips, glob)
    if labelled:
        both = sorted({_where(m) for m in files} & {_where(m) for m in tables})
        if both:
            raise ValueError(f"params.glob and params.tables both match {both[:SHOWN]}: a member is a frame or "
                             "a table")
    ny, nx, ns = _jpeg_header(files[0][0].read(files[0][1]), _where(files[0]))
    if not labelled:
        return _Images(files, ny, nx, ns)
    return _Points(len(files), ny, nx, _points(tables, number_to_t, ny, nx), radius)
