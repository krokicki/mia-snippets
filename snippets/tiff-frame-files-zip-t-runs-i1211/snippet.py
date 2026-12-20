"""A time-lapse kept as one single-page TIFF per frame among the members of a zip, as one array with a t axis
(`tyx`, or `tcyx` for pages with samples whose `channel` is not chosen).

The frames are the members a glob chooses, in the order of the number in each name. A series whose frames
change size is not one array, and neither is one with a number missing: the series falls into runs of
consecutive numbers of one frame layout, each run is one t array, and the binding names the run it presents by
its first and last frame number (`frames`). Frame i of a run is the file numbered first + i, so a raw and a
label bound to the same `frames` pair by number.

The zip is taken whole (`io.fetch` of its plain url) and read locally: see the README for why.
"""
import csv
import re
import zipfile
from fnmatch import fnmatchcase
from io import BytesIO, StringIO
from typing import NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

GLOB_CHARS = "*?["
SEPARATORS = "/\\"          # a zip written on Windows may name its members with backslashes
SHOWN = 12                  # folders, runs or table rows quoted in an error
COLUMNS = ("series", "frame_start", "frame_end", "um_per_pixel")     # of a calibration table
Region = dict[str, int | slice]


def _q(text: object) -> str:
    """A name for an error message, in single quotes and as it is written in a binding: a backslash stays one
    backslash (repr would double it), and a character that does not print becomes '?'."""
    return "'" + "".join(ch if ch.isprintable() else "?" for ch in str(text)) + "'"


def _cut(name: str) -> int:
    """Where the file name of a member starts: behind its last separator."""
    return max(name.rfind(sep) for sep in SEPARATORS) + 1


def _is_file(name: str) -> bool:
    """Not a directory entry, and not a macOS AppleDouble file (`__MACOSX/.../._x.tif`), which is named like
    the file it describes and is no image."""
    return bool(name) and name[-1] not in SEPARATORS and not name.startswith("__MACOSX") \
        and not name[_cut(name):].startswith("._")


def _offer(files: list[str]) -> str:
    """What a zip holds, for an error: each folder as a glob that chooses its files, with their number."""
    folders: dict[str, list[str]] = {}
    for name in files:
        base = name[_cut(name):]
        ending = base[base.rfind("."):] if "." in base else ""
        folders.setdefault(name[:_cut(name)] + "*" + ending, []).append(base)
    parts = [f"{_q(glob)} ({len(names)}: {_q(min(names))}" + (f" to {_q(max(names))})" if len(names) > 1 else ")")
             for glob, names in sorted(folders.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:SHOWN]]
    return f"the zip's {len(files)} files by folder and ending, as globs with their file counts: " + \
        "; ".join(parts) + \
        (f"; and {len(folders) - SHOWN} more" if len(folders) > SHOWN else "")


def _open_zip(io: IO, urls: tuple[str, ...]) -> tuple[str, zipfile.ZipFile]:
    """The one zip the binding names, staged whole and opened."""
    if len(urls) != 1 or "::" in urls[0][urls[0].find("/", urls[0].find("://") + 3):]:
        raise ValueError("the url is one zip's plain url, and the frames are chosen by params.members (a glob over "
                         "the member names), not by <zip url>::<member or glob>; got "
                         + (", ".join(map(_q, urls)) or "no url"))
    path = io.fetch(urls[0])            # the whole zip, once per job and then from the dataset cache
    try:
        return urls[0], zipfile.ZipFile(path)
    except zipfile.BadZipFile as e:
        with open(path, "rb") as fh:
            raise ValueError(f"{urls[0]} is not a zip file ({e}); its first bytes: {fh.read(16)!r}") from None


