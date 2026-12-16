"""Square windows of microscope frames, one per row of a CSV table, read from the PNG members of a zip: the
windows as a deposit stored them (`files: crops`), or cut from 1-bit masks that cover the whole frame
(`files: frames`). One window per z plane (zyx), in the order of the rows' file names.

The table has one row per frame: its file name (`location_in_bucket`), the frame's height and width in pixels
(`h`, `w`) and the bounding box of the object in it as fractions of the width and height (`xmin`, `xmax`, `ymin`,
`ymax`). The window of a row is centred on the box and has a side of 2 * floor(fraction * min(h, w)) pixels:

    half = floor(fraction * min(h, w))
    cy   = floor((ymin + ymax) / 2 * h)        cx = floor((xmin + xmax) / 2 * w)
    rows   cy - half .. cy + half - 1          columns cx - half .. cx + half - 1

A window that leaves the frame keeps its size, and is 0 outside the frame. That is how the deposit's crops are
(measured on its files, README), so a crop and the window cut from the mask of the same name lie pixel on pixel.

`open_array` reads the table and the zip's directory, and for crops the header of the first file (the dtype); no
other file. `read` fetches the member of each plane it is asked for, one request per file.
"""
import csv
import math
from collections import Counter
from io import StringIO
from typing import NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "png-zip-csv-bbox-windows-krokicki-497"
SIGNATURE = b"\x89PNG\r\n\x1a\n"
HEADER = 33                     # signature (8) + IHDR chunk (4 length, 4 type, 13 data, 4 crc)
COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey + alpha", 6: "RGBA"}
COLUMNS = ("location_in_bucket", "h", "w", "xmin", "xmax", "ymin", "ymax")
FORMS = ("crops", "frames")
OFFERED = 40                    # lines (folders, sizes, column names) an error lists before it only counts the rest


class _Row(NamedTuple):
    """One table row: its file name, its frame, and its window, rows [top, top + side) and columns
    [left, left + side) of the frame (which it may leave)."""
    name: str
    height: int
    width: int
    top: int
    left: int
    side: int


def _number(cell: str, column: str, line: int) -> float:
    try:
        value = float(cell)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise ValueError(f"the table's line {line} has {cell!r} in column {column!r}, which is no number")
    return value


def _rows(text: str, url: str, fraction: float) -> list[_Row]:
    """The table's rows with their windows, in the order of their file names."""
    reader = csv.reader(StringIO(text, newline=""))
    header = [c.strip() for c in next(reader, [])]
    missing = [c for c in COLUMNS if c not in header]
    if missing:
        shown = ", ".join(header[:OFFERED]) + (f", ... ({len(header)} columns)" if len(header) > OFFERED else "")
        raise ValueError(f"{url} has no column {', '.join(missing)}. This snippet reads a table with the columns "
                         f"{', '.join(COLUMNS)} (a file name, the frame's height and width, and the object's box as "
                         f"fractions of the width and height); this table's columns are: {shown or '(none)'}")
    at = {c: header.index(c) for c in COLUMNS}
    rows: list[_Row] = []
    for cells in reader:
        line = reader.line_num
        if not any(c.strip() for c in cells):
            continue
        if len(cells) < len(header):
            raise ValueError(f"{url}: line {line} has {len(cells)} cells, the header has {len(header)}")
        name = cells[at["location_in_bucket"]].strip()
        if not name or "/" in name or "\\" in name:
            raise ValueError(f"{url}: line {line} has {name!r} in column 'location_in_bucket', which is no file name")
        h, w, xmin, xmax, ymin, ymax = (_number(cells[at[c]], c, line) for c in COLUMNS[1:])
        if not (h.is_integer() and w.is_integer() and h > 0 and w > 0):
            raise ValueError(f"{url}: line {line} ({name}) gives the frame as h {h:g}, w {w:g}: no size in pixels")
        height, width = int(h), int(w)
        half = int(fraction * min(height, width))
        cy, cx = math.floor((ymin + ymax) / 2 * height), math.floor((xmin + xmax) / 2 * width)
        if half < 1:
            raise ValueError(f"params.fraction {fraction} of the {height} x {width} frame of line {line} ({name}) "
                             "is less than a pixel")
        if not (0 <= cy < height and 0 <= cx < width):
            raise ValueError(f"{url}: line {line} ({name}) has a box (xmin {xmin:g}, xmax {xmax:g}, ymin {ymin:g}, "
                             f"ymax {ymax:g}) whose centre is outside the frame; the boxes are read as fractions "
                             "of the frame's width and height, 0 to 1")
        rows.append(_Row(name, height, width, cy - half, cx - half, 2 * half))
    if not rows:
        raise ValueError(f"{url} has a header and no rows")
    repeated = [n for n, k in Counter(r.name for r in rows).items() if k > 1]
    if repeated:
        raise ValueError(f"{url} names {len(repeated)} files in more than one row (first: {sorted(repeated)[0]}); "
                         "a file is one plane")
    return sorted(rows, key=lambda r: r.name)


