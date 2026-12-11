"""A label only: centre lines stored as point coordinates, drawn as one pixel wide polylines with one id per
line on the grid of the PNG frames they belong to, one frame per z plane (`zyx`, uint16, 0 background).

The urls name the frames (`.png`, by glob or one by one, as the raw's binding names them: they give the plane
order and the grid) and the coordinate files, told apart by their extension and checked by their first bytes.
The coordinates come in one of two forms:

- a `.json` table, one object keyed by the name of a frame's folder: `table[folder]["splines"]` is a list of
  `{"x": [...], "y": [...]}`, the lines of the one frame bound from that folder (id = position in the list,
  from 1);
- a `.npy` array beside the frames, in their folder: (frames, lines, points, 2 = x and y); the plane of
  `<n>.png` draws `array[n]` (id = position along the lines axis, from 1). Never unpickled.

x is the column and y the row, in pixels of the frame with a pixel's centre on its whole coordinates, so a
point lies in pixel (floor(y + 0.5), floor(x + 0.5)). What lies outside the frame is cut off.

`open_array` expands the urls, reads the first frame's PNG header and, for the table form, the tables. `read`
reads the header of each frame it is asked for and that frame's `.npy`; no PNG is decoded.
"""
import json
import struct
from collections.abc import Sequence
from fnmatch import fnmatchcase
from io import BytesIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
NPY = b"\x93NUMPY"
HEAD = 33                               # a PNG's signature (8) and its IHDR chunk (length 4, type 4, data 13, CRC 4)
MAX_ID = int(np.iinfo(np.uint16).max)
LIMIT = 1e9                             # a coordinate beyond it (or NaN, or infinite) is not a pixel position
KINDS = (".png", ".json", ".npy")       # frames, tables of splines, coordinate arrays


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    """What params.skip is matched against: a zip member's name, a plain file's whole url."""
    return _split(url)[1] or url


def _place(url: str) -> tuple[str, str, str]:
    """(the folder a file lies in, that folder's own name, the file's name). The folder identifies it among
    the urls (a zip member's includes its zip); a member at the top of a zip has the folder name ''."""
    container, member = _split(url)
    folder, _, name = (url if member is None else member).rpartition("/")
    return (folder if member is None else f"{container}::{folder}"), folder.rpartition("/")[2], name


def _shown(value: object) -> str:
    """A value of a file for an error message, cut."""
    text = repr(value)
    return text if len(text) <= 160 else text[:160] + "..."


def _some(names: Sequence[str]) -> str:
    """The first few of a list of names, and how many there are, for an error message."""
    return ", ".join(repr(n) for n in names[:5]) + (f", ... ({len(names)} in all)" if len(names) > 5 else "")


def _bytes(io: IO, url: str, n: int = -1) -> bytes:
    """The first n bytes of a file (all of it by default): by range where it can be read so (a stored member, a
    plain url), else from the staged file (a deflated member, a server without Range)."""
    try:
        with io.open(url) as fh:
            return fh.read(n)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as fh:
            return fh.read(n)


def _png_size(head: bytes, url: str) -> tuple[int, int]:
    """(height, width) from the first HEAD bytes of a PNG."""
    if head[:8] != PNG:
        raise ValueError(f"{url} is not a PNG (starts {head[:8]!r}); the .png urls are the frames the lines were "
                         "marked on")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{url}: a PNG without an IHDR chunk after its signature")
    width, height = struct.unpack(">II", head[16:24])
    if not width or not height:
        raise ValueError(f"{url}: a PNG of {height}x{width} (height x width)")
    return height, width


def _table(data: bytes, url: str) -> dict:
    """A table of splines: the JSON object of a `.json` url."""
    try:
        table = json.loads(data)
    except ValueError as e:             # a JSON or a UTF-8 decoding error
        raise ValueError(f"{url} is not JSON ({e}; starts {data[:16]!r})") from None
    if not isinstance(table, dict):
        raise ValueError(f"{url}: expected a JSON object keyed by the frames' folder names, got {_shown(table)}")
    return table


