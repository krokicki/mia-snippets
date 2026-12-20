"""A time-lapse kept as one single-page RGB TIFF per frame in a zip, where the frames of ONE series are spread
over folders that each stand for a class, as one array with a t axis; and the class of each frame as a label.

    <set>/images/large/Pos0_1_102_frame_0001.tif        frame 1, class `large`
    <set>/images/small/Pos0_1_102_frame_0002.tif        frame 2, class `small`
    <set>/images/dead/Pos0_1_102_frame_0529.tif         frame 529, class `dead`

The urls are `<zip url>::<glob>` (or members by name), and the files they name are the frames of one series: they
share the folders above their class folder and their file name but for the frame number, which is the last run of
digits of the name (or the run `number` names), read as a number. Frame i is the file with the i-th lowest number,
whichever folder holds it. Without `classes` the array is the pictures (tcyx, c = R, G, B, uint8); with `classes`
(folder name -> id) it is the label (tyx, uint8): frame i holds the id of the folder that holds frame i's file,
over the whole plane.

`open_array` reads the zip's directory through `io` (which reads it once a job, whatever the number of arrays)
and, unless `size` gives the frames' height and width, the first frame's file. `read` takes the file of the frame
it is asked for, whole: one request for a member of some kilobytes, checked against the directory's CRC-32.
"""
import re
from collections import Counter
from typing import NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

GLOB_CHARS = "*?["
SHOWN = 12                  # folders, names or runs quoted in an error
SERIES_SHOWN = 400          # series quoted in the error that offers them: a binding chooses its series from it
DIGITS = re.compile(r"[0-9]+")
TIFF_ENDINGS = (".tif", ".tiff")
Region = dict[str, int | slice]


class _Frame(NamedTuple):
    number: int             # the frame number in the file's name
    url: str                # <zip url>::<member>
    folder: str             # the folder directly above the file: its class


def _split(url: str) -> tuple[str, str | None]:
    """(zip url, member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _n(n: int, what: str) -> str:
    return f"{n:,} {what}" + ("" if n == 1 else "s")


def _spans(numbers: list[int]) -> str:
    """Frame numbers as their runs of consecutive numbers, for an error: '1..12, 14'."""
    spans: list[list[int]] = []
    for n in sorted(set(numbers)):
        if spans and n == spans[-1][1] + 1:
            spans[-1][1] = n
        else:
            spans.append([n, n])
    shown = [str(a) if a == b else f"{a}..{b}" for a, b in spans]
    return ", ".join(shown[:SHOWN]) + (f", ... ({len(shown)} runs, up to {spans[-1][1]})" if len(shown) > SHOWN else "")


def _sidecar(name: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._x.tif`): named like the file it describes, and not an image."""
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")


def _held(io: IO, container: str) -> str:
    """What a zip holds, for the error of a glob that matches nothing: its folders with their file counts and one
    file of each."""
    folders: dict[str, list[str]] = {}
    for name in io.list(container):
        if not name.endswith("/") and not _sidecar(name):
            folder, _, base = name.rpartition("/")
            folders.setdefault(folder + "/" if folder else "", []).append(base)
    shown = [f"{folder!r} ({_n(len(v), 'file')}, e.g. {min(v)!r})" for folder, v in sorted(folders.items())]
    return (f"{container} holds {_n(sum(map(len, folders.values())), 'file')} in {_n(len(folders), 'folder')}: "
            + "; ".join(shown[:SHOWN]) + (f"; and {len(shown) - SHOWN} more folders" if len(shown) > SHOWN else ""))