def _numbered(chosen: list[str], number: re.Pattern | None) -> list[tuple[int, str]]:
    """(frame number, member name) of the chosen members, in the order of the numbers. The number is the one
    run of digits in a file name without its ending, or what `number` matches in the member's full name."""
    frames: dict[int, str] = {}
    for name in chosen:
        if number is None:
            base = name[_cut(name):]
            runs = re.findall(r"\d+", base[:base.rfind(".")] if "." in base else base)
            if len(runs) != 1:
                raise ValueError(f"member {_q(name)} has {len(runs)} runs of digits in its file name, so its frame "
                                 "number is not the one number of the name: set params.number to a regular "
                                 "expression whose group matches the frame number, e.g. '_t(\\d+)'")
            digits = runs[0]
        else:
            m = number.search(name)
            digits = m.group(1 if number.groups else 0) if m is not None else ""
            if not (digits.isascii() and digits.isdigit()):
                raise ValueError(f"params.number {_q(number.pattern)} gives member {_q(name)} no frame number (it "
                                 f"matches {_q(digits) if m is not None else 'nothing'}): the group, or the whole "
                                 "match without one, is to match the digits of the number")
        k = int(digits)
        if k in frames:
            raise ValueError(f"members {_q(frames[k])} and {_q(name)} both have the frame number {k}: a series has "
                             "one file per frame. Narrow params.members to the files of one series (one folder), or "
                             "set params.number to an expression that tells them apart")
        frames[k] = name
    return sorted(frames.items())


class _Layout(NamedTuple):
    samples: int                # 0: a grey page (yx); otherwise the samples of each pixel
    height: int
    width: int
    dtype: str
    photometric: str

    def __str__(self) -> str:
        pixel = f"{self.samples} samples ({self.photometric})" if self.samples else f"grey ({self.photometric})"
        return f"{self.height} x {self.width} (y x), {self.dtype}, {pixel}"


def _page(tif: tifffile.TiffFile, where: str) -> tuple[tifffile.TiffPage, _Layout]:
    """The one page of a frame's file and its layout. The page count is that of the file's IFDs: what an ImageJ
    description says of the stack a frame was cut from (`images=50`) is not read."""
    if len(tif.pages) != 1:
        raise ValueError(f"{where} has {len(tif.pages)} pages; this snippet reads one frame per file, a file of "
                         "one page")
    page = tif.pages[0]
    if page.dtype is None or page.axes not in ("YX", "YXS", "SYX"):
        raise ValueError(f"{where}: a page of axes {page.axes!r}, shape {tuple(page.shape)}, dtype {page.dtype}, "
                         f"{page.bitspersample} bits per sample is not read by this snippet")
    if page.photometric in (tifffile.PHOTOMETRIC.PALETTE, tifffile.PHOTOMETRIC.MINISWHITE):
        raise ValueError(f"{where} is a {page.photometric.name} page: its stored values are indices into a colour "
                         "map, or inverted, which this snippet does not read")
    if page.axes == "YX":
        samples, (height, width) = 0, page.shape
    elif page.axes == "YXS":
        height, width, samples = page.shape
    else:
        samples, height, width = page.shape
    dtype = np.dtype(page.dtype).newbyteorder("=")
    return page, _Layout(int(samples), int(height), int(width), dtype.name, page.photometric.name)


def _tiff(archive: zipfile.ZipFile, name: str, where: str) -> tifffile.TiffFile:
    """A member, inflated whole into memory (zipfile checks its CRC-32) and opened as a TIFF."""
    try:
        return tifffile.TiffFile(BytesIO(archive.read(name)))
    except tifffile.TiffFileError as e:
        raise ValueError(f"{where} is not a TIFF file ({e}); narrow params.members to the frames") from None


class _Run(NamedTuple):
    numbers: list[int]          # consecutive
    names: list[str]
    layout: _Layout

    def __str__(self) -> str:
        count = len(self.numbers)
        return f"[{self.numbers[0]}, {self.numbers[-1]}]: {count} frame{'s' * (count != 1)} of {self.layout}"


def _runs(frames: list[tuple[int, str, _Layout]]) -> list[_Run]:
    """The series as runs: a new run starts where a frame's layout is not that of the frame before it, or its
    number is not the next one."""
    runs: list[_Run] = []
    for k, name, layout in frames:
        if runs and runs[-1].layout == layout and runs[-1].numbers[-1] + 1 == k:
            runs[-1].numbers.append(k)
            runs[-1].names.append(name)
        else:
            runs.append(_Run([k], [name], layout))
    return runs


