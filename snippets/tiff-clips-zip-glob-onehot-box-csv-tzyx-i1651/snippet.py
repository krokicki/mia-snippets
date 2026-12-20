"""A set of short movie clips, each a multi-page grey TIFF whose pages are its frames, as ONE array `tzyx`:
t is the frame within a clip, z is the clip. Or, as its label form, the one-row tables that go with the clips.

The clips are separate movies cut around separate events (the training patches of an action-classification
network: Oneat's MovieCreator writes `<name>.tif`, frames t-size_tminus .. t+size_tplus around an event, and
`<name>.csv`, its label row). They are never run together as one series: frame i of the array is page i of
every clip, the order the pages have in the file, and clip k is plane k along z, so a region (one t, one z) is
one frame of one clip and the frames of a clip are the t of one z.

urls: `<zip url>::<member name or fnmatch glob>` (or plain URLs, or `<dir>/::<glob>`), as many as wanted. The
files are told apart by the end of their names:

- `.tif` / `.tiff` only: the raw. (T, N, Y, X) in the files' dtype.
- `.tif` / `.tiff` and `.csv`: the label, uint8 on the same grid. Every clip has the table of the same name
  with `.csv` for the extension: one headerless comma-separated row
  `<one-hot of K classes>, x, y, t, height, width, confidence` (K = fields - 6). The row's box (centre x, y and
  size width, height as fractions of the patch) is filled on the event frame t * (T - 1) with the 1-based
  position of the one-hot's 1; everything else is 0.

The clips are sorted by url, for the raw and for the label alike, so plane k of a label is the row of the clip
at plane k of a raw that names the same TIFFs.

A member name is taken verbatim when the zip has a member of exactly that name, whatever characters it holds
('...shift[0, 0].tif'); only a name the zip does not have is a glob.

Opening reads the zip's directory and the first clip (and the first table of a label). Every other clip is
taken to have the first one's frames, page size and dtype, and is checked against them when a plane of it is
read; a table is read when a plane of its clip is read. A deflated member is fetched whole (`access` plane: a
read costs the file of its clip), a stored member or plain file is read by range, the rows asked for (`chunk`).
"""
from __future__ import annotations

import fnmatch
import operator
import re
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

CLIP_ENDS = (".tif", ".tiff")
TABLE_ENDS = (".csv",)
FRAME_AXES = ("Q", "I", "T")   # what tifffile calls the pages of a file that names no axis, and a named time axis
TAIL = ("x", "y", "t", "height", "width", "confidence")   # the fields behind the one-hot
WHOLE = 1e-6                   # how near a whole number the event frame has to be


def _split(url: str) -> tuple[str, str | None]:
    """(container url, member or glob) of `<container>::<member>`; (url, None) for a plain url."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _stem(url: str) -> str:
    """The url without its extension: what a clip and its table share."""
    return url[:url.rindex(".")]


def _offers(names: list[str]) -> str:
    """What a container holds, for an error: its file names with every number as #, each with its count and an
    example."""
    kinds: dict[str, list[str]] = {}
    for name in names:
        kinds.setdefault(re.sub(r"\d+", "#", name), []).append(name)
    lines = [f"{kind!r} x {len(of)} (e.g. {of[0]!r})" for kind, of in sorted(kinds.items())]
    more = f"; and {len(lines) - 20} more name patterns" if len(lines) > 20 else ""
    return "; ".join(lines[:20]) + more if lines else "no files"


def _files(urls: tuple[str, ...], io: IO) -> list[str]:
    """Every file the urls stand for, each once, sorted. A member the zip holds under exactly that name is taken
    verbatim, whatever characters it has; any other name is a glob over the container's names, as `io.expand`
    reads one (fnmatch, case-sensitive, `*` crossing `/`)."""
    listed: dict[str, list[str]] = {}
    files: list[str] = []
    for url in urls:
        container, member = _split(url)
        if member is None:
            files.append(url)
            continue
        if container not in listed:
            listed[container] = [n for n in io.list(container) if not n.endswith("/")]
        names = listed[container]
        matched = [member] if member in names else sorted(n for n in names if fnmatch.fnmatchcase(n, member))
        if not matched:
            raise ValueError(f"nothing in {container} is named or matches {member!r}. It holds: {_offers(names)}")
        files += [container + n if container.endswith("/") else f"{container}::{n}" for n in matched]
    return sorted(dict.fromkeys(files))


def _row(text: str, where: str) -> tuple[int, int, list[float]]:
    """(1-based class, number of classes, [x, y, t, height, width, confidence]) of a table's one row."""
    lines = [line for line in text.replace("\ufeff", "").splitlines() if line.strip()]
    layout = f"one headerless row '<one-hot of K classes>,{','.join(TAIL)}'"
    if len(lines) != 1:
        raise ValueError(f"{where}: {len(lines)} rows, not {layout}; it starts {text[:120]!r}")
    try:
        fields = [float(cell) for cell in lines[0].split(",")]
    except ValueError:
        raise ValueError(f"{where}: {lines[0][:120]!r} is not {layout} of numbers") from None
    count = len(fields) - len(TAIL)
    if count < 1 or count > 254:
        raise ValueError(f"{where}: {len(fields)} fields {fields[:16]} leave {count} for the one-hot of {layout}")
    hot, tail = fields[:count], fields[count:]
    if sorted(hot) != [0.0] * (count - 1) + [1.0]:
        raise ValueError(f"{where}: the first {count} fields {hot} are not a one-hot (a single 1 among 0s) of "
                         f"{layout}; the row is {fields}")
    if not all(np.isfinite(tail)):
        raise ValueError(f"{where}: {dict(zip(TAIL, tail))} are not all finite numbers")
    return hot.index(1.0) + 1, count, tail