def _members(urls: tuple[str, ...], io: IO) -> list[str]:
    """The member urls the binding's urls stand for, once each, without the macOS sidecars a glob also matches.
    Each url is `<zip url>::<member or glob>`; one that matches nothing says what its zip holds."""
    if not urls:
        raise ValueError("the binding gives no urls: give <zip url>::<glob over the frames of one series>, e.g. "
                         "'<zip url>::<folder>/*/<series>_frame_*.tif', where * stands for the class folder")
    out: dict[str, None] = {}
    listed: dict[str, set[str]] = {}        # the names of each zip, for the urls that name a member in full
    for url in urls:
        container, member = _split(url)
        if not member:
            raise ValueError(f"{url!r} names no zip member: this snippet reads the frames of one series from one "
                             "zip, named as <zip url>::<member or glob>, e.g. "
                             "'<zip url>::<folder>/*/<series>_frame_*.tif' (fnmatch syntax; * also crosses '/', so "
                             "it stands for the class folder)")
        if any(ch in member for ch in GLOB_CHARS):
            try:
                found = [u for u in io.expand(url) if not _sidecar(_split(u)[1] or "")]
            except ValueError as e:         # no member matches
                raise ValueError(f"{e}. {_held(io, container)}") from None
            if not found:
                raise ValueError(f"{url!r} matches only macOS sidecar files (__MACOSX/, ._name), which are not "
                                 f"images. {_held(io, container)}")
        else:
            if container not in listed:
                listed[container] = set(io.list(container))
            if member not in listed[container]:
                raise ValueError(f"no member {member!r} in {container}. {_held(io, container)}")
            found = [url]
        out.update(dict.fromkeys(found))
    return list(out)


def _series(members: list[str], number: object) -> list[_Frame]:
    """The frames of the one series the member urls name, in the order of their frame numbers.

    A file's class is the folder directly above it, its frame number one run of digits of its file name (the last,
    or the run `number` names: 0 the first, -1 the last), and its series what is left: the folders above the class
    folder and the file name without that run. Files of several series, two files of one frame number and frame
    numbers that are not evenly spaced raise, saying what the names hold."""
    if number is not None and (isinstance(number, bool) or not isinstance(number, int)):
        raise ValueError("params.number must be the index of the run of digits that is the frame number in a file's "
                         f"name (0 the first run, -1 the last, which is the default), got {number!r}")
    index = -1 if number is None else number
    bad = [_split(m)[1] or "" for m in members if not m.lower().endswith(TIFF_ENDINGS)]
    if bad:
        endings = sorted({b.rsplit("/", 1)[-1].rpartition(".")[2] if "." in b.rsplit("/", 1)[-1] else "(none)"
                          for b in bad})
        raise ValueError(f"the urls name {_n(len(bad), 'file')} not named as a TIFF file (endings: "
                         f"{', '.join(endings[:SHOWN])}), e.g. {bad[0]!r}: a frame is one .tif or .tiff file. "
                         "Narrow the glob to the frames' files (end it in .tif)")
    series: dict[tuple[str, str], dict[int, _Frame]] = {}
    for url in members:
        name = _split(url)[1] or ""
        above, _, base = name.rpartition("/")
        parent, _, folder = above.rpartition("/")
        stem = base.rpartition(".")[0]
        runs = list(DIGITS.finditer(stem))
        if not -len(runs) <= index < len(runs):
            offer = ", ".join(f"run {i} (or {i - len(runs)}): {r.group()}" for i, r in enumerate(runs))
            raise ValueError(f"{name!r}: " + (
                f"params.number {number!r} names no run of digits of the file name {base!r}, which has "
                f"{len(runs)}: {offer}. 0 is the first run and -1 the last" if runs else
                f"no digits in the file name {base!r}, so no frame number says which frame the file is. This "
                "snippet orders frames by the number in their names: narrow the glob to the frames' files"))
        run = runs[index]
        key = (parent + "/" if parent else "", base[:run.start()] + "#" + base[run.end():])
        frame = _Frame(int(run.group()), url, folder)
        first = series.setdefault(key, {}).setdefault(frame.number, frame)
        if first is not frame:
            raise ValueError(f"{_split(first.url)[1]!r} and {name!r} are both frame {frame.number} of the series "
                             f"{key[0]}<class>/{key[1]} (# is the frame number, run {index} of the name's digits): "
                             "a frame is one file in one class folder. Narrow the glob to the files of one series, "
                             "or name the run of digits that counts the frames in params.number")
    if len(series) > 1:
        parents: dict[str, list[str]] = {}
        for (parent, form), frames in sorted(series.items())[:SERIES_SHOWN]:
            parents.setdefault(parent, []).append(f"{form} ({len(frames)})")
        offer = "; ".join(f"under {parent or 'the top of the zip, '}<class>/: {', '.join(forms)}"
                          for parent, forms in parents.items())
        (parent, form), container = min(series), _split(members[0])[0]
        raise ValueError(
            f"the urls name the files of {len(series):,} series, written with # for the frame number (run {index} "
            f"of the digits of a file's name) and with their number of frames: {offer}"
            + (f"; and {len(series) - SERIES_SHOWN} more" if len(series) > SERIES_SHOWN else "")
            + ". One array is one series: narrow the glob to one of them, with * for the class folder and for the "
            f"frame number, e.g. '{container}::{parent}*/{form.replace('#', '*')}'. If these are the frames of one "
            "series whose frame number is another run of digits, name that run in params.number")
    frames = [f for _, f in sorted(next(iter(series.values())).items())]
    numbers = [f.number for f in frames]
    steps = {b - a for a, b in zip(numbers, numbers[1:])}
    if len(steps) > 1:
        raise ValueError(f"the {len(numbers)} frame numbers of the series ({_spans(numbers)}) are not evenly "
                         f"spaced: their smallest step is {min(steps)}, so frames are missing and the frames on "
                         "the two sides of a gap are not one interval apart. Narrow the glob to a run of frames "
                         "without a gap")
    return frames