def _voxel_size(archive: zipfile.ZipFile, member: str, run: _Run) -> dict[str, float]:
    """The pixel size of a run, from the row of the dataset's calibration table that names the run's folder and
    covers its frame numbers."""
    files = [n for n in dict.fromkeys(archive.namelist()) if _is_file(n)]
    if member not in files:
        tables = [n for n in files if n.lower().endswith((".csv", ".tsv", ".txt"))]
        raise ValueError(f"params.calibration: the zip has no member {_q(member)}; its csv, tsv and txt members: "
                         + (", ".join(map(_q, tables[:SHOWN])) or "none"))
    rows = list(csv.DictReader(StringIO(archive.read(member).decode("utf-8-sig", "replace"))))
    found = list(rows[0]) if rows else []
    if not all(column in found for column in COLUMNS):
        raise ValueError(f"params.calibration: {_q(member)} is not a table with the columns {list(COLUMNS)} and a "
                         f"row; its columns are {found[:SHOWN]}")
    folders = {name[:_cut(name)].rstrip(SEPARATORS) for name in run.names}
    series = {folder[_cut(folder):] for folder in folders}
    table = "; ".join(f"{_q(r['series'])} {r['frame_start']}-{r['frame_end']}: {r['um_per_pixel']}"
                      for r in rows[:SHOWN]) + (f"; and {len(rows) - SHOWN} more" if len(rows) > SHOWN else "")
    if len(folders) != 1:
        raise ValueError(f"params.calibration: a row names a series by its folder, and the frames {run} lie in "
                         f"{len(folders)} folders ({', '.join(map(_q, sorted(folders)[:SHOWN]))})")
    sizes = set()
    for r in rows:
        try:
            first, last, um = int(r["frame_start"]), int(r["frame_end"]), float(r["um_per_pixel"])
        except (TypeError, ValueError):
            raise ValueError(f"params.calibration: {_q(member)} has a row that is not series, two frame numbers "
                             f"and a pixel size: {dict(r)}") from None
        if (r["series"] or "").strip() in series and first <= run.numbers[0] and run.numbers[-1] <= last:
            sizes.add(um)
    if len(sizes) != 1 or not 0 < min(sizes) < float("inf"):
        raise ValueError(f"params.calibration: {_q(member)} has {len(sizes)} pixel sizes for the series "
                         f"{_q(next(iter(series)))}, frames {run.numbers[0]} to {run.numbers[-1]} (one row is to "
                         f"name the frames' folder and cover their numbers); its rows (series first-last: um per "
                         f"pixel): {table}")
    nm = round(sizes.pop() * 1000.0, 6)
    return {"y": nm, "x": nm}


class _Series:
    """One run of frames as a t array. A frame's member is inflated and decoded when a read first asks for it,
    and the frame decoded last is kept: the crops of one frame are read one by one."""

    access = "plane"            # a frame is one deflated member and one page: any box of it costs it whole

    def __init__(self, url: str, archive: zipfile.ZipFile, run: _Run, channel: int | None,
                 voxel_size_nm: dict[str, float] | None):
        self._url, self._archive, self._run, self._channel = url, archive, run, channel
        self._last: tuple[int, np.ndarray] | None = None
        layout = run.layout
        samples = layout.samples if channel is None else 0
        self._frame_axes = ("c" if samples else "") + "yx"
        self._frame_shape = ((samples,) if samples else ()) + (layout.height, layout.width)
        self.axes = "t" + self._frame_axes
        self.shape = (len(run.numbers),) + self._frame_shape
        self.dtype = np.dtype(layout.dtype)
        self.voxel_size_nm = voxel_size_nm

    def _frame(self, i: int) -> np.ndarray:
        """Frame i of the run as yx, or cyx with every sample."""
        if self._last is not None and self._last[0] == i:
            return self._last[1]
        name = self._run.names[i]
        where = f"{self._url} member {_q(name)} (frame {self._run.numbers[i]})"
        with _tiff(self._archive, name, where) as tif:
            page, layout = _page(tif, where)
            if layout != self._run.layout:
                raise ValueError(f"{where} is {layout}, not {self._run.layout} as at open")
            a = page.asarray()
        if page.axes == "YXS":
            a = np.moveaxis(a, -1, 0)
        if self._channel is not None:
            a = a[self._channel]
        a = np.ascontiguousarray(a, self.dtype)
        if a.shape != self._frame_shape:
            raise ValueError(f"{where} decodes to shape {a.shape}, {self._frame_shape} expected")
        self._last = (i, a)
        return a

    def read(self, region: Region) -> np.ndarray:
        box = tuple(region.get(axis, slice(None)) for axis in self._frame_axes)
        t = region.get("t", slice(None))
        if not isinstance(t, slice):        # what the harness asks: one frame a read
            return self._frame(range(self.shape[0])[t])[box].copy()     # IndexError out of range, like numpy
        frames = [self._frame(i)[box] for i in range(self.shape[0])[t]]
        if not frames:
            return np.empty((0,) + np.broadcast_to(np.False_, self._frame_shape)[box].shape, self.dtype)
        return np.stack(frames)