def _span(centre: float, size: float, extent: int) -> tuple[int, int]:
    """The pixels [lo, hi) of one axis whose centres lie in a box of `size` about `centre` (both in pixels, pixel
    i covering i to i + 1), cut to the patch; the pixel that holds the centre where the box holds no pixel centre.
    (0, 0) for a box that lies outside the patch."""
    lo = int(np.ceil(centre - size / 2 - 0.5))
    hi = int(np.ceil(centre + size / 2 - 0.5))
    if hi <= lo:
        lo = int(np.floor(centre))
        hi = lo + 1
    lo, hi = max(lo, 0), min(hi, extent)
    return (lo, hi) if hi > lo else (0, 0)


class _Clips:
    """The clips as (frames, clips, rows, columns); with `tables`, their rows painted on that grid."""

    axes = "tzyx"
    voxel_size_nm = None      # the clips state no pixel size and no frame interval

    def __init__(self, io: IO, clips: list[str], tables: list[str] | None):
        self._io, self._clips, self._tables = io, clips, tables
        self._rows: dict[int, tuple[int, int, int, int, int, int]] = {}   # clip -> class, frame, y0, y1, x0, x1
        self._classes: int | None = None
        fh, ranged = self._open(clips[0])
        try:
            with tifffile.TiffFile(fh) as tif:
                frames, page, stored = self._layout(tif, clips[0])
        finally:
            fh.close()
        self._frames, self._page, self._stored = frames, page, stored
        self.shape = (frames, len(clips), *page)
        self.dtype = np.dtype(np.uint8) if tables is not None else stored.newbyteorder("=")
        self.access = "chunk" if ranged and tables is None else "plane"
        if tables is not None:
            self._box(0)      # a first table that is not such a row fails the open, not a read

    def _open(self, url: str) -> tuple[BinaryIO, bool]:
        """(the file, whether it is read by range): a deflated zip member has to be taken whole."""
        try:
            return self._io.open(url), True
        except NeedsFetch:
            return open(self._io.fetch(url), "rb"), False

    @staticmethod
    def _layout(tif: tifffile.TiffFile, url: str) -> tuple[int, tuple[int, int], np.dtype]:
        """(frames, (rows, columns), dtype as stored) of a clip: grey pages of one size and type, one per frame."""
        series = tif.series
        says = [f"{s.axes} {list(s.shape)} {s.dtype}" for s in series[:8]]
        if len(series) != 1:
            raise ValueError(f"{url}: not one movie of equal grey pages but {len(series)} image series: {says}")
        axes, shape = series[0].axes, tuple(series[0].shape)
        if axes == "YX":
            axes, shape = "QYX", (1, *shape)
        if len(axes) != 3 or axes[0] not in FRAME_AXES or axes[1:] != "YX":
            raise ValueError(f"{url}: its {len(tif.pages)} pages are not the frames of one grey movie: the file "
                             f"says axes {series[0].axes} {list(series[0].shape)} {series[0].dtype} (pages that "
                             f"name no axis, or T, are read as frames; Z, C or samples are not)")
        if shape[0] != len(tif.pages):
            raise ValueError(f"{url}: {len(tif.pages)} pages for a series of {says[0]}")
        return shape[0], (shape[1], shape[2]), np.dtype(tif.byteorder + series[0].dtype.char)

    def _plane(self, k: int, t: int, y0: int, y1: int) -> np.ndarray:
        """Rows y0 to y1 of frame t of clip k."""
        url = self._clips[k]
        fh, _ = self._open(url)
        try:
            with tifffile.TiffFile(fh) as tif:
                got = self._layout(tif, url)
                if got != (self._frames, self._page, self._stored):
                    raise ValueError(
                        f"{url} holds {got[0]} frames of {got[1][0]}x{got[1][1]} {got[2].name}, the first clip "
                        f"{self._clips[0]} {self._frames} of {self._page[0]}x{self._page[1]} {self._stored.name}: "
                        f"the clips of one array share frames, page size and dtype; bind those that differ as "
                        f"another array")
                page = tif.pages[t]
                width = self._page[1] * self._stored.itemsize
                if page.is_final and sum(page.databytecounts) >= self._page[0] * width:
                    fh.seek(page.dataoffsets[0] + y0 * width)
                    data = fh.read((y1 - y0) * width)
                    if len(data) != (y1 - y0) * width:
                        raise ValueError(f"{url}: frame {t} ends before its rows {y0} to {y1}")
                    return np.frombuffer(data, self._stored).reshape(y1 - y0, self._page[1])
                return np.asarray(page.asarray())[y0:y1]
        finally:
            fh.close()

    def _box(self, k: int) -> tuple[int, int, int, int, int, int]:
        """(class value, event frame, y0, y1, x0, x1) of clip k's row."""
        if k not in self._rows:
            url = self._tables[k]
            try:
                fh = self._io.open(url)
            except NeedsFetch:
                fh = open(self._io.fetch(url), "rb")
            try:
                text = fh.read(1 << 20).decode("utf-8", "replace")
            finally:
                fh.close()
            value, count, (x, y, t, height, width, _) = _row(text, url)
            if self._classes not in (None, count):
                raise ValueError(f"{url}: a one-hot of {count} classes, the first table {self._tables[0]} has "
                                 f"{self._classes}")
            self._classes = count
            at = t * (self._frames - 1)
            frame = int(round(at))
            if abs(at - frame) > WHOLE or not 0 <= frame < self._frames:
                raise ValueError(f"{url}: t = {t} is frame {at} of the clip's {self._frames} (frame = t x (frames "
                                 f"- 1), the event's place among frames 0 to {self._frames - 1}), not one of them")
            rows, cols = self._page
            self._rows[k] = (value, frame, *_span(y * rows, height * rows, rows), *_span(x * cols, width * cols, cols))
        return self._rows[k]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        picks, kept = [], []
        for axis, n in zip(self.axes, self.shape):
            want = region.get(axis, slice(None))
            if isinstance(want, slice):
                picks.append(range(*want.indices(n)))
                kept.append(True)
            else:
                i = operator.index(want)
                if not -n <= i < n:
                    raise IndexError(f"{axis} = {i} is outside the array's {n}")
                picks.append(range(i % n, i % n + 1))
                kept.append(False)
        ts, ks, ys, xs = picks
        out = np.zeros((len(ts), len(ks), len(ys), len(xs)), self.dtype)
        if out.size:
            y0, y1 = min(ys), max(ys) + 1
            rows = np.asarray(ys) - y0
            cols = np.asarray(xs)
            for b, k in enumerate(ks):
                for a, t in enumerate(ts):
                    if self._tables is None:
                        out[a, b] = self._plane(k, t, y0, y1)[rows][:, cols]
                        continue
                    value, frame, by0, by1, bx0, bx1 = self._box(k)
                    if t == frame:
                        inside = ((rows + y0 >= by0) & (rows + y0 < by1))[:, None] & ((cols >= bx0) & (cols < bx1))
                        out[a, b][inside] = value
        return out[tuple(slice(None) if keep else 0 for keep in kept)]


