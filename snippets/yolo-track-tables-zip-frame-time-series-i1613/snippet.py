"""The box tables of a video kept as one image file per frame in a zip, as ONE label array with a t axis (tyx,
uint16) on the grid of the frames: a YOLO text file per frame, one row per box, with or without a track id.

A row is `<track id> <class> <x_center> <y_center> <width> <height>` (six cells, as
`ckz3v9nzv00033867jsekqdcl 0 0.27578125 0.4125 0.0265625 0.0375`) or the same without the track id (five cells);
the four numbers are fractions of the frame's width and height. The track id is a string that one object keeps
in every frame it is seen in. Every box is filled:

- `boxes: instance` with one whole number per track id string, the same in every frame of the video, so an id
  follows its object through t. The numbers are 1, 2, ... in the order the track ids first appear (frames in t
  order, rows in file order). It needs tables with track ids.
- `boxes: semantic` with the class id + 1, from tables of either kind.

The one url names the zip. `params.frames` is a pattern over its member names for the frame images of ONE video
(the files its raw is read from) and `params.tables` one for that video's tables. Nothing in a frame's file or
in a table says when it was taken; the order is the number in the file name, the last run of digits of the name
before its extension (`11_frame_102.jpg` is 102, `11_frame_102_with_ftid.txt` is 102), compared as a number,
never the names as text or the zip's member order. Frame i of the array is the frame image with the i-th lowest
number, as its raw reader orders them, and its plane is painted from the table of the same number. A table is
named as its frame is, with at most a suffix after the number (`_with_ftid`). A table whose number no frame has
is refused; a frame without a table is an all-0 plane, and `params.frames_without_table` says how many there
are, so a table that went missing is not passed over.

`open_array` reads the zip's directory, every matched table (in a few long reads: the tables of a video lie
together in the zip) and the first frame's file for its height and width (the header only; no pixel is
decoded). `read` paints the boxes of the frame it is asked for and fetches nothing.
"""
from __future__ import annotations

import math
import re
import zlib
from collections import Counter
from fnmatch import fnmatchcase
from io import BufferedReader, RawIOBase
from typing import BinaryIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
SHOWN = 12              # names, rows, runs or patterns an error writes out before it counts the rest
SAID = 80               # characters shown of a line that is not a row
ID_MAX = 65535          # the array is uint16
SNAP = 0.005            # pixels: an edge this near a pixel boundary is on it (a fraction written rounded)
BUFFER = 1 << 16        # the buffer a remote zip's directory is read through
BLOCK = 1 << 20         # io.open keeps a remote file in blocks of this size
LONG = 32 * BLOCK       # the longest single read of members that lie together
SLACK = 1024            # bytes allowed for a local header's extra field, which the directory does not give
LAST_NUMBER = re.compile(r"\d+(?=\D*$)")                            # the last run of digits
FRACTION = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")
PNG = b"\x89PNG\r\n\x1a\n"
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}

Row = tuple[str | None, int, float, float, float, float]    # track id, class id, x_center, y_center, width, height


def _cut(items: list[str], shown: int = SHOWN) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items)} in all)" if len(items) > shown else "")


def _runs(numbers: list[int]) -> str:
    """Sorted numbers as runs: 823..972, 1084..1107."""
    runs: list[list[int]] = []
    for n in numbers:
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return _cut([str(a) if a == b else f"{a}..{b}" for a, b in runs])


def _open_zip(url: str, io: IO) -> tuple[ZipFile, BinaryIO]:
    """(the zip at `url`, the file it is read through): by range where the host serves ranges, else staged
    whole."""
    try:
        try:
            fh = io.open(url)
            if isinstance(fh, RawIOBase):
                fh = BufferedReader(fh, BUFFER)
            return ZipFile(fh), fh
        except NeedsFetch:      # raised by the open or by the first read
            fh = open(io.fetch(url), "rb")
            return ZipFile(fh), fh
    except BadZipFile:
        raise ValueError(f"{url} is not a zip file; the url names the zip that holds the frames and their box "
                         "tables, and params.frames and params.tables the members inside it") from None


def _inflate(raw: bytes, info: ZipInfo) -> bytes:
    """A member's bytes from those the zip stores for it, checked against the directory's size and CRC."""
    try:
        data = zlib.decompress(raw, -15) if info.compress_type == ZIP_DEFLATED else raw
    except zlib.error as e:
        raise ValueError(f"{info.filename}: its deflated bytes do not inflate ({e})") from None
    if len(data) != info.file_size or zlib.crc32(data) != info.CRC:
        raise ValueError(f"{info.filename}: {len(data)} bytes that do not have the size ({info.file_size}) and "
                         "CRC the zip's directory gives")
    return data