def _expression(params: dict, name: str) -> re.Pattern | None:
    """The regular expression param of that name, compiled and checked; None when it is not set."""
    value = params.get(name)
    if value is None:
        return None
    if not (isinstance(value, str) and value):
        raise ValueError(f"params.{name} must be a regular expression over the member names, got {value!r}")
    try:
        expression = re.compile(value)
    except re.error as e:
        raise ValueError(f"params.{name} {_q(value)} is not a regular expression: {e}") from None
    if expression.groups > 1:
        raise ValueError(f"params.{name} {_q(value)} has {expression.groups} groups; the frame number is what its "
                         "one group matches (the whole match without a group), write the others as (?:...)")
    return expression


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    members, frames, channel = params.get("members"), params.get("frames"), params.get("channel")
    calibration, number = params.get("calibration"), _expression(params, "number")
    if members is not None and not (isinstance(members, str) and members):
        raise ValueError(f"params.members must be a glob over the zip's member names, got {members!r}")
    if frames is not None and not (isinstance(frames, list) and len(frames) == 2 and all(map(_whole, frames))
                                   and 0 <= frames[0] <= frames[1]):
        raise ValueError("params.frames must be [first, last], the frame numbers of the first and last frame of "
                         f"one run, got {frames!r}")
    if channel is not None and not (_whole(channel) and channel >= 0):
        raise ValueError(f"params.channel must be the 0-based index of one sample of a page, got {channel!r}")
    if calibration is not None and not (isinstance(calibration, str) and calibration):
        raise ValueError(f"params.calibration must be the member name of a calibration table, got {calibration!r}")

    url, archive = _open_zip(io, src.urls)
    files = [n for n in dict.fromkeys(archive.namelist()) if _is_file(n)]
    chosen = [] if members is None else [n for n in files if fnmatchcase(n, members)] \
        if any(ch in members for ch in GLOB_CHARS) else [n for n in files if n == members]
    if not chosen:
        what = "is needed: a glob over the member names that chooses the frames of one series" if members is None \
            else f"{_q(members)} matches no member"
        raise ValueError(f"params.members {what}; {_offer(files)}")

    # every chosen member's TIFF header, so that the runs are known before any read; no pixels are decoded
    series = []
    for k, name in _numbered(chosen, number):
        where = f"{url} member {_q(name)} (frame {k})"
        with _tiff(archive, name, where) as tif:
            series.append((k, name, _page(tif, where)[1]))
    runs = _runs(series)
    offered = "; ".join(map(str, runs[:SHOWN])) + (f"; and {len(runs) - SHOWN} more" if len(runs) > SHOWN else "")
    run = next((r for r in runs if frames == [r.numbers[0], r.numbers[-1]]), None)
    if run is None:
        what = "is needed: [first, last] of the run this array presents" if frames is None \
            else f"{frames} is not the first and last frame number of one run"
        raise ValueError(f"params.frames {what}. The {len(series)} files {_q(members)} chooses are {len(runs)} "
                         f"run{'s' * (len(runs) != 1)} of consecutive frame numbers and one frame layout, each one "
                         f"t array, as [first, last]: {offered}")
    if channel is not None and not channel < run.layout.samples:
        raise ValueError(f"params.channel {channel}: the frames are {run.layout}; " + (
            f"their samples are {list(range(run.layout.samples))} in file order (0, 1, 2 = red, green, blue for "
            "RGB)" if run.layout.samples else "a grey page has no samples to choose from, leave channel out"))
    voxel_size_nm = None if calibration is None else _voxel_size(archive, calibration, run)
    return _Series(url, archive, run, channel, voxel_size_nm)