def _sizes(rows: list[_Row]) -> str:
    """The window sizes of the rows, for an error: each as the `size` and `count` that bind it, most rows first."""
    groups: dict[int, list[_Row]] = {}
    for r in rows:
        groups.setdefault(r.side, []).append(r)
    lines = []
    for side, g in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        frames = Counter(f"{r.height} x {r.width}" for r in g)
        lines.append(f"  size: [{side}, {side}], count: {len(g)}   (frames of "
                     f"{', '.join(sorted(frames, key=lambda f: -frames[f])[:4])}; first: {g[0].name})")
    more = [f"  ... and {len(lines) - OFFERED} more sizes"] if len(lines) > OFFERED else []
    return "\n".join(lines[:OFFERED] + more)


def _folders(members: list[str], wanted: set[str]) -> str:
    """The folders of a zip, for an error: each with its number of files, how many of the table's file names it
    holds, and its first file."""
    count: Counter[str] = Counter()
    held: Counter[str] = Counter()
    first: dict[str, str] = {}
    for m in sorted(members):
        folder, _, base = m.rpartition("/")
        count[folder] += 1
        held[folder] += base in wanted
        first.setdefault(folder, base)
    top = "'' (the top of the zip)"
    lines = [f"  {folder or top}   ({count[folder]} files, {held[folder]} of the table's {len(wanted)} file names; "
             f"first: {first[folder]})" for folder in sorted(count, key=lambda f: (-held[f], f))]
    more = [f"  ... and {len(lines) - OFFERED} more folders"] if len(lines) > OFFERED else []
    return "\n".join(lines[:OFFERED] + more)


def _header(data: bytes, name: str) -> tuple[int, int, int, int]:
    """(height, width, bit depth, colour type) from a PNG's IHDR chunk."""
    head = data[:HEADER]
    if len(head) < HEADER or head[:8] != SIGNATURE or head[12:16] != b"IHDR":
        raise ValueError(f"{name} is not a PNG file (starts {head[:8]!r})")
    return (int.from_bytes(head[20:24], "big"), int.from_bytes(head[16:20], "big"), head[24], head[25])


def _kind(depth: int, colour: int) -> str:
    return f"{depth}-bit {COLOURS.get(colour, f'colour type {colour}')}"