def _members(fh: BinaryIO, infos: list[ZipInfo]) -> list[bytes]:
    """The members' bytes, in the order given. Members that lie together in the zip are taken in one read (the
    tables of a video are a run of small members, so a video costs a few requests, not one per table); two
    members further apart than a block are separate reads, so nothing is fetched for the gap."""
    for info in infos:
        if info.flag_bits & 1 or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
            raise ValueError(f"{info.filename}: " + ("an encrypted zip member" if info.flag_bits & 1 else
                                                    f"a zip member of compression method {info.compress_type}")
                             + "; this snippet reads stored and deflated members")
    size = fh.seek(0, 2)
    out: dict[str, bytes] = {}
    run: list[ZipInfo] = []

    def end(info: ZipInfo) -> int:      # where the member ends at the latest: its local header has an extra field
        return min(size, info.header_offset + 30 + len(info.filename.encode()) + SLACK + info.compress_size)

    def take() -> None:
        start = run[0].header_offset
        fh.seek(start)
        buf = fh.read(max(end(info) for info in run) - start)
        for info in run:
            at = info.header_offset - start
            head = buf[at:at + 30]
            if len(head) != 30 or head[:4] != b"PK\x03\x04":
                raise ValueError(f"{info.filename}: no local file header at byte {info.header_offset} of the zip")
            at += 30 + int.from_bytes(head[26:28], "little") + int.from_bytes(head[28:30], "little")
            raw = buf[at:at + info.compress_size]
            if len(raw) != info.compress_size:      # an extra field longer than SLACK
                fh.seek(start + at)
                raw = fh.read(info.compress_size)
            out[info.filename] = _inflate(raw, info)

    for info in sorted(infos, key=lambda info: info.header_offset):
        if run and (info.header_offset > end(run[-1]) + BLOCK or end(info) - run[0].header_offset > LONG):
            take()
            run = []
        run.append(info)
    if run:
        take()
    return [out[info.filename] for info in infos]


def _offers(names: list[str]) -> str:
    """What the zip holds, as patterns a binding can use: one per folder and extension. Folders that differ only
    in a folder name that is a number (a folder per video) are one entry, that name written `#`, with how many
    folders and files it stands for and one of them."""
    groups: dict[str, list[str]] = {}
    files: Counter[str] = Counter()
    for name in names:
        if name.endswith("/"):
            continue
        folder, slash, base = name.rpartition("/")
        ext = base.rpartition(".")[2] if "." in base[1:] else ""
        pattern = f"{folder}{slash}*" + (f".{ext}" if ext else "")
        files[pattern] += 1
    for pattern in sorted(files):
        groups.setdefault(re.sub(r"(?<![^/])\d+(?=/)", "#", pattern), []).append(pattern)
    return _cut([f"'{of[0]}' ({files[of[0]]})" if len(of) == 1 else
                 f"'{shape}' ({sum(files[p] for p in of)} in {len(of)} folders, # a number; e.g. '{of[0]}' "
                 f"has {files[of[0]]})" for shape, of in sorted(groups.items())], 40) or "no file"


