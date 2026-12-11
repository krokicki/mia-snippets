"""A label only: the class of every particle image of one MRC particle stack (`.mrcs`), from a STAR particle table
(RELION's text format: `data_` blocks, `loop_`, `_rln... #n` column lines, one whitespace-separated row per
particle), as `zyx` class ids on the grid of the stack.

`urls` are two files, in either order, told apart by their first bytes: the STAR table and the MRC stack. Of the
stack only the 1024-byte header is read, for the grid and the voxel size; never a pixel. A row belongs to a slice
through `_rlnImageName`, which RELION writes as `NNNN@path/of/stack.mrcs`: image NNNN, counted from 1, of that
stack. So slice z of the label is the row whose `_rlnImageName` is `<z + 1>@<this stack>`, and every pixel of the
slice holds that row's class: the 1-based position in `classes` of its value in the column `class_column`. A slice
that no row names is 0. The table's own coordinates (`_rlnCoordinateX/Y`) are positions on the micrograph a
particle was cut from, not in the stack, and are not read.

The table may be large (one row per particle of every stack: 467 MB for 1.6 million rows): it is staged once with
`io.fetch` and read line by line, keeping only the rows of the bound stack and the counts an error lists.
"""
import re
import struct
from pathlib import Path

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

IMAGE = "_rlnImageName"                         # NNNN@stack: the column that pairs a row with a slice
MRC_MODES = (0, 1, 2, 6, 12)                    # the modes mrc-http-3 reads: this label pairs with what it opens
CLASSES_MAX = 255                               # ids are uint8, 0 is 'no row names this slice'
SHOWN = 20                                      # entries listed in an error at most
TOKEN = re.compile(rb"'[^']*'|\"[^\"]*\"|\S+")  # a STAR value: quoted, or a run without white space
Index = int | slice


def _head(io: IO, url: str, n: int) -> bytes:
    """The first n bytes of a file (fewer when it is shorter)."""
    try:
        with io.open(url) as f:
            return f.read(n)
    except NeedsFetch:          # a server without Range, a deflated zip member: stage the whole file
        with open(io.fetch(url), "rb") as f:
            return f.read(n)


def _is_text(head: bytes) -> bool:
    """Whether a file's first bytes are text, as a STAR table's are. An MRC header is binary integers: it has NULs."""
    return b"\0" not in head


def _grid(h: bytes, url: str) -> tuple[tuple[int, int, int], dict[str, float] | None]:
    """((nz, ny, nx), voxel size in nm or None) from an MRC header, read as mrc-http-3 reads it."""
    if len(h) < 1024:
        raise ValueError(f"{url}: {len(h)} bytes, too short for an MRC header; one of the two urls must be the MRC "
                         "particle stack and the other the STAR table")
    order = ">" if h[212] == 0x11 else "<"                      # MACHST: 0x44 little, 0x11 big
    nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
    mx, my, mz, *cell = struct.unpack_from(order + "3i3f", h, 28)
    maps = struct.unpack_from(order + "3i", h, 64)
    if mode not in MRC_MODES or min(nx, ny, nz) < 1:
        raise ValueError(f"{url}: not an MRC header this snippet reads (n = {nx, ny, nz}, mode {mode}; modes "
                         f"{list(MRC_MODES)}); one of the two urls must be the MRC particle stack and the other the "
                         "STAR table")
    if maps != (1, 2, 3):
        raise ValueError(f"{url}: unsupported axis order mapc/mapr/maps = {maps}, only 1 2 3")
    # cell is in Å over m samples (MRC2014); fall back to n when m is unset
    n = [m if m > 0 else k for m, k in zip((mx, my, mz), (nx, ny, nz))]
    voxel = {a: c / k / 10 for a, c, k in zip("xyz", cell, n)} if all(c > 0 for c in cell) else None
    return (nz, ny, nx), voxel


def _text(value: bytes) -> str:
    return value.decode("utf-8", "replace")