def _ids(classes: object, frames: list[_Frame]) -> np.ndarray:
    """The class id of each frame: the id `classes` gives the folder that holds the frame's file."""
    folders = Counter(f.folder for f in frames)
    offer = ("The frames of this series lie in the folders "
             + ", ".join(f"{name!r} ({_n(n, 'frame')})" for name, n in sorted(folders.items()))
             + "; the mapping may name further folders, which other series of the zip use")
    if not isinstance(classes, dict) or not classes:
        raise ValueError("params.classes must map the name of each class folder (the folder directly above a "
                         f"frame's file) to its id, e.g. {{{', '.join(f'{name!r}: {i}' for i, name in enumerate(sorted(folders), 1))}}}, "
                         f"got {classes!r}. {offer}")
    ids: dict[str, int] = {}
    for name, value in classes.items():
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 255:
            raise ValueError(f"params.classes gives the folder {name!r} the id {value!r}: an id is a whole number "
                             "from 1 to 255 (0 is 'no class' to the harness)")
        ids[str(name)] = value          # a folder named by a number may be written unquoted
    missing = sorted(set(folders) - set(ids))
    if missing:
        raise ValueError(f"params.classes names no id for the folder{'s' if len(missing) > 1 else ''} "
                         f"{', '.join(map(repr, missing))}, which hold{'' if len(missing) > 1 else 's'} frames of "
                         f"this series; it names {', '.join(map(repr, sorted(ids)))}. {offer}")
    return np.array([ids[f.folder] for f in frames], np.uint8)


def _size(size: object) -> tuple[int, int] | None:
    if size is None:
        return None
    if not (isinstance(size, (list, tuple)) and len(size) == 2
            and all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in size)):
        raise ValueError(f"params.size must be [height, width] of a frame in pixels, e.g. [60, 59], got {size!r}. "
                         "Leave it out to have the size read from the first frame's file: the shape the smoke "
                         "then reports ends in the height and the width")
    return int(size[0]), int(size[1])