class _Windows:
    """One window per z plane: the stored crops, or windows cut from 1-bit masks of the whole frame."""

    axes = "zyx"                # z is there for one row too: a stack of separate images, not depth
    voxel_size_nm = None        # neither the table nor the PNGs state a pixel size
    access = "plane"            # one file per plane: any y/x region costs fetching and decoding that whole PNG

    def __init__(self, io: IO, zip_url: str, folder: str, rows: list[_Row], form: str, depth: int):
        self._io, self._zip, self._folder, self._rows, self._form, self._depth = io, zip_url, folder, rows, form, depth
        self._side = rows[0].side
        self.shape = (len(rows), self._side, self._side)
        self.dtype = np.dtype(np.uint16 if depth == 16 else np.uint8)
        self._last: tuple[int, np.ndarray] | None = None        # the last plane returned: its crops share one decode

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z, y, x = (region.get(k, slice(None)) for k in "zyx")
        if not isinstance(z, slice):
            return self._plane(range(len(self._rows))[z])[y, x].copy()      # IndexError like numpy
        planes = [self._plane(k)[y, x] for k in range(len(self._rows))[z]]
        if planes:
            return np.stack(planes)
        blank = np.empty(self.shape[1:], self.dtype)[y, x]                  # an empty z range, as numpy
        return np.empty((0, *blank.shape), self.dtype)

    def url(self, k: int) -> str:
        return f"{self._zip}::{self._folder}{self._rows[k].name}"

    def _plane(self, k: int) -> np.ndarray:
        """The window of row k, (side, side)."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        row, name = self._rows[k], self.url(k)
        data = self._io.fetch(name).read_bytes()        # the member whole: one request; io checks its CRC
        height, width, depth, colour = _header(data, name)
        stored = (height, width)
        if self._form == "crops":
            if colour != 0 or depth != self._depth:
                raise ValueError(f"{name} is a {_kind(depth, colour)} PNG; the array's first file is "
                                 f"{self._depth}-bit grey, and an array has one dtype")
            if stored != (row.side, row.side):
                raise ValueError(f"{name} is {height} x {width} (height x width), and the window of its row is "
                                 f"{row.side} x {row.side}: 2 * floor(params.fraction * min(h, w)) of its "
                                 f"{row.height} x {row.width} frame. The file is not the window this snippet "
                                 "computes, so no mask window would pair with it; check params.fraction against "
                                 "how the crops were made")
        else:
            if colour != 0 or depth != 1:
                raise ValueError(f"{name} is a {_kind(depth, colour)} PNG; files: frames reads 1-bit grey masks "
                                 "(0 background, 1 object) and cuts each row's window from them. For the stored "
                                 "windows of an image set files: crops")
            if stored != (row.height, row.width):
                raise ValueError(f"{name} is {height} x {width} (height x width), and the table gives its frame "
                                 f"as h {row.height}, w {row.width}: the file does not cover the frame the box is "
                                 "a fraction of, so its window cannot be placed")
        a = np.asarray(imagecodecs.png_decode(data))
        if a.shape != stored or a.dtype != (np.uint8 if depth < 16 else np.uint16):
            raise ValueError(f"{name}: decoded as {a.dtype} {a.shape}, its header says {_kind(depth, colour)} "
                             f"{stored}; a tRNS chunk (transparency the decoder turns into an alpha sample) does "
                             "that, and this snippet does not read such a file")
        if self._form == "frames":
            a = _cut(_bits(a, name), row)
        self._last = (k, a)
        return a


def _bits(a: np.ndarray, name: str) -> np.ndarray:
    """A decoded 1-bit PNG as its stored 0 and 1: libpng stretches them to 0 and 255."""
    if int(a.max(initial=0)) <= 1:
        return a
    if np.any((a != 0) & (a != 255)):
        raise ValueError(f"{name}: a 1-bit PNG decoded to values other than 0 and 255, so the stored 0 and 1 "
                         "cannot be recovered")
    return a // 255


def _cut(frame: np.ndarray, row: _Row) -> np.ndarray:
    """The row's window of its frame; 0 where the window leaves the frame."""
    out = np.zeros((row.side, row.side), frame.dtype)
    top, bottom = max(row.top, 0), min(row.top + row.side, row.height)
    left, right = max(row.left, 0), min(row.left + row.side, row.width)
    out[top - row.top:bottom - row.top, left - row.left:right - row.left] = frame[top:bottom, left:right]
    return out