def _splines(entry: object, where: str) -> list[np.ndarray]:
    """The lines of one table entry, `{"splines": [{"x": [...], "y": [...]}, ...]}`, each as (points, 2) x, y."""
    if not isinstance(entry, dict) or not isinstance(entry.get("splines"), list):
        keys = f"an object with the keys {sorted(entry)}" if isinstance(entry, dict) else _shown(entry)
        raise ValueError(f"{where}: expected an object with a 'splines' list, got {keys}")
    if len(entry["splines"]) > MAX_ID:
        raise ValueError(f"{where}: {len(entry['splines'])} splines; the ids of a plane are uint16, at most {MAX_ID}")
    lines = []
    for number, spline in enumerate(entry["splines"], 1):
        x, y = (spline.get("x"), spline.get("y")) if isinstance(spline, dict) else (None, None)
        if not (isinstance(x, list) and isinstance(y, list) and len(x) == len(y)
                and all(type(v) in (int, float) for v in x + y)):
            raise ValueError(f"{where}: spline {number} is not {{'x': [numbers], 'y': [as many numbers]}}: "
                             f"{_shown(spline)}")
        try:
            points = np.array([x, y], dtype=np.float64).T.reshape(-1, 2)
        except OverflowError:           # a whole number too large for a float
            points = np.full((1, 2), np.inf)
        if not (np.abs(points) <= LIMIT).all():
            raise ValueError(f"{where}: spline {number} has a coordinate that is not a number within +-{LIMIT:g}: "
                             f"{_shown(spline)}")
        lines.append(points)
    return lines


def _coords(data: bytes, url: str) -> np.ndarray:
    """A `.npy` of coordinates as its (frames, lines, points, 2) array. Never unpickled."""
    if data[:6] != NPY:
        raise ValueError(f"{url} is not a .npy file (starts {data[:8]!r})")
    try:
        a = np.load(BytesIO(data), allow_pickle=False)
    except (ValueError, EOFError, OSError) as e:
        raise ValueError(f"{url}: the .npy does not load: {e}") from e
    if a.ndim != 4 or a.shape[3] != 2 or a.dtype.kind not in "fiu" or a.shape[1] > MAX_ID:
        raise ValueError(f"{url}: a {a.dtype} array of shape {a.shape}; this snippet reads arrays of numbers shaped "
                         f"(frames, lines, points, 2 = x and y) with at most {MAX_ID} lines")
    return a


def _draw(shape: tuple[int, int], lines: Sequence[np.ndarray]) -> np.ndarray:
    """A plane of `shape` (height, width) with line k of `lines` (each (points, 2) x, y; within LIMIT) drawn as
    k + 1.

    A point lies in pixel (floor(y + 0.5), floor(x + 0.5)). Between two consecutive points P and Q, n being the
    larger of the differences of their pixels in x and in y, the pixels of the n + 1 points evenly spaced from P
    to Q on the straight piece between them are set: the pixels of P and of Q and one for each whole step along
    the longer axis, an 8-connected line one pixel wide. Pixels outside the plane are left out. Where lines
    share a pixel the highest number is kept.
    """
    plane = np.zeros(shape, np.uint16)
    starts, ends, numbers = [], [], []
    for number, points in enumerate(lines, 1):
        if len(points):                 # a line of one point is the piece from it to itself
            starts.append(points[:-1] if len(points) > 1 else points)
            ends.append(points[1:] if len(points) > 1 else points)
            numbers.append(np.full(len(starts[-1]), number, np.uint16))
    if not starts:
        return plane
    p, q = np.concatenate(starts).astype(np.float64), np.concatenate(ends).astype(np.float64)   # (pieces, 2)
    first, last = np.floor(p + 0.5), np.floor(q + 0.5)              # the pixels of P and Q (x, y), whole floats
    piece = np.arange(len(p))
    major = np.abs(last - first).argmax(axis=1)                     # the longer axis of a piece: 0 is x, 1 is y
    start, stop = first[piece, major], last[piece, major]
    n, way = np.abs(stop - start), np.where(stop < start, -1.0, 1.0)
    # step i of 0..n is at pixel start + way * i of the longer axis; the steps outside the plane are not made, so
    # a far point costs nothing
    edge = np.array([shape[1], shape[0]])[major] - 1
    low = np.maximum(np.where(way > 0, -start, start - edge), 0)
    high = np.minimum(np.where(way > 0, edge - start, start), n)
    count = np.maximum(high - low + 1, 0).astype(np.intp)
    of = np.repeat(piece, count)
    i = low[of] + (np.arange(count.sum()) - np.repeat(np.cumsum(count) - count, count))
    t = i / np.where(n[of] == 0, 1, n[of])                          # 0 at P, 1 at Q
    a = start[of] + way[of] * i
    b = np.floor((1 - t) * p[of, 1 - major[of]] + t * q[of, 1 - major[of]] + 0.5)
    x, y = np.where(major[of] == 0, a, b), np.where(major[of] == 0, b, a)
    inside = (x >= 0) & (x < shape[1]) & (y >= 0) & (y < shape[0])
    np.maximum.at(plane, (y[inside].astype(np.intp), x[inside].astype(np.intp)), np.concatenate(numbers)[of][inside])
    return plane