def _listed(counts: dict[bytes, int], what: str) -> str:
    """The first SHOWN keys of a count, each with its rows, and how many keys there are when there are more."""
    shown = ", ".join(f"{_text(k)!r} ({n} rows)" for k, n in list(counts.items())[:SHOWN])
    return (shown or f"no {what}") + (f", ... ({len(counts)} {what})" if len(counts) > SHOWN else "")


class _Loop:
    """One `loop_` of a STAR file: its data block, the line it starts on, its column names and how many rows."""

    def __init__(self, block: str | None, line: int) -> None:
        self.block, self.line = block, line
        self.columns: list[str] = []
        self.rows = 0

    def describe(self) -> str:
        block = "no data_ block" if self.block is None else f"data_{self.block}"
        return f"{block} loop_ on line {self.line} ({self.rows} rows; columns {_columns(self.columns)})"


def _columns(columns: list[str]) -> str:
    return (", ".join(columns[:SHOWN]) or "none") + (f", ... ({len(columns)} columns)" if len(columns) > SHOWN else "")


class _Table:
    """What one pass over a STAR file keeps of its particle loop, the one loop with the column _rlnImageName: how
    many rows each stack and each class has, and the rows (line, image number, stack, class) of the stacks that
    `wanted` picks."""

    def __init__(self, url: str, column: str | None) -> None:
        self.url, self.column = url, column
        self.loops: list[_Loop] = []
        self.particles: _Loop | None = None
        self.stacks: dict[bytes, int] = {}          # the path after the @ of _rlnImageName -> rows, in file order
        self.values: dict[bytes, int] = {}          # the value of the class column -> rows, in file order
        self.picked: set[bytes] = set()             # the stacks that `wanted` picks
        self.rows: list[tuple[int, bytes, bytes, bytes]] = []

    def _start(self, loop: _Loop, line: int) -> tuple[int, int]:
        """The first row of a loop that has _rlnImageName: where the image and the class are in a row."""
        if self.particles is not None:
            raise ValueError(f"{self.url}: two of its loops have the column {IMAGE}, and this snippet reads a table "
                             f"with exactly one: {self.particles.describe()} and the {loop.describe()}")
        twice = sorted({c for c in loop.columns if loop.columns.count(c) > 1})
        if twice:
            raise ValueError(f"{self.url}: the {loop.describe()} names a column twice: {', '.join(twice[:SHOWN])}")
        if self.column not in loop.columns:
            raise ValueError(f"params.class_column must name the column of {self.url} that holds each particle's "
                             f"class, got {self.column!r}; its particle loop (the one with {IMAGE}, on line "
                             f"{loop.line}) has the columns {_columns(loop.columns)}")
        self.particles = loop
        return loop.columns.index(IMAGE), loop.columns.index(self.column)

    def scan(self, path: Path, stack: bytes | None, name: bytes) -> None:
        """Read the file once, line by line. `#` lines are comments, blank lines nothing; a `_name value` pair
        outside a loop's column lines is a block's single value and ends the loop before it. A stack is picked
        when it is `stack`, or, without one, when its file name is `name`."""
        url, stacks, values, picked, rows = self.url, self.stacks, self.values, self.picked, self.rows
        block: str | None = None
        loop: _Loop | None = None
        heading = False             # the loop is still taking column lines
        at: tuple[int, int] | None = None   # (image, class) positions while the rows are the particle loop's
        width = 0
        with open(path, "rb") as fh:
            for number, raw in enumerate(fh, 1):
                row = raw.strip()
                if number == 1:
                    row = row.removeprefix(b"\xef\xbb\xbf")
                if not row or row[0] == 35:                                 # blank, or a # comment
                    continue
                if row[0] == 95:                                            # _name
                    if loop is not None and heading:
                        loop.columns.append(_text(row.split()[0]))
                    else:
                        loop, at = None, None                               # a single value of the block
                    continue
                if row.startswith(b"data_"):
                    block, loop, at = _text(row[5:]), None, None
                    continue
                if row == b"loop_":
                    loop, heading, at = _Loop(block, number), True, None
                    self.loops.append(loop)
                    continue
                if loop is None or not loop.columns:
                    raise ValueError(f"{url} line {number}: {_text(row[:80])!r} is outside any loop_; this snippet "
                                     "reads a STAR table (data_, loop_, _rln... column lines, one row per particle)")
                if heading:                                                 # the loop's first row
                    heading, width = False, len(loop.columns)
                    at = self._start(loop, number) if IMAGE in loop.columns else None
                loop.rows += 1
                if at is None:
                    continue
                quoted = b"'" in row or b'"' in row
                found = TOKEN.findall(row) if quoted else row.split()
                if len(found) != width:
                    raise ValueError(f"{url} line {number}: {len(found)} values for the loop's {width} columns: "
                                     f"{_text(row[:120])!r}")
                image, value = found[at[0]], found[at[1]]
                if quoted:
                    image, value = image.strip(b"'\""), value.strip(b"'\"")
                index, _, member = image.partition(b"@")
                if not member or not index.isdigit():
                    raise ValueError(f"{url} line {number}: {IMAGE} is {_text(image[:80])!r}, not NNNN@stack (image "
                                     "NNNN, from 1, of a particle stack), the form this snippet pairs rows with "
                                     "slices by")
                count = stacks.get(member)
                if count is None:
                    stacks[member] = 1
                    if (member == stack) if stack is not None else (member.rsplit(b"/", 1)[-1] == name):
                        picked.add(member)
                else:
                    stacks[member] = count + 1
                values[value] = values.get(value, 0) + 1
                if len(values) > CLASSES_MAX:
                    raise ValueError(f"params.class_column {self.column!r} has more than {CLASSES_MAX} different "
                                     f"values by line {number} of {url} (the first {_text(next(iter(values)))!r}): "
                                     "it is not a column of classes. The particle loop has the columns "
                                     f"{_columns(loop.columns)}")
                if member in picked:
                    rows.append((number, index, member, value))
        having = [lp for lp in self.loops if IMAGE in lp.columns]
        if len(having) != 1:        # none, or one without rows beside the one read
            found_loops = "; ".join(lp.describe() for lp in self.loops[:SHOWN]) or "no loop_ at all"
            raise ValueError(f"{url}: {len(having)} of its loops have the column {IMAGE}, and this snippet reads a "
                             f"table with exactly one. The file has: {found_loops}")
        if self.particles is None:
            self._start(having[0], having[0].line)      # a loop without rows: its columns are checked all the same