def _match(names: list[str], pattern: object, param: str, what: str, url: str) -> list[str]:
    """The members `pattern` matches. A missing pattern and one that matches nothing raise with what the zip
    holds."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"params.{param} is required: an fnmatch pattern over the zip's member names for {what}, "
                         f"got {pattern!r}. {url} holds: {_offers(names)}")
    found = sorted(n for n in names if not n.endswith("/") and fnmatchcase(n, pattern))
    if not found:
        raise ValueError(f"params.{param} {pattern!r} matches no member of {url}, which holds: {_offers(names)}")
    return found


def _numbered(members: list[str], param: str) -> tuple[dict[int, str], str]:
    """(member by its number, what the members are called apart from it: the file name without folder and
    extension, its number written `#`). The number is the last run of digits of the file name before its
    extension. The members must be named alike apart from it and give no number twice."""
    shapes: dict[str, list[str]] = {}
    stems: dict[str, str] = {}
    by_number: dict[int, list[str]] = {}
    without: list[str] = []
    for name in members:
        folder, slash, base = name.rpartition("/")
        stem, dot, ext = base.rpartition(".")
        if not stem:                                    # no extension, or a name that starts with its only dot
            stem, dot, ext = base, "", ""
        found = LAST_NUMBER.search(stem)
        if found is None:
            without.append(name)
            continue
        shape = f"{stem[:found.start()]}#{stem[found.end():]}"
        shapes.setdefault(f"{folder}{slash}{shape}{dot}{ext}", []).append(name)
        stems[f"{folder}{slash}{shape}{dot}{ext}"] = shape
        by_number.setdefault(int(found[0]), []).append(name)
    if without:
        raise ValueError(f"params.{param}: {len(without)} of the {len(members)} members it matches have no digit "
                         f"in their file name, so no place in the order of the frames: {_cut(without)}. A "
                         "pattern that leaves them out reads the others")
    if len(shapes) > 1:
        raise ValueError(f"params.{param}: the {len(members)} members it matches are named in {len(shapes)} ways "
                         "apart from their number ("
                         + _cut([f"'{shape}' x{len(of)}" for shape, of in sorted(shapes.items())])
                         + "): the files of one video are named alike. A pattern for one of them reads that video")
    if twice := [f"{n} ({' and '.join(of)})" for n, of in sorted(by_number.items()) if len(of) > 1]:
        raise ValueError(f"params.{param}: {len(twice)} numbers are the number of several members "
                         f"({_cut(twice)}): the names do not give one file per frame")
    return {n: of[0] for n, of in by_number.items()}, next(iter(stems.values()))


def _frame_size(data: bytes, name: str) -> tuple[int, int]:
    """(height, width) of a frame's file, a JPEG or a PNG by its first bytes, from its header; nothing is
    decoded."""
    if data[:8] == PNG:
        if len(data) < 24 or data[12:16] != b"IHDR":
            raise ValueError(f"{name}: a PNG without an IHDR chunk after its signature")
        width, height = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    elif data[:2] == b"\xff\xd8":
        pos, height, width = 2, 0, 0
        while pos + 4 <= len(data) and data[pos] == 0xFF:
            marker = data[pos + 1]
            if marker == 0xFF:                              # a fill byte before the marker
                pos += 1
                continue
            if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:    # markers without a length
                pos += 2
                continue
            if marker in SOF and pos + 9 <= len(data):
                height = int.from_bytes(data[pos + 5:pos + 7], "big")
                width = int.from_bytes(data[pos + 7:pos + 9], "big")
                break
            if marker in SOF or marker == 0xDA:             # a cut frame header, or a scan before any frame header
                break
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    else:
        raise ValueError(f"{name}, the first of the members params.frames matches, is neither a JPEG nor a PNG "
                         f"(starts {data[:8]!r}): params.frames names the frame images of the video, the files "
                         "its raw is read from")
    if not height or not width:
        raise ValueError(f"{name}: no height and width in its header")
    return height, width


def _rows(data: bytes, name: str) -> list[Row]:
    """The rows of a table, in file order ([] for a file without boxes)."""
    try:
        text = data.removeprefix(b"\xef\xbb\xbf").decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{name} is not text (starts {data[:16]!r}): params.tables names the box tables, a text "
                         "file per frame") from None
    rows: list[Row] = []
    for n, line in enumerate(text.splitlines(), 1):
        cells = line.split()
        if not cells:
            continue
        numbers = cells[-4:]
        if (len(cells) not in (5, 6) or not re.fullmatch(r"\d+", cells[-5])
                or not all(FRACTION.fullmatch(cell) for cell in numbers)):
            raise ValueError(f"{name} line {n}: {line[:SAID]!r} is not a box row, '<class> <x_center> <y_center> "
                             "<width> <height>' with or without a track id before it: five or six cells set "
                             "apart by spaces, the class a whole number and the last four numbers")
        xc, yc, w, h = (float(cell) for cell in numbers)
        if not all(math.isfinite(v) for v in (xc, yc, w, h)) or w < 0 or h < 0:
            raise ValueError(f"{name} line {n}: {line[:SAID]!r} is not a box: its numbers must be finite and its "
                             "width and height not negative")
        rows.append((cells[0] if len(cells) == 6 else None, int(cells[-5]), xc, yc, w, h))
    return rows


def _classes_used(tables: list[list[Row]]) -> str:
    rows: Counter[int] = Counter(row[1] for table in tables for row in table)
    return ", ".join(f"id {cls}: {rows[cls]} rows" for cls in sorted(rows)) or "none (every table is empty)"


class _Boxes:
    """The boxes of every frame, axes tyx. `tracks` are the track id strings in id order (id i + 1 is
    `tracks[i]`), `numbers` the frames' numbers in t order."""
    voxel_size_nm = None        # a box table has none
    access = "chunk"            # the tables are held from open: a read fetches nothing and costs its box

    def __init__(self, planes: list[np.ndarray], yx: tuple[int, int], numbers: list[int], tracks: list[str]):
        self._planes = planes   # per frame: rows of (x0, y0, x1, y1, value), in the order they are painted
        self.numbers, self.tracks = numbers, tracks
        self.axes = "tyx"
        self.shape = (len(planes),) + yx
        self.dtype = np.dtype("uint16")

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region {sorted(region)} names axes the array ({self.axes}) does not have")
        frames = self.shape[0]
        t = region.get("t", 0 if frames == 1 else None)
        if isinstance(t, bool) or not isinstance(t, (int, np.integer)):
            raise ValueError(f"a read is of one frame: region['t'] must be an index 0..{frames - 1}, got {t!r}")
        plane = np.zeros(self.shape[1:], self.dtype)
        for x0, y0, x1, y1, value in self._planes[range(frames)[int(t)]]:   # IndexError when out of range, as numpy
            plane[y0:y1, x0:x1] = value
        return np.array(plane[tuple(region.get(axis, slice(None)) for axis in "yx")])


