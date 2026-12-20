"""A time-lapse kept as single-page grey TIFF files, one file per frame and channel, as one array with a t axis.

A plate reader's export `C-02_F0001_T0007_Z0001_C03.tif` is one image per well, field, time point and channel.
The files of one series are chosen by the urls (`<dir url>/::<glob>` over an HTTP directory index, a zip member
glob, plain urls), and `key`, a regular expression, reads from each name the number of its frame (`(?P<t>...)`)
and, where a frame has one file per channel, its channel (`(?P<c>...)`). The array is `tcyx`, or `tyx` without
the c group: the frames in the order of their numbers, compared as numbers, the channels in the order of their
keys or of `channels`. `frames` keeps a range of frame numbers, so that an acquisition of another channel set
(a terminal time point) stays out of the series or is read by itself.

`open_array` expands the urls and reads the first file's TIFF header, no other file. `read` reads the files of
the frame and channels it is asked for, only the rows asked for where the page is uncompressed, and checks each
file against the first (one page, grey, height, width, dtype).
"""
import re
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

GLOB_CHARS = "*?["
SHOWN = 8                   # names, keys or forms quoted in an error
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
KEY_IS = ("a regular expression (Python re) searched in each file's name, with the group (?P<t>\\d+) around the "
          "number that counts the frames and, where a frame has one file per channel, (?P<c>...) around the part "
          r"that names the channel, e.g. _T(?P<t>\d+)_Z0001_C(?P<c>\d+)\.tif$")
Region = dict[str, int | slice]
Grid = dict[int, dict[str, str]]            # {frame number: {channel key: url}}


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    """What a key is searched in: a zip member's name, folders included, or a plain file's whole url."""
    return _split(url)[1] or url


def _natural(key: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key: runs of digits compare as numbers (C2 before C10), ties by the text itself."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", key) if p], key


def _some(items: list) -> str:
    """The first SHOWN of a list, quoted, for an error."""
    return ", ".join(map(repr, items[:SHOWN])) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _runs(numbers: list[int]) -> str:
    """Frame numbers as their runs of consecutive numbers, for an error: '1..13, 15'."""
    runs: list[list[int]] = []
    for n in sorted(set(numbers)):
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    shown = [str(a) if a == b else f"{a}..{b}" for a, b in runs]
    return ", ".join(shown[:SHOWN]) + (f", ... ({len(shown)} runs, up to {runs[-1][1]})" if len(shown) > SHOWN else "")