class _Classes:
    """zyx class ids: every pixel of a slice holds the class of the particle image the slice is; 0 where the table
    has no row for it."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the table is read at open): the harness may search it whole

    def __init__(self, shape: tuple[int, int, int], voxel: dict[str, float] | None, ids: np.ndarray) -> None:
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = voxel     # the stack's: the label is on its grid
        self.dtype: np.dtype = np.dtype("uint8")
        self._ids = ids                                         # one class id per slice

    def read(self, region: dict[str, Index]) -> np.ndarray:
        _, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in self.axes)
        ids, rows, cols = np.asarray(self._ids[z]), np.arange(ny)[y], np.arange(nx)[x]  # an int out of range raises
        out = np.empty(ids.shape + rows.shape + cols.shape, self.dtype)
        out[...] = ids.reshape(ids.shape + (1,) * (rows.ndim + cols.ndim))
        return out


def _file_name(url: str) -> str:
    """The last path component of a url or of the zip member it names."""
    return url.rsplit("::", 1)[-1].split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]


def _class_names(classes: object) -> list[str] | None:
    if classes is None:
        return None
    if (not isinstance(classes, list) or not 1 <= len(classes) <= CLASSES_MAX
            or not all(isinstance(c, str) and len(c.split()) == 1 and c == c.strip() for c in classes)
            or len(set(classes)) != len(classes)):
        raise ValueError(f"params.classes must be a list of 1 to {CLASSES_MAX} different class names as the table "
                         f"writes them, each a text without white space (a number in quotes), got {classes!r}")
    return classes


def open_array(src: Source, io: IO) -> Array:
    column = src.params.get("class_column")
    if column is not None and (not isinstance(column, str) or not column.startswith("_") or len(column.split()) != 1):
        raise ValueError(f"params.class_column must be a column name as the table writes it (text starting with _, "
                         f"e.g. _rlnClassNumber), got {column!r}")
    classes = _class_names(src.params.get("classes"))
    stack = src.params.get("stack")
    if stack is not None and (not isinstance(stack, str) or not stack):
        raise ValueError(f"params.stack must be a stack's path as {IMAGE} writes it after the @ (text), got {stack!r}")
    if len(src.urls) != 2:
        raise ValueError("this snippet reads two urls, the STAR table and the MRC particle stack its rows name, "
                         f"got {len(src.urls)}")
    heads = [(url, _head(io, url, 1024)) for url in src.urls]
    tables = [url for url, h in heads if _is_text(h)]
    volumes = [(url, h) for url, h in heads if not _is_text(h)]
    if len(tables) != 1:
        raise ValueError(f"{len(tables)} of the two urls start as text; exactly one must, the STAR table, and the "
                         "other must be the MRC particle stack: "
                         + ", ".join(f"{url} starts {h[:8]!r}" for url, h in heads))
    url, (volume, header) = tables[0], volumes[0]
    (nz, ny, nx), voxel = _grid(header, volume)

    table = _Table(url, column)
    name = _file_name(volume)
    table.scan(io.fetch(url), None if stack is None else stack.encode(), name.encode())
    offered = _listed(table.values, "values")
    if classes is None:
        raise ValueError(f"params.classes is required: the values of {column} in class id order (id = position, from "
                         f"1). {url} has {offered}")
    ids = {c.encode(): k for k, c in enumerate(classes, 1)}
    absent = [c for c in classes if c.encode() not in table.values]
    unnamed = [_text(v) for v in table.values if v not in ids]
    if absent or unnamed:
        raise ValueError(f"params.classes {classes} does not fit {column} of {url}: "
                         + "; ".join(part for part in (
                             f"{absent[:SHOWN]} are not values of the column" if absent else "",
                             f"its values {unnamed[:SHOWN]} are not in classes" if unnamed else "") if part)
                         + f". The column has {offered}; classes must hold each of them once, in class id order")
    stacks = _listed(table.stacks, "stacks")
    if not table.picked:
        asked = (f"params.stack {stack!r} is" if stack is not None
                 else f"the file name of {volume}, {name!r}, is that of")
        raise ValueError(f"{asked} no stack that {IMAGE} of {url} names; set params.stack to the path it writes after "
                         f"the @ for this file. The table has {stacks}")
    if len(table.picked) > 1:
        raise ValueError(f"{len(table.picked)} stacks that {IMAGE} of {url} names have the file name {name!r}: "
                         f"{sorted(map(_text, table.picked))[:SHOWN]}; set params.stack to the one that {volume} is")
    out = np.zeros(nz, np.uint8)
    lines: dict[int, int] = {}
    for line, index, member, value in table.rows:
        k = int(index)
        if not 1 <= k <= nz:
            raise ValueError(f"{url} line {line}: image {k} of {_text(member)!r}, but {volume} has {nz} images "
                             f"(1 to {nz}): it is not the stack these rows name ({table.stacks[member]} rows name it)")
        if out[k - 1] not in (0, ids[value]):
            raise ValueError(f"{url} lines {lines[k]} and {line} both name image {k} of {_text(member)!r}, with the "
                             f"classes {classes[out[k - 1] - 1]!r} and {_text(value)!r}")
        out[k - 1] = ids[value]
        lines[k] = line
    return _Classes((nz, ny, nx), voxel, out)