class _Planes:
    """One frame per z plane. The last plane drawn and the last `.npy` loaded are kept, so the patches of one
    plane cost one drawing and the frames of one folder one file."""
    axes = "zyx"
    access = "plane"            # the lines of one frame are one unit, whatever region of it is asked for
    voxel_size_nm = None        # neither the coordinate files nor a PNG header state a pixel size
    dtype = np.dtype(np.uint16)

    def __init__(self, io: IO, frames: list[str], splines: list[list[np.ndarray]] | None,
                 arrays: list[tuple[str, int]] | None):
        self._io, self._frames, self._splines, self._arrays = io, frames, splines, arrays
        self.shape = (len(frames), *_png_size(_bytes(io, frames[0], HEAD), frames[0]))
        self._last: tuple[int, np.ndarray] | None = None
        self._clip: tuple[str, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._frames))[z])[idx].copy()   # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._frames))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            url, first = self._frames[k], self._frames[0]
            height, width = _png_size(_bytes(self._io, url, HEAD), url)
            if (height, width) != self.shape[1:]:
                raise ValueError(f"{url} is {height}x{width} (height x width), but the planes of the array are "
                                 f"{self.shape[1]}x{self.shape[2]}, the size of its first frame {first}; an array "
                                 f"has one shape. params.skip leaves a frame out, e.g. ['*/{_place(url)[1]}/"
                                 f"{_place(url)[2]}'] (give the raw it pairs with the same skip)")
            self._last = (k, _draw((height, width), self._lines(k)))
        return self._last[1]

    def _lines(self, k: int) -> Sequence[np.ndarray]:
        """The lines of plane k, each as (points, 2) x, y."""
        if self._splines is not None:
            return self._splines[k]
        url, frame = self._arrays[k]
        if self._clip is None or self._clip[0] != url:
            self._clip = (url, _coords(_bytes(self._io, url), url))
        a = self._clip[1]
        if frame >= a.shape[0]:
            raise ValueError(f"{self._frames[k]}: the number of its file name, {frame}, is not a frame of {url}, "
                             f"which holds {a.shape[0]} frames (0..{a.shape[0] - 1}) of {a.shape[1]} lines of "
                             f"{a.shape[2]} points")
        points = a[frame].astype(np.float64)
        fine = np.abs(points) <= LIMIT
        if not fine.all():
            bad = np.flatnonzero(~fine.all(axis=(1, 2)))
            raise ValueError(f"{url}: frame {frame} has coordinates that are not numbers within +-{LIMIT:g} (NaN, "
                             f"infinite or beyond) in {len(bad)} of its {len(points)} lines (the first is line "
                             f"{int(bad[0]) + 1}); such a line has no place on the frame")
        return points