def _sidecar(name: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._x.tif`): named like the file it describes, and not an image."""
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")


def _named(names: list[str], folders: bool = False) -> str:
    """What files are called, for an error: their names (without folders, unless `folders`), each run of digits
    written N, with how many files have that form and one of them."""
    forms: dict[str, list[str]] = {}
    for n in names:
        forms.setdefault(re.sub(r"\d+", "N", n if folders else n.rsplit("/", 1)[-1]), []).append(n)
    shown = [f"{form!r} ({len(v)} files, e.g. {min(v, key=_natural)!r})"
             for form, v in sorted(forms.items(), key=lambda kv: (-len(kv[1]), kv[0]))]
    return "; ".join(shown[:SHOWN]) + (f"; and {len(shown) - SHOWN} more forms" if len(shown) > SHOWN else "")


def _holds(container: str, io: IO) -> str:
    """What a zip or a directory index offers a glob, for an error."""
    names = [n for n in io.list(container) if not n.endswith("/") and not _sidecar(n)]
    return (f"{container} holds {len(names)} files, called (digits written N): {_named(names, folders=True)}"
            if names else f"{container} holds no files")


def _expand(urls: object, io: IO, param: str) -> list[str]:
    """The files the urls stand for (`io.expand`), once each, without the macOS sidecars a glob also matches. A
    glob that matches nothing says what its zip or directory holds."""
    if not (isinstance(urls, (list, tuple)) and urls and all(isinstance(u, str) and u for u in urls)):
        raise ValueError(f"{param} must be a list of urls (<dir url>/::<glob>, <zip url>::<member or glob>, or "
                         f"plain file urls), got {urls!r}")
    out: dict[str, None] = {}
    for url in urls:
        container, member = _split(url)
        glob = member is not None and any(ch in member for ch in GLOB_CHARS)
        try:
            found = io.expand(url)
        except ValueError as e:
            if not glob:
                raise
            raise ValueError(f"{param}: {e}; {_holds(container, io)}") from e
        kept = [u for u in found if not (glob and _sidecar(_name(u)))]
        if not kept:
            raise ValueError(f"{param}: {url} matches only macOS sidecar files (__MACOSX/, ._name), which are not "
                             f"images; {_holds(container, io)}")
        out.update(dict.fromkeys(kept))
    return list(out)


def _expression(params: dict, param: str, urls: list[str]) -> re.Pattern:
    """The regular expression of that param, compiled and checked: it has a group named t."""
    value = params.get(param)
    offer = (f"The {len(urls)} files the urls name are called (digits written N): "
             f"{_named([_name(u) for u in urls])}")
    if value is None:
        raise ValueError(f"params.{param} is not set. It is {KEY_IS}. {offer}")
    if not (isinstance(value, str) and value):
        raise ValueError(f"params.{param} must be {KEY_IS}; got {value!r}. {offer}")
    try:
        expression = re.compile(value)
    except re.error as e:
        raise ValueError(f"params.{param} {value!r} is not a regular expression: {e}. It is {KEY_IS}") from None
    if "t" not in expression.groupindex:
        raise ValueError(f"params.{param} {value!r} has no group named t: this snippet reads a time series, whose "
                         f"frames it orders by the number that group reads from each name. It is {KEY_IS}. {offer}")
    return expression


def _window(value: object) -> tuple[int, int] | None:
    """params.frames as (first, last) frame numbers, both kept; None when it is not set."""
    if value is None:
        return None
    if not (isinstance(value, (list, tuple)) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) for v in value) and value[0] <= value[1]):
        raise ValueError("params.frames must be [first, last]: the lowest and the highest frame number kept, as "
                         f"the file names count them (e.g. [1, 13] for T0001..T0013), got {value!r}")
    return int(value[0]), int(value[1])


def _grid(urls: list[str], key: re.Pattern, param: str, window: tuple[int, int] | None) -> Grid:
    """{frame number: {channel key: url}} of the files, as `key` reads their names, for the frames inside
    `window`. Without a c group the channel key is ''. A file without a key, a frame key that is not a number
    and two files of one frame and channel raise."""
    grid: Grid = {}
    has_c = "c" in key.groupindex
    for url in urls:
        m = key.search(_name(url))
        t, c = (m.group("t"), m.group("c") if has_c else "") if m else (None, None)
        if not t or (has_c and not c):
            raise ValueError(f"params.{param} {key.pattern!r} reads no key from {_name(url)!r}, which the urls name. "
                             "Narrow the urls' glob to the files of this series, or widen the expression. The "
                             f"{len(urls)} files the urls name are called (digits written N): "
                             f"{_named([_name(u) for u in urls])}")
        if not (t.isascii() and t.isdigit()):
            raise ValueError(f"params.{param} {key.pattern!r} reads the frame {t!r} from {_name(url)!r}, which is not "
                             "a whole number: the frames are ordered by that number, so put the t group around the "
                             r"digits alone, (?P<t>\d+)")
        frame = int(t)
        other = grid.setdefault(frame, {}).setdefault(c, url)
        if other != url:
            where = f"frame {frame}" + (f" and channel {c!r}" if has_c else "")
            raise ValueError(f"params.{param} {key.pattern!r} reads {where} from both {_name(other)!r} and "
                             f"{_name(url)!r}; a frame and channel is one file. Narrow the urls' glob to one "
                             "series (one well and field, one folder), or write an expression that tells the "
                             "two apart")
    if window is None:
        return grid
    kept = {t: files for t, files in grid.items() if window[0] <= t <= window[1]}
    if not kept:
        raise ValueError(f"params.frames {list(window)} keeps no file: the files the urls name have the frame "
                         f"numbers {_runs(list(grid))}")
    return kept


def _count(n: int) -> str:
    return f"{n} frame" + ("" if n == 1 else "s")


def _offer(grid: Grid) -> str:
    """The channels the files have, each with the frames that have it, for an error."""
    found: dict[str, list[int]] = {}
    for t, files in grid.items():
        for c in files:
            found.setdefault(c, []).append(t)
    return f"the files have {_count(len(grid))} ({_runs(list(grid))}) and the channels " + ", ".join(
        f"{c!r} ({_count(len(found[c]))}: {_runs(found[c])})" for c in sorted(found, key=_natural))


def _channels(grid: Grid, wanted: object, has_c: bool) -> list[str]:
    """The channel keys of the c axis, in order: the ones params.channels names, or all the files have. Every
    frame must have a file of each."""
    found = {c for files in grid.values() for c in files}
    if wanted is None:
        chosen = sorted(found, key=_natural)
    else:
        if not has_c:
            raise ValueError("params.channels is set, but params.key has no (?P<c>...) group, so the files have no "
                             "channel keys to choose from; leave channels out")
        if not (isinstance(wanted, list) and wanted and all(isinstance(c, (str, int)) and not isinstance(c, bool)
                                                            for c in wanted)):
            raise ValueError("params.channels must be a list of channel keys as the file names write them, e.g. "
                             f"['01', '03'], got {wanted!r}; {_offer(grid)}")
        chosen = [str(c) for c in wanted]
        missing = [c for c in chosen if c not in found]
        if missing or len(set(chosen)) != len(chosen):
            raise ValueError(f"params.channels {wanted!r}: " + (f"no file has the channel key {_some(missing)}"
                                                                if missing else "a channel is named twice")
                             + f"; {_offer(grid)} (a key is the text params.key's c group matches, so '1' is not "
                             "'01')")
    for c in chosen:
        lacking = sorted(t for t, files in grid.items() if c not in files)
        if lacking:
            raise ValueError(f"channel {c!r} has no file for {len(lacking)} of the {len(grid)} frames: "
                             f"{_runs(lacking)}; {_offer(grid)}. A series has every channel in every frame: keep "
                             "the frames that have them all with params.frames ([first, last] frame number) or "
                             "with the urls' globs, or name the complete channels in params.channels")
    return chosen


def _even(frames: list[int], gaps: object) -> None:
    """Refuse frame numbers that are not one step apart, unless params.gaps takes them."""
    if gaps not in (None, False, True):
        raise ValueError(f"params.gaps must be true or false, got {gaps!r}")
    steps = {b - a for a, b in zip(frames, frames[1:])}
    if gaps or len(steps) < 2:
        return
    step = min(steps)
    after = [a for a, b in zip(frames, frames[1:]) if b - a != step]
    raise ValueError(f"the {len(frames)} frame numbers ({_runs(frames)}) are not evenly spaced: their smallest step "
                     f"is {step}, but the frame after {_some(after)} lies further on, so a frame is missing or was "
                     "never taken there, and the frames on its two sides are not one interval apart. Keep a run "
                     "without a gap with params.frames ([first, last]), or set params.gaps true to present the "
                     "frames there are, in the order of their numbers")


def _page(tif: tifffile.TiffFile, where: str) -> tuple[tifffile.TiffPage, np.dtype]:
    """The one grey page of a single-image TIFF and the dtype of its samples (native byte order); anything else
    raises, saying what the file holds."""
    if len(tif.pages) != 1:
        raise ValueError(f"{where} has {len(tif.pages)} pages; this snippet reads one image per file (a file of "
                         "several pages is a stack or a multi-channel image by itself)")
    page = tif.pages[0]
    if page.dtype is None or page.axes != "YX":
        raise ValueError(f"{where}: a page of axes {page.axes!r}, shape {tuple(page.shape)}, dtype {page.dtype} "
                         "(samples per pixel, e.g. RGB, or an unknown sample format); this snippet reads grey "
                         "pages, one channel per file")
    if page.photometric == tifffile.PHOTOMETRIC.PALETTE:
        raise ValueError(f"{where} is a palette (indexed-colour) TIFF: its stored values are indices into a colour "
                         "table, which this snippet does not read")
    dtype = np.dtype(page.dtype).newbyteorder("=")
    if dtype.kind not in "uif":
        raise ValueError(f"{where}: samples of dtype {dtype} are not read by this snippet (integers and floats are)")
    return page, dtype


def _rows_at(page: tifffile.TiffPage) -> int | None:
    """The file offset of row 0 of a page whose rows lie in the file as they are, one after another: uncompressed
    whole-byte samples, no predictor, strips in order with no gap. None for any other page."""
    if not page.is_final or page.dtype is None:
        return None
    offsets, counts = page.dataoffsets, page.databytecounts
    if not offsets or len(offsets) != len(counts) or sum(counts) != page.shape[0] * page.shape[1] * page.dtype.itemsize:
        return None
    if any(o + c != nxt for o, c, nxt in zip(offsets, counts, offsets[1:])):
        return None
    return int(offsets[0])


def _voxel_size(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """The pixel size an ImageJ TIFF states (its unit, and pixels per unit in X/YResolution); None when the file
    does not say. A plain TIFF's resolution tags are a print resolution, and are not read."""
    meta = tif.imagej_metadata if tif.is_imagej else None
    if not meta or meta.get("unit") not in NM:
        return None
    out, tags = {}, tif.pages[0].tags
    for a, tag in (("y", "YResolution"), ("x", "XResolution")):
        num, den = tags[tag].value if tag in tags else (0, 0)
        if num and den:
            out[a] = den / num * NM[meta["unit"]]
    return out or None


class _Series:
    """The chosen files as one array, `urls[t][c]` being the file of frame t and channel c."""
    access = "plane"            # a file is one channel of one frame; see the README for what a read fetches

    def __init__(self, io: IO, urls: list[list[str]], has_c: bool):
        self._io, self._urls = io, urls
        self._rows: dict[str, tuple[int, str]] = {}     # url -> (offset of row 0, byte order), files read by rows
        self._kept: tuple[int, dict[int, np.ndarray]] = (-1, {})    # files decoded whole, of one frame
        self._first = urls[0][0]
        fh, ranged = self._open(self._first)
        try:
            with self._tiff(fh, self._first) as tif:
                page, self.dtype = _page(tif, self._first)
                self._plane_shape = (int(page.shape[0]), int(page.shape[1]))
                self.voxel_size_nm = _voxel_size(tif)
                self._note(self._first, page, tif, ranged)
        finally:
            fh.close()
        self.axes = "t" + ("c" if has_c else "") + "yx"
        self.shape = (len(urls),) + ((len(urls[0]),) if has_c else ()) + self._plane_shape

    def _open(self, url: str) -> tuple[BinaryIO, bool]:
        """(the file, whether it is read by range): by range where it can be read so (a plain url, a stored zip
        member), else staged whole (a deflated member, which cannot be read in part, or a server without
        Range)."""
        try:
            return self._io.open(url), True
        except NeedsFetch:
            return open(self._io.fetch(url), "rb"), False

    @staticmethod
    def _tiff(fh: BinaryIO, url: str) -> tifffile.TiffFile:
        try:
            return tifffile.TiffFile(fh, name=_name(url).rsplit("/", 1)[-1])
        except tifffile.TiffFileError as e:
            raise ValueError(f"{url} is not a TIFF file ({e}); narrow the urls' glob to the images") from None

    def _note(self, url: str, page: tifffile.TiffPage, tif: tifffile.TiffFile, ranged: bool) -> None:
        """Remember where the rows of a file read by range lie, so that its header is read once."""
        at = _rows_at(page) if ranged else None
        if at is not None:
            self._rows[url] = (at, tif.byteorder)

    def _checked(self, fh: BinaryIO, url: str, ranged: bool) -> np.ndarray | None:
        """Read the header of a file not seen before and hold it to the first file's page. A file whose rows can
        be read by range is noted and None returned; any other is decoded whole and returned."""
        with self._tiff(fh, url) as tif:
            page, stored = _page(tif, url)
            if tuple(page.shape) != self._plane_shape:
                raise ValueError(f"{url} is {page.shape[0]}x{page.shape[1]} (height x width), but the frames of "
                                 f"the array are {self._plane_shape[0]}x{self._plane_shape[1]}, the size of its "
                                 f"first file {self._first}; an array has one shape. Narrow the urls to the "
                                 "files of one size")
            if stored != self.dtype:
                raise ValueError(f"{url} stores {stored}, but the array is {self.dtype}, as its first file "
                                 f"{self._first} stores; the files of one array have one dtype. Narrow the urls, "
                                 "params.frames or params.channels to the files of one dtype")
            self._note(url, page, tif, ranged)
            if url in self._rows:
                return None
            a = np.asarray(page.asarray())
        if a.shape != self._plane_shape:
            raise ValueError(f"{url} decodes to shape {a.shape}, not the {self._plane_shape} of its header")
        return a.astype(self.dtype, copy=False)

    def _file(self, t: int, c: int, ys: int | slice, xs: int | slice) -> np.ndarray:
        """[ys, xs] of the file of frame t and channel c."""
        if self._kept[0] == t and c in self._kept[1]:
            return self._kept[1][c][ys, xs]
        url = self._urls[t][c]
        fh, ranged = self._open(url)
        try:
            if url not in self._rows:
                a = self._checked(fh, url, ranged)
                if a is not None:               # decoded whole: kept while the reads stay on this frame
                    if self._kept[0] != t:
                        self._kept = (t, {})
                    self._kept[1][c] = a
                    return a[ys, xs]
            at, byteorder = self._rows[url]     # only the rows asked for are fetched
            height, width = self._plane_shape
            rows = np.arange(height)[ys]
            if rows.size == 0:
                return np.empty((0, width), self.dtype)[:, xs]
            lo, hi = int(rows.min()), int(rows.max())
            in_file = self.dtype.newbyteorder(byteorder)
            fh.seek(at + lo * width * in_file.itemsize)
            data = fh.read((hi - lo + 1) * width * in_file.itemsize)
            if len(data) != (hi - lo + 1) * width * in_file.itemsize:
                raise OSError(f"{url}: rows {lo}..{hi} read back as {len(data)} bytes")
            block = np.frombuffer(data, in_file).reshape(hi - lo + 1, width)
            return block[rows - lo][..., xs].astype(self.dtype, copy=False)
        finally:
            fh.close()

    def read(self, region: Region) -> np.ndarray:
        ys, xs = region.get("y", slice(None)), region.get("x", slice(None))
        # the file indices asked for, as numpy selects them: an index out of range is an IndexError
        ti = np.arange(len(self._urls))[region.get("t", slice(None))]
        ci = np.arange(len(self._urls[0]))[region.get("c", slice(None)) if "c" in self.axes else 0]
        yx = np.broadcast_to(np.zeros((), self.dtype), self._plane_shape)[ys, xs].shape
        out = np.empty((ti.size, ci.size) + yx, self.dtype)
        for i, t in enumerate(ti.ravel()):
            for j, c in enumerate(ci.ravel()):
                out[i, j] = self._file(int(t), int(c), ys, xs)
        return out.reshape(ti.shape + ci.shape + yx)


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    window = _window(params.get("frames"))
    urls = _expand(list(src.urls), io, "the binding's urls")
    key = _expression(params, "key", urls)
    has_c = "c" in key.groupindex
    grid = _grid(urls, key, "key", window)
    channels = _channels(grid, params.get("channels"), has_c)
    frames = sorted(grid)
    _even(frames, params.get("gaps"))

    pair_urls = params.get("pair_urls")
    if pair_urls is None and params.get("pair_key") is not None:
        raise ValueError("params.pair_key reads the frame numbers of the files of params.pair_urls, which is not "
                         "set")
    if pair_urls is not None:
        # the frame numbers of the array this one is bound to pair with, read from its file names as it reads them
        theirs = _expand(pair_urls, io, "params.pair_urls")
        other = sorted(_grid(theirs, _expression(params, "pair_key", theirs), "pair_key", window))
        if frames != other:
            here, there = sorted(set(frames) - set(other)), sorted(set(other) - set(frames))
            raise ValueError(f"the {len(frames)} frames of this array and the {len(other)} of params.pair_urls do "
                             f"not pair frame for frame: {len(here)} frame numbers only here ({_runs(here) or '-'}), "
                             f"{len(there)} only there ({_runs(there) or '-'}). Keep the frames both have with "
                             "params.frames in both arrays, or with their urls")
    return _Series(io, [[grid[t][c] for c in channels] for t in frames], has_c)