def _is_member(url: str) -> bool:
    return "::" in url[max(url.find("/", url.find("://") + 3), 0):]


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    form, folder, fraction, size, count = (p.get(k) for k in ("files", "folder", "fraction", "size", "count"))
    if form not in FORMS:
        raise ValueError(f"params.files must say what the PNGs of the zip are, got {form!r}: 'crops', the windows "
                         "themselves as the deposit stored them (each file is its row's window, read as stored), "
                         "or 'frames', 1-bit masks that cover the whole frame of h x w pixels (the row's window is "
                         "cut from each)")
    if isinstance(fraction, bool) or not isinstance(fraction, (int, float)) or not 0 < fraction <= 0.5:
        raise ValueError("params.fraction must be the half side of a window as a fraction of the frame's shorter "
                         f"side, over 0 and at most 0.5, got {fraction!r}: 0.2 for crops of 0.4 x min(h, w) "
                         "(a deposit's images_labeled_cropped_0.2), the same for the raw and its label")
    if size is not None and not (isinstance(size, list) and len(size) == 2
                                 and all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in size)):
        raise ValueError(f"params.size must be [height, width] of the windows the array holds, got {size!r}")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be the number of z planes, got {count!r}")
    if folder is not None and not isinstance(folder, str):
        raise ValueError(f"params.folder must be the folder of the PNGs inside the zip, got {folder!r}")
    urls = list(src.urls)
    if len(urls) != 2 or any(_is_member(u) for u in urls) or urls[0].lower().endswith((".csv", ".tsv", ".txt")):
        raise ValueError(f"{NAME} takes two urls, in this order: the zip of the PNGs (the zip itself, no '::'; its "
                         f"folder goes in params.folder) and the CSV table of the frames and boxes; got {urls}")
    zip_url, table_url = urls
    try:
        text = io.fetch(table_url).read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{table_url} is not a text table (UTF-8): {e}") from None
    rows = _rows(text, table_url, float(fraction))
    wanted = {r.name for r in rows}
    members = [m for m in io.list(zip_url) if not m.endswith("/")]
    offers = f"The folders of {zip_url}:\n{_folders(members, wanted)}"
    if folder is None:
        raise ValueError("params.folder is needed: the folder inside the zip whose files have the names of the "
                         f"table's column 'location_in_bucket' ('' for the top of the zip). {offers}")
    folder = folder.strip("/")
    prefix = folder + "/" if folder else ""
    present = set(members)
    absent = [r.name for r in rows if prefix + r.name not in present]
    if absent:
        raise ValueError(f"{len(absent)} of the table's {len(rows)} rows have no file in params.folder {folder!r} "
                         f"(first: {absent[0]}); every row is one plane. {offers}")
    if size is None:
        if len({r.side for r in rows}) > 1:
            raise ValueError(f"the windows of the table's {len(rows)} rows differ in size (the frames do), and an "
                             "array has one shape: bind one array per size, the raw and its label with the same "
                             f"size, nothing is padded or resampled. They are:\n{_sizes(rows)}")
    else:
        kept = [r for r in rows if [r.side, r.side] == size]
        if not kept:
            raise ValueError(f"no row of the table has a window of params.size {size}. With params.fraction "
                             f"{fraction} they are:\n{_sizes(rows)}")
        rows = kept
    if count is not None and count != len(rows):
        raise ValueError(f"params.count is {count}, and the array has {len(rows)} planes: the table's rows"
                         + (f" whose window is {size[0]} x {size[1]}" if size is not None else ""))
    if form == "frames":
        return _Windows(io, zip_url, prefix, rows, form, 1)
    first = f"{zip_url}::{prefix}{rows[0].name}"
    _, _, depth, colour = _header(io.fetch(first).read_bytes(), first)     # the dtype: the header of the first file
    if colour != 0 or depth not in (8, 16):
        raise ValueError(f"{first} is a {_kind(depth, colour)} PNG; files: crops reads 8 and 16-bit grey images. "
                         "For 1-bit masks that cover the whole frame set files: frames")
    return _Windows(io, zip_url, prefix, rows, form, depth)