def open_array(src: Source, io: IO) -> Array:
    params = src.params or {}
    if len(src.urls) != 1 or "::" in src.urls[0].partition("://")[2]:
        raise ValueError(f"the binding gives {len(src.urls)} url(s), {_cut(list(src.urls))}: this snippet takes "
                         "one, the zip that holds the frames and the tables, and params.frames and params.tables "
                         "name the members inside it")
    url = src.urls[0]
    zf, fh = _open_zip(url, io)
    names = zf.namelist()
    frames, frame_shape = _numbered(_match(names, params.get("frames"), "frames",
                                           "the frame images of one video (the files its raw is read from)", url),
                                    "frames")
    tables, table_shape = _numbered(_match(names, params.get("tables"), "tables",
                                           "the box tables of that video, one text file per frame", url), "tables")
    if both := sorted(set(frames.values()) & set(tables.values())):
        raise ValueError(f"params.frames and params.tables both match {_cut(both)}; a frame is not a box table")
    if not table_shape.startswith(frame_shape):
        raise ValueError(f"the tables are named '{table_shape}' and the frames '{frame_shape}' (file names without "
                         "folder and extension, # the number): a table is named as its frame is, with at most a "
                         "suffix after the number, so these are not the tables of these frames. params.frames "
                         f"{params.get('frames')!r} matches {len(frames)} members (e.g. {min(frames.values())}) "
                         f"and params.tables {params.get('tables')!r} {len(tables)} (e.g. {min(tables.values())}); "
                         f"{url} holds: {_offers(names)}")
    numbers = sorted(frames)
    if lone := sorted(set(tables) - set(frames)):
        raise ValueError(f"{len(lone)} of the {len(tables)} tables have a number that none of the {len(frames)} "
                         f"frames has: {_runs(lone)} (e.g. {tables[lone[0]]}); the frames are numbered "
                         f"{_runs(numbers)}. A table belongs to the frame of its number, so these have none")

    present = [n for n in numbers if n in tables]
    read = dict(zip(present, _members(fh, [zf.getinfo(tables[n]) for n in present])))
    rows = {n: _rows(data, tables[n]) for n, data in read.items()}
    kinds = Counter("with" if row[0] is not None else "without" for table in rows.values() for row in table)
    if len(kinds) > 1:
        raise ValueError(f"the {len(rows)} tables hold {kinds['with']} rows with a track id (six cells) and "
                         f"{kinds['without']} without (five cells): the tables of one array are of one kind")
    tracked = "with" in kinds
    total = sum(kinds.values())
    tracks: dict[str, int] = {}
    for n in present:
        for row in rows[n]:
            if row[0] is not None:
                tracks.setdefault(row[0], len(tracks) + 1)
    used = max((row[1] for table in rows.values() for row in table), default=-1)
    holds = (f"The {len(rows)} tables hold {total} rows "
             + (f"with a track id, {len(tracks)} different ones" if tracked else "without a track id")
             + f", of the classes {_classes_used(list(rows.values()))}")

    problems: list[str] = []
    mode, classes = params.get("boxes"), params.get("classes")
    if mode not in BOX_MODES:
        problems.append(f"params.boxes must say what fills a box, got {mode!r}: 'instance', one number per track "
                        "id, the same in every frame (it needs tables with track ids), or 'semantic', the class "
                        "id + 1")
    elif mode == "instance" and total and not tracked:
        problems.append("params.boxes is 'instance', but the rows of these tables have no track id (five cells, "
                        "'<class> <x_center> <y_center> <width> <height>'): nothing says which box of one frame "
                        "is which box of the next, so no id can follow an object through t. 'semantic' reads "
                        "them; tables with a track id before the class are read as 'instance'")
    if classes is not None and not (isinstance(classes, list) and classes
                                    and all(isinstance(c, str) and c for c in classes)
                                    and len(set(classes)) == len(classes)):
        problems.append(f"params.classes must be the class names as a list of distinct names in class id order, "
                        f"the first is id 0, got {classes!r}")
    elif (classes is None and mode == "semantic") or (classes is not None and used >= len(classes)):
        problems.append("params.classes must name every class id of the tables, in id order, the first is id 0 "
                        f"(the tables hold ids only; the names are the record's), got {classes!r}")
    bare = [n for n in numbers if n not in tables]
    wanted = params.get("frames_without_table")
    if wanted is not None and (isinstance(wanted, bool) or not isinstance(wanted, int) or wanted < 0):
        problems.append(f"params.frames_without_table must be a whole number, got {wanted!r}")
    elif len(bare) != (wanted or 0):
        problems.append(f"params.frames_without_table is {wanted!r}, but {len(bare)} of the {len(frames)} frames "
                        f"have no table of their number among the {len(tables)} tables"
                        + (f": the frames numbered {_runs(bare)}" if bare else "") + ". Such a frame is an all-0 "
                        f"plane. Set params.frames_without_table to {len(bare)} to say so"
                        + ("" if bare else " (or drop it)"))
    if problems:
        raise ValueError(" | ".join(problems) + f" | {holds}. params.frames {params.get('frames')!r} matches "
                         f"{len(frames)} members numbered {_runs(numbers)} and params.tables "
                         f"{params.get('tables')!r} {len(tables)}")
    if mode == "instance" and len(tracks) > ID_MAX:
        raise ValueError(f"the tables hold {len(tracks)} track ids, more than the {ID_MAX} a uint16 label has")

    first = frames[numbers[0]]
    ny, nx = _frame_size(_members(fh, [zf.getinfo(first)])[0], first)
    planes: list[np.ndarray] = []
    twice: list[str] = []
    off: list[str] = []
    for n in numbers:
        boxes: list[tuple[int, int, int, int, int]] = []
        seen: set[str] = set()
        for i, (track, cls, xc, yc, w, h) in enumerate(rows.get(n, []), 1):
            # a box covers every pixel it touches: its edges are moved outwards to pixel boundaries
            x0, y0 = math.floor((xc - w / 2) * nx + SNAP), math.floor((yc - h / 2) * ny + SNAP)
            x1, y1 = math.ceil((xc + w / 2) * nx - SNAP), math.ceil((yc + h / 2) * ny - SNAP)
            if x0 >= x1 or y0 >= y1 or x1 <= 0 or y1 <= 0 or x0 >= nx or y0 >= ny:
                off.append(f"{tables[n]} row {i} (class {cls}, x_center {xc}, y_center {yc}, width {w}, height "
                           f"{h}: x {x0}..{x1}, y {y0}..{y1})")
                continue
            if track is not None and mode == "instance":
                if track in seen:
                    twice.append(f"{tables[n]} row {i} ({track})")
                seen.add(track)
            boxes.append((max(x0, 0), max(y0, 0), min(x1, nx), min(y1, ny),
                          tracks[track] if mode == "instance" and track is not None else cls + 1))
        # where boxes overlap the smaller one is on top, so a box inside a larger one stays visible
        boxes.sort(key=lambda box: (-(box[2] - box[0]) * (box[3] - box[1]), box[4]))
        planes.append(np.array(boxes, np.int32).reshape(-1, 5))
    if off:
        raise ValueError(f"{len(off)} of the {total} rows are boxes that cover no pixel of the frame ({nx} wide "
                         f"and {ny} high, as {first} is): without area, or wholly outside it: {_cut(off)}. This "
                         "snippet has no rule for such a row")
    if twice:
        raise ValueError(f"{len(twice)} rows repeat a track id of an earlier row of their table: {_cut(twice)}. A "
                         "track id is one object in a frame, and this snippet has no rule for two boxes of one")
    return _Boxes(planes, (ny, nx), numbers, list(tracks))