def _picture(io: IO, url: str) -> np.ndarray:
    """The picture of one frame's file as (3, height, width) uint8: R, G, B. The member is fetched whole (io
    checks it against the directory's CRC-32); a file that is not one page of 8-bit RGB raises with what it is."""
    name = _split(url)[1]
    try:
        with tifffile.TiffFile(io.fetch(url)) as tif:
            page = tif.pages[0]
            several = tif.pages.is_multipage            # the first two IFDs at most
            if (several or page.samplesperpixel != 3 or int(page.photometric) != 2 or page.dtype != np.uint8
                    or page.axes not in ("YXS", "SYX")):
                raise ValueError(
                    f"{name!r} is a TIFF of {'several pages' if several else '1 page'}, whose first page "
                    f"tifffile reads as axes {page.axes!r} {tuple(page.shape)} {page.dtype}, photometric "
                    f"{page.photometric!r}. This snippet reads frames that are each ONE page of 8-bit RGB (three "
                    "uint8 samples per pixel), as tcyx with c = R, G, B. Grey frames, stacks and other sample "
                    "types are another snippet's")
            data = page.asarray()
            contiguous = page.axes == "YXS"
    except tifffile.TiffFileError as e:
        raise ValueError(f"{name!r} is not a TIFF file ({e}); give a glob that matches the frames' TIFF files "
                         "only") from None
    return np.ascontiguousarray(np.moveaxis(data, -1, 0) if contiguous else data)


class _Pictures:
    axes = "tcyx"               # also for one frame; c = R, G, B
    dtype = np.dtype(np.uint8)
    voxel_size_nm = None        # a plain TIFF's resolution tags are a print resolution (72 dpi here), not read
    access = "plane"            # a file is one frame: a read costs the file of its frame, a deflated member whole

    def __init__(self, io: IO, frames: list[_Frame], size: tuple[int, int] | None):
        self._io, self._frames = io, frames
        self._last: tuple[int, np.ndarray] | None = None    # the frame decoded last: its other channels are asked next
        self._from = "params.size"
        if size is None:
            self._from = f"the first frame, {_split(frames[0].url)[1]!r}"
            self._last = (0, _picture(io, frames[0].url))
            size = self._last[1].shape[1:]
        self.shape = (len(frames), 3, *size)

    def _frame(self, k: int) -> np.ndarray:
        """(3, height, width) of frame k, checked against the size the array has."""
        if self._last is None or self._last[0] != k:
            data = _picture(self._io, self._frames[k].url)
            if data.shape[1:] != self.shape[2:]:
                h, w = self.shape[2:]
                raise ValueError(f"frame {k} of the series ({_split(self._frames[k].url)[1]!r}) is "
                                 f"{data.shape[1]} x {data.shape[2]} (height x width), not the {h} x {w} of "
                                 f"{self._from}: the frames of one series have one size"
                                 + (f". Set params.size to [{data.shape[1]}, {data.shape[2]}] in this array and "
                                    "the arrays paired with it, or leave it out" if self._from == "params.size"
                                    else ". Narrow the glob to the files of one series"))
            self._last = (k, data)
        return self._last[1]

    def read(self, region: Region) -> np.ndarray:
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        ts, cs, rows, cols = (np.atleast_1d(a) for a in asked)
        out = np.empty((len(ts), len(cs), len(rows), len(cols)), self.dtype)
        if out.size:
            for i, k in enumerate(ts.tolist()):
                out[i] = self._frame(k)[np.ix_(cs, rows, cols)]
        return out[tuple(0 if a.ndim == 0 else slice(None) for a in asked)]


class _Classes:
    axes = "tyx"                # also for one frame
    dtype = np.dtype(np.uint8)
    voxel_size_nm = None
    access = "plane"            # as the pictures it lies on; a read fetches nothing: the class is in the file's name

    def __init__(self, ids: np.ndarray, size: tuple[int, int]):
        self._ids = ids
        self.shape = (len(ids), *size)

    def read(self, region: Region) -> np.ndarray:
        asked = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        ts, rows, cols = (np.atleast_1d(a) for a in asked)
        out = np.empty((len(ts), len(rows), len(cols)), self.dtype)
        out[:] = self._ids[ts][:, None, None]
        return out[tuple(0 if a.ndim == 0 else slice(None) for a in asked)]


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    size = _size(p.get("size"))
    frames = _series(_members(tuple(src.urls), io), p.get("number"))
    if "classes" not in p:
        return _Pictures(io, frames, size)
    ids = _ids(p["classes"], frames)
    if size is None:                    # the size of the pictures the label lies on, from the first frame's file
        size = _picture(io, frames[0].url).shape[1:]
    return _Classes(ids, size)