def _from_tables(io: IO, frames: list[str], urls: list[str]) -> list[list[np.ndarray]]:
    """The lines of every frame, from the entry its folder's name has in the tables."""
    entries: dict[str, tuple[str, object]] = {}
    for url in urls:
        for key, entry in _table(_bytes(io, url), url).items():
            if key in entries:
                raise ValueError(f"the key {key!r} is in both {entries[key][0]} and {url}")
            entries[key] = (url, entry)
    offered = f"{' and '.join(urls)} with the {len(entries)} keys {_some(sorted(entries))}"
    used: dict[str, str] = {}
    splines = []
    for frame in frames:
        key = _place(frame)[1]
        if key not in entries:
            raise ValueError(f"{frame}: the name of its folder, {key!r}, is not a key of {offered}; a table's keys "
                             "are the names of the folders that hold the frames")
        if key in used:
            raise ValueError(f"{used[key]} and {frame} are both frames of the folder {key!r}, for which "
                             f"{entries[key][0]} has one list of splines; name the one frame of each folder that "
                             "the splines were marked on (the dataset says which), e.g. '*/05.png'")
        used[key] = frame
        splines.append(_splines(entries[key][1], f"{entries[key][0]}, key {key!r}"))
    return splines


def _from_arrays(frames: list[str], urls: list[str]) -> list[tuple[str, int]]:
    """(the `.npy` in a frame's folder, the frame's number from its file name) for every frame."""
    beside: dict[str, list[str]] = {}
    for url in urls:
        beside.setdefault(_place(url)[0], []).append(url)
    arrays = []
    for frame in frames:
        folder, _, name = _place(frame)
        found, stem = beside.get(folder, []), name[:-len(".png")]
        if len(found) != 1:
            raise ValueError(f"{frame}: {len(found)} of the .npy urls lie in its folder {found}; a frame's lines "
                             f"are read from the one .npy beside it. The .npy urls are {_some(urls)}")
        if not (stem.isascii() and stem.isdigit()):
            raise ValueError(f"{frame}: the file name is not a number; a frame <n>.png is drawn from frame n "
                             f"(the first axis, from 0) of {found[0]}")
        arrays.append((found[0], int(stem)))
    return arrays


def open_array(src: Source, io: IO) -> Array:
    skip = src.params.get("skip")
    if skip is not None and not (isinstance(skip, list) and skip and all(isinstance(s, str) and s for s in skip)):
        raise ValueError(f"params.skip must be a list of frame name patterns such as ['*/005_017/*.png'], got {skip!r}")
    if not src.urls:
        raise ValueError("the binding gives no url")
    urls = [u for url in src.urls for u in io.expand(url)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    of_kind: dict[str, list[str]] = {kind: [] for kind in KINDS}
    for url in urls:
        kind = next((k for k in KINDS if _name(url).lower().endswith(k)), None)
        if kind is None:
            raise ValueError(f"{url}: not a .png, .json or .npy file. The urls are the PNG frames (the raw's urls) "
                             "and the coordinate files: .json tables of splines, or the .npy arrays beside the frames")
        of_kind[kind].append(url)
    frames, tables, arrays = (of_kind[kind] for kind in KINDS)
    if not frames:
        raise ValueError("none of the urls is a .png: the planes and their grid are the frames the lines were "
                         "marked on, so give the raw's urls beside the coordinate files")
    if bool(tables) == bool(arrays):
        raise ValueError(f"the urls name {len(tables)} .json and {len(arrays)} .npy files; give the coordinates in "
                         "one form: .json tables keyed by the frames' folder names, or the .npy arrays that lie in "
                         "the frames' folders")
    for pattern in skip or []:
        if not any(fnmatchcase(_name(u), pattern) for u in frames):
            raise ValueError(f"params.skip pattern {pattern!r} matches none of the {len(frames)} frames the urls "
                             f"name (the first is {_name(frames[0])!r}, the last {_name(frames[-1])!r}); a pattern "
                             "is matched against a zip member's whole name, folders included, or a plain file's "
                             "url, and '*' also crosses '/'")
    kept = [u for u in frames if not any(fnmatchcase(_name(u), pattern) for pattern in skip or [])]
    if not kept:
        raise ValueError(f"params.skip leaves none of the {len(frames)} frames the urls name")
    if tables:
        return _Planes(io, kept, _from_tables(io, kept, tables), None)
    return _Planes(io, kept, None, _from_arrays(kept, arrays))