def open_array(src: Source, io: IO) -> Array:
    if not src.urls:
        raise ValueError("no urls: name the clips as '<zip url>::<member name or glob>' (and, for the label, "
                         "their .csv tables beside them)")
    files = _files(src.urls, io)
    clips = [u for u in files if u.lower().endswith(CLIP_ENDS)]
    tables = [u for u in files if u.lower().endswith(TABLE_ENDS)]
    known = set(clips) | set(tables)
    other = [u for u in files if u not in known]
    if other:
        raise ValueError(f"{len(other)} of the files the urls stand for are neither clips (.tif, .tiff) nor row "
                         f"tables (.csv), e.g. {other[:3]}: narrow the glob to the clips ('<folder>/*.tif')")
    if not clips:
        raise ValueError(f"the urls stand for {len(tables)} .csv tables and no clip (.tif, .tiff): a label names "
                         f"its clips too ('<folder>/*.tif' beside '<folder>/*.csv'), their pages give the grid")
    if not tables:
        return _Clips(io, clips, None)
    by_stem = {_stem(u): u for u in tables}
    if len(by_stem) != len(tables):
        raise ValueError("two tables differ only in the case or form of their extension")
    bare = [u for u in clips if _stem(u) not in by_stem]
    spare = sorted(set(by_stem) - {_stem(u) for u in clips})
    if bare or spare:
        raise ValueError(
            f"a clip and its table share a name up to the extension: {len(bare)} of {len(clips)} clips have no "
            f".csv among the urls (e.g. {bare[:2]}) and {len(spare)} of {len(tables)} tables no clip (e.g. "
            f"{[by_stem[s] for s in spare[:2]]})")
    return _Clips(io, clips, [by_stem[_stem(u)] for u in clips])
