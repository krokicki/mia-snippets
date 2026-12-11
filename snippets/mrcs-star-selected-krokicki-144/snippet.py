"""An MRC image stack (.mrcs) of 2D class averages, and the category RELION's display saved for each of them.

One url, the stack: `zyx`, z counting the images. Two urls, the stack and a STAR table with one `_rlnSelected`
value per image (RELION's backup_selection.star): a label of the stack's shape, every pixel of image i holding the
value of row i. Of the stack a label reads the 1024-byte header only.
"""
import operator
import re
import struct
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "mrcs-star-selected-krokicki-144"
MODES = {1: "i2", 2: "f4", 6: "u2", 12: "f2"}   # MRC2014 mode -> dtype; mode 0 is refused (its sign is not stated)
COLUMN = "_rlnSelected"
TABLE_MAX = 16 << 20                            # bytes of the largest STAR table read
ID_MAX = 255                                    # the label is uint8
TOKEN = re.compile(r'"[^"]*"|\'[^\']*\'|\S+')   # a STAR value: quoted (it may hold spaces) or a run of non-blanks
WHOLE = re.compile(r"[+-]?\d+")


def _open(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, a server that states no size: staged whole
        return open(io.fetch(url), "rb")


def _shown(head: bytes) -> str:
    return repr(head[:40])


def _is_text(head: bytes) -> bool:
    """A STAR table is text; an MRC header has NUL bytes within its first 1024 (nx is a small int32)."""
    return b"\0" not in head


class _Header:
    """The 1024-byte MRC2014 header of an image stack. Parsed here: mrcfile wants a local file."""

    def __init__(self, fh: BinaryIO, url: str) -> None:
        h = fh.read(1024)
        if len(h) < 1024:
            raise ValueError(f"{url}: {len(h)} bytes, too short for an MRC header")
        if _is_text(h):
            raise ValueError(f"{url}: not an MRC stack: the file is text and starts {_shown(h)}")
        order = ">" if h[212] == 0x11 else "<"                     # MACHST: 0x44 little, 0x11 big
        nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
        mx, my, _mz, cx, cy, _cz = struct.unpack_from(order + "3i3f", h, 28)
        maps = struct.unpack_from(order + "3i", h, 64)
        (nsymbt,) = struct.unpack_from(order + "i", h, 92)
        if min(nx, ny, nz) < 1 or nsymbt < 0:
            raise ValueError(f"{url}: not an MRC header: nx, ny, nz = {nx, ny, nz}, nsymbt = {nsymbt} "
                             f"(the file starts {_shown(h)})")
        if mode not in MODES:
            raise ValueError(f"{url}: MRC mode {mode} is not read; modes read: "
                             f"{', '.join(f'{m} ({np.dtype(d).name})' for m, d in MODES.items())}")
        if maps != (1, 2, 3):
            raise ValueError(f"{url}: axis order mapc/mapr/maps = {maps} is not read, only 1 2 3")
        self.file_dtype = np.dtype(order + MODES[mode])
        self.dtype: np.dtype = self.file_dtype.newbyteorder("=")
        self.shape: tuple[int, ...] = (nz, ny, nx)
        self.data = 1024 + nsymbt
        end = self.data + nx * ny * nz * self.dtype.itemsize
        if (size := fh.seek(0, 2)) < end:
            raise ValueError(f"{url}: {size} bytes, but the header's {nz} images of {ny} x {nx} end at byte {end}")
        # The cell is in Å over m samples (n when m is unset). Only y and x: z counts images, and a stack states
        # no distance between them (RELION writes a z cell of 0).
        sampling = {a: c / (m if m > 0 else n) / 10 for a, c, m, n in (("y", cy, my, ny), ("x", cx, mx, nx))}
        self.voxel_size_nm: dict[str, float] | None = sampling if cx > 0 and cy > 0 else None


def _picked(region: dict[str, int | slice], shape: tuple[int, ...]) -> tuple[list[range], tuple[int | slice, ...]]:
    """Per axis of zyx the indices a region asks for (an int as a range of one), and the index that drops the
    axes given as ints from an array holding those ranges."""
    if extra := sorted(set(region) - set("zyx")):
        raise ValueError(f"region names {extra}; the array's axes are zyx")
    picks: list[range] = []
    drop: list[int | slice] = []
    for axis, n in zip("zyx", shape):
        sel = region.get(axis, slice(None))
        if isinstance(sel, slice):
            picks.append(range(n)[sel])
            drop.append(slice(None))
        else:
            i = range(n)[operator.index(sel)]      # IndexError outside the axis; a negative index counts back
            picks.append(range(i, i + 1))
            drop.append(0)
    return picks, tuple(drop)


class _Stack:
    """The images of the stack. A read is one byte range per image: the rows asked for, whole, since the rows of
    an image are contiguous; x is cut from them here."""
    axes, access = "zyx", "chunk"

    def __init__(self, fh: BinaryIO, header: _Header) -> None:
        self._fh, self._h = fh, header
        self.shape, self.dtype, self.voxel_size_nm = header.shape, header.dtype, header.voxel_size_nm

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        (zs, ys, xs), drop = _picked(region, self.shape)
        _nz, ny, nx = self.shape
        out = np.empty((len(zs), len(ys), len(xs)), self.dtype)
        if out.size:
            lo, hi = min(ys[0], ys[-1]), max(ys[0], ys[-1]) + 1
            row = nx * self.dtype.itemsize
            rows, cols = np.asarray(ys) - lo, np.asarray(xs)
            for at, k in enumerate(zs):
                self._fh.seek(self._h.data + (k * ny + lo) * row)
                got = self._fh.read((hi - lo) * row)
                if len(got) != (hi - lo) * row:
                    raise ValueError(f"image {k}: read {len(got)} of {(hi - lo) * row} bytes")
                out[at] = np.frombuffer(got, self._h.file_dtype).reshape(hi - lo, nx)[rows][:, cols]
        return out[drop]


class _Selected:
    """The label: image i of the stack filled with the value of row i. No bytes are read after open."""
    axes, access = "zyx", "chunk"
    dtype: np.dtype = np.dtype("uint8")

    def __init__(self, header: _Header, values: np.ndarray) -> None:
        self.shape, self.voxel_size_nm, self._values = header.shape, header.voxel_size_nm, values

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        (zs, ys, xs), drop = _picked(region, self.shape)
        out = np.empty((len(zs), len(ys), len(xs)), self.dtype)
        out[:] = self._values[np.asarray(zs, dtype=np.intp)][:, None, None]
        return out[drop]


def _loops(text: str) -> list[dict]:
    """Every loop of a STAR text: its data block, the line of `loop_`, its column names and its rows as
    (line number, values). Comments, blank lines and a block's single `_name value` pairs are passed over."""
    loops: list[dict] = []
    block, loop, heading = "", None, False
    for number, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("data_"):
            block, loop = s, None
        elif s == "loop_":
            loop, heading = {"block": block, "line": number, "columns": [], "rows": []}, True
            loops.append(loop)
        elif loop is not None and heading and s.startswith("_"):
            loop["columns"].append(s.split()[0])
        elif loop is not None and loop["columns"]:
            heading = False
            loop["rows"].append((number, TOKEN.findall(s)))
        elif s.startswith("_"):
            loop = None                            # a pair of a block without a loop
        else:
            raise ValueError(f"line {number}: {s[:60]!r} is outside any loop")
    return loops


def _offered(loops: list[dict]) -> str:
    if not loops:
        return "it has no loop_"
    return "its loops: " + "; ".join(
        f"{lp['block'] or 'data_'} at line {lp['line']}, {len(lp['rows'])} rows, columns "
        f"{', '.join(lp['columns'][:20])}{', ...' if len(lp['columns']) > 20 else ''}" for lp in loops[:20])


def _selected(fh: BinaryIO, url: str, images: int, stack_url: str) -> np.ndarray:
    """The `_rlnSelected` value of every image, in row order, checked: one loop with the column, a row per image,
    whole numbers 0..255."""
    if (size := fh.seek(0, 2)) > TABLE_MAX:
        raise ValueError(f"{url}: {size} bytes; a STAR table over {TABLE_MAX} bytes is not read")
    fh.seek(0)
    try:
        text = fh.read().decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{url}: not UTF-8 text ({e})") from None
    try:
        loops = _loops(text)
    except ValueError as e:
        raise ValueError(f"{url}: {e}") from None
    with_column = [lp for lp in loops if COLUMN in lp["columns"]]
    if len(with_column) != 1:
        raise ValueError(f"{url}: needs exactly one loop with the column {COLUMN}, found {len(with_column)}; "
                         f"{_offered(loops)}")
    loop = with_column[0]
    columns = loop["columns"]
    if columns.count(COLUMN) > 1:
        raise ValueError(f"{url}: the loop at line {loop['line']} names {COLUMN} {columns.count(COLUMN)} times")
    at = columns.index(COLUMN)
    if len(loop["rows"]) != images:
        raise ValueError(f"{url}: {len(loop['rows'])} rows of {COLUMN}, but {stack_url} holds {images} images; "
                         f"row i is image i, so the table belongs to another stack")
    values = np.empty(images, np.uint8)
    for i, (number, fields) in enumerate(loop["rows"]):
        if len(fields) != len(columns):
            raise ValueError(f"{url} line {number}: {len(fields)} values for {len(columns)} columns")
        if not WHOLE.fullmatch(fields[at]) or not 0 <= int(fields[at]) <= ID_MAX:
            raise ValueError(f"{url} line {number}: {COLUMN} is {fields[at][:40]!r}, not a whole number 0..{ID_MAX}")
        values[i] = int(fields[at])
    return values


def _counts(values: np.ndarray) -> str:
    ids, counts = np.unique(values, return_counts=True)
    return ", ".join(f"{i} ({n} images)" for i, n in zip(ids.tolist(), counts.tolist()))


def open_array(src: Source, io: IO) -> Array:
    urls = list(src.urls)
    unselected = src.params.get("unselected")
    if unselected is not None and (isinstance(unselected, bool) or not isinstance(unselected, int)
                                   or not 1 <= unselected <= ID_MAX):
        raise ValueError(f"unselected must be a whole number 1..{ID_MAX} or absent, got {unselected!r}")
    if len(urls) == 1:
        if unselected is not None:
            raise ValueError("unselected is a param of the label, and one url is the image stack: for the label "
                             "give two urls, the stack and its STAR table; for the stack remove the param")
        fh = _open(io, urls[0])
        return _Stack(fh, _Header(fh, urls[0]))
    if len(urls) != 2:
        raise ValueError(f"{NAME} takes one url (the MRC image stack) or two (the stack and its STAR table with "
                         f"{COLUMN}, for the label), got {len(urls)}")
    files = [_open(io, u) for u in urls]
    heads = [fh.read(1024) for fh in files]
    text = [_is_text(h) for h in heads]
    if sorted(text) != [False, True]:
        raise ValueError(f"{NAME}: a label needs one MRC stack (binary) and one STAR table (text); "
                         + "; ".join(f"{u} starts {_shown(h)}" for u, h in zip(urls, heads)))
    table, stack = (0, 1) if text[0] else (1, 0)
    files[stack].seek(0)
    header = _Header(files[stack], urls[stack])
    values = _selected(files[table], urls[table], header.shape[0], urls[stack])
    for fh in files:
        fh.close()
    if unselected is not None:
        if unselected in values:
            raise ValueError(f"unselected: {unselected} is a value {urls[table]} already holds, so the images with "
                             f"{COLUMN} 0 would be merged with that category; the table holds {_counts(values)}. "
                             f"Choose a value no table of the dataset holds")
        values[values == 0] = unselected
    return _Selected(header, values)
