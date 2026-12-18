"""A label only: the class of every particle image of one MRC particle stack (`.mrcs`), where the class is not a
column of the STAR particle table but a folder in a path that a column holds (`.../raw_movies/2bp/frames/...` in
`_rlnMicrographName`: the particle is of the sample `2bp`), as `zyx` class ids on the grid of the stack.

`urls` are two files, in either order, told apart by their first bytes: the STAR table (RELION's text format:
`data_` blocks, `loop_`, one `_name` line per column, one whitespace-separated row per particle) and the MRC stack.
Of the stack only the 1024-byte header is read, for the grid and the pixel size; never a pixel. A row belongs to a
slice through `_rlnImageName`, which RELION writes as `NNNN@path/of/stack.mrcs`: image NNNN, counted from 1, of
that stack. So slice z of the label is the row whose `_rlnImageName` is `<z + 1>@<this stack>`, and every pixel of
the slice holds that row's class: the 1-based position in `classes` of the one folder, in the row's path in the
column `class_column`, whose whole name matches `class_pattern`. A slice that no row names is 0 (a curated subset
table names only some images of a stack).

The table may be large (one row per particle of every stack: 484 MB for 395,560 rows, and the dataset's largest is
3.3 GB): it is staged once with `io.fetch` and read line by line, keeping only the rows of the bound stack and the
tallies an error lists (rows per stack, rows per folder path).
"""
import re
import struct
from pathlib import Path

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

IMAGE = "_rlnImageName"                         # NNNN@stack: the column that pairs a row with a slice
MRC_MODES = (0, 1, 2, 6, 12)                    # the header alone is read, so every mode with a zyx grid will do
CLASSES_MAX = 255                               # ids are uint8, 0 is 'no row names this slice'
FOLDERS_MAX = 200_000                           # different folder paths kept of the class column, at most
SHOWN = 20                                      # entries listed in an error at most
DEPTHS = 12                                     # folder levels listed in an error at most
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
    """((nz, ny, nx), pixel size in nm on y and x, or None) from the MRC header of an image stack."""
    if len(h) < 1024:
        raise ValueError(f"{url}: {len(h)} bytes, too short for an MRC header; one of the two urls must be the MRC "
                         "particle stack and the other the STAR table")
    order = ">" if h[212] == 0x11 else "<"                      # MACHST: 0x44 little, 0x11 big
    nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
    mx, my, _mz, cx, cy, _cz = struct.unpack_from(order + "3i3f", h, 28)
    maps = struct.unpack_from(order + "3i", h, 64)
    if mode not in MRC_MODES or min(nx, ny, nz) < 1:
        raise ValueError(f"{url}: not an MRC header this snippet reads (n = {nx, ny, nz}, mode {mode}; modes "
                         f"{list(MRC_MODES)}); one of the two urls must be the MRC particle stack and the other the "
                         "STAR table")
    if maps != (1, 2, 3):
        raise ValueError(f"{url}: unsupported axis order mapc/mapr/maps = {maps}, only 1 2 3")
    # The cell is in Å over m samples (n when m is unset). Only y and x: z counts images, and a stack states no
    # distance between them.
    voxel = {a: c / (m if m > 0 else n) / 10 for a, c, m, n in (("y", cy, my, ny), ("x", cx, mx, nx))}
    return (nz, ny, nx), voxel if cx > 0 and cy > 0 else None


def _text(value: bytes) -> str:
    return value.decode("utf-8", "replace")


def _listed(counts: dict[bytes, int], what: str) -> str:
    """The first SHOWN keys of a count, each with its rows, and how many keys there are when there are more."""
    shown = ", ".join(f"{_text(k)!r} ({n} rows)" for k, n in list(counts.items())[:SHOWN])
    return (shown or f"no {what}") + (f", ... ({len(counts)} {what})" if len(counts) > SHOWN else "")


def _columns(columns: list[str]) -> str:
    return (", ".join(columns[:SHOWN]) or "none") + (f", ... ({len(columns)} columns)" if len(columns) > SHOWN else "")


def _parts(folder: bytes) -> list[bytes]:
    """The folder names of a folder path, outermost first."""
    return [p for p in folder.split(b"/") if p]


def _levels(folders: dict[bytes, int]) -> str:
    """What the paths of a column offer: at each folder level, counted from the start of the path, the folder
    names with their rows."""
    levels: list[dict[bytes, int]] = []
    bare = 0
    for folder, n in folders.items():
        parts = _parts(folder)
        bare += 0 if parts else n
        for i, part in enumerate(parts):
            if i == len(levels):
                levels.append({})
            levels[i][part] = levels[i].get(part, 0) + n
    said = [f"folder level {i}: {_listed(level, 'names')}" for i, level in enumerate(levels[:DEPTHS], 1)]
    if len(levels) > DEPTHS:
        said.append(f"... ({len(levels)} levels)")
    if bare:
        said.append(f"{bare} rows whose value has no folder (no '/')")
    return "; ".join(said) or "no rows"


class _Loop:
    """One `loop_` of a STAR file: its data block, the line it starts on, its column names and how many rows."""

    def __init__(self, block: str | None, line: int) -> None:
        self.block, self.line = block, line
        self.columns: list[str] = []
        self.rows = 0

    def describe(self) -> str:
        block = "no data_ block" if self.block is None else f"data_{self.block}"
        return f"{block} loop_ on line {self.line} ({self.rows} rows; columns {_columns(self.columns)})"


class _Table:
    """What one pass over a STAR file keeps of its particle loop, the one loop with the column _rlnImageName: how
    many rows each stack has, how many each folder path of the class column has, and the rows (line, image number,
    stack, folder path) of the stacks that are picked."""

    def __init__(self, url: str, column: str | None) -> None:
        self.url, self.column = url, column
        self.loops: list[_Loop] = []
        self.particles: _Loop | None = None
        self.stacks: dict[bytes, int] = {}          # the path after the @ of _rlnImageName -> rows, in file order
        self.folders: dict[bytes, int] = {}         # the class column's path without its file name -> rows
        self.picked: set[bytes] = set()             # the stacks whose rows are kept
        self.rows: list[tuple[int, bytes, bytes, bytes]] = []

    def _start(self, loop: _Loop) -> tuple[int, int]:
        """The first row of a loop that has _rlnImageName: where the image and the class path are in a row."""
        if self.particles is not None:
            raise ValueError(f"{self.url}: two of its loops have the column {IMAGE}, and this snippet reads a table "
                             f"with exactly one: {self.particles.describe()} and the {loop.describe()}")
        twice = sorted({c for c in loop.columns if loop.columns.count(c) > 1})
        if twice:
            raise ValueError(f"{self.url}: the {loop.describe()} names a column twice: {', '.join(twice[:SHOWN])}")
        if self.column not in loop.columns:
            raise ValueError(f"params.class_column must name the column of {self.url} whose path has each "
                             f"particle's class as a folder (e.g. _rlnMicrographName), got {self.column!r}; its "
                             f"particle loop (the one with {IMAGE}, on line {loop.line}) has the columns "
                             f"{', '.join(loop.columns)}")
        self.particles = loop
        return loop.columns.index(IMAGE), loop.columns.index(self.column)

    def scan(self, path: Path, stack: bytes | None, address: bytes) -> None:
        """Read the file once, line by line. `#` lines are comments, blank lines nothing; a `_name value` pair
        outside a loop's column lines is a block's single value and ends the loop before it. A stack is picked
        when it is `stack`, or, without one, when `address` (the path of the MRC url) ends with its path."""
        url, stacks, folders, picked, rows = self.url, self.stacks, self.folders, self.picked, self.rows
        block: str | None = None
        loop: _Loop | None = None
        heading = False             # the loop is still taking column lines
        at: tuple[int, int] | None = None   # (image, class path) positions while the rows are the particle loop's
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
                    at = self._start(loop) if IMAGE in loop.columns else None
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
                    if (member == stack) if stack is not None else _ends_with(address, member):
                        picked.add(member)
                else:
                    stacks[member] = count + 1
                number_of, sep, rest = value.partition(b"@")                # NNNN@path, as _rlnImageName is: its path
                folder = (rest if sep and number_of.isdigit() else value).rpartition(b"/")[0]
                count = folders.get(folder)
                if count is None:
                    folders[folder] = 1
                    if len(folders) > FOLDERS_MAX:
                        raise ValueError(f"params.class_column {self.column!r} has more than {FOLDERS_MAX} different "
                                         f"folder paths by line {number} of {url} (the first "
                                         f"{_text(next(iter(folders)))!r}): it is not a column of paths with a "
                                         "class folder. The particle loop has the columns "
                                         f"{', '.join(loop.columns)}")
                else:
                    folders[folder] = count + 1
                if member in picked:
                    rows.append((number, index, member, folder))
        having = [lp for lp in self.loops if IMAGE in lp.columns]
        if len(having) != 1:        # none, or one without rows beside the one read
            found_loops = "; ".join(lp.describe() for lp in self.loops[:SHOWN]) or "no loop_ at all"
            raise ValueError(f"{url}: {len(having)} of its loops have the column {IMAGE}, and this snippet reads a "
                             f"table with exactly one. The file has: {found_loops}")
        if self.particles is None:
            self._start(having[0])      # a loop without rows: its columns are checked all the same


def _ends_with(address: bytes, member: bytes) -> bool:
    """Whether the path of a url ends with a stack's path as the table writes it, folder by folder."""
    member = member.lstrip(b"/")
    return address == member or address.endswith(b"/" + member)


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
        if extra := sorted(set(region) - set(self.axes)):
            raise ValueError(f"region names {extra}; the array's axes are {self.axes}")
        _, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in self.axes)
        ids, rows, cols = np.asarray(self._ids[z]), np.arange(ny)[y], np.arange(nx)[x]  # an int out of range raises
        out = np.empty(ids.shape + rows.shape + cols.shape, self.dtype)
        out[...] = ids.reshape(ids.shape + (1,) * (rows.ndim + cols.ndim))
        return out


def _address(url: str) -> str:
    """The path of a url, or of the zip member it names, as it is compared with the table's stack paths."""
    return url.rsplit("::", 1)[-1].split("?", 1)[0].split("#", 1)[0].rstrip("/")


def _pattern(pattern: object) -> re.Pattern[bytes] | None:
    if pattern is None:
        return None
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("params.class_pattern must be a regular expression (text) that the whole name of the class "
                         f"folder matches, e.g. '[0-9]+bp', got {pattern!r}")
    try:
        return re.compile(pattern.encode())
    except re.error as e:
        raise ValueError(f"params.class_pattern {pattern!r} is not a regular expression: {e}") from None


def _class_names(classes: object) -> list[str] | None:
    if classes is None:
        return None
    if (not isinstance(classes, list) or not 1 <= len(classes) <= CLASSES_MAX
            or not all(isinstance(c, str) and c and "/" not in c and len(c.split()) == 1 and c == c.strip()
                       for c in classes)
            or len(set(classes)) != len(classes)):
        raise ValueError(f"params.classes must be a list of 1 to {CLASSES_MAX} different folder names as the table's "
                         f"paths write them, each a text without white space or '/' (a number in quotes), got "
                         f"{classes!r}")
    return classes


def _folder_classes(table: _Table, pattern: str | None, rx: re.Pattern[bytes] | None
                    ) -> tuple[dict[bytes, bytes], dict[bytes, int]]:
    """(folder path -> its class folder's name, class folder name -> rows) over every row of the table: each path
    must have exactly one folder name that the pattern matches whole."""
    url, column, folders = table.url, table.column, table.folders
    total = sum(folders.values())
    offered = f"The paths of {column} have, over the table's {total} rows: {_levels(folders)}"
    if rx is None:
        raise ValueError("params.class_pattern is required: a regular expression that the whole name of the class "
                         f"folder matches, and of no other folder of a path (e.g. '[0-9]+bp' for 2bp, 14bp). "
                         f"{offered}")
    of: dict[bytes, bytes] = {}
    found: dict[bytes, int] = {}
    none: dict[bytes, int] = {}
    for folder, n in folders.items():
        names = list(dict.fromkeys(p for p in _parts(folder) if rx.fullmatch(p)))
        if len(names) > 1:
            raise ValueError(f"params.class_pattern {pattern!r} matches {len(names)} folders of one path of {column} "
                             f"in {url}: {', '.join(repr(_text(p)) for p in names[:SHOWN])} of {_text(folder)!r} "
                             f"({n} rows); it must match the class folder alone. {offered}")
        if names:
            of[folder] = names[0]
            found[names[0]] = found.get(names[0], 0) + n
        else:
            none[folder] = n
    if none:
        raise ValueError(f"params.class_pattern {pattern!r} matches no folder name, whole, in the path of {column} on "
                         f"{sum(none.values())} of the {total} rows of {url}: {_listed(none, 'folder paths')}. Every "
                         f"row's path must have its class as one folder. {offered}")
    return of, found


def open_array(src: Source, io: IO) -> Array:
    column = src.params.get("class_column")
    if column is not None and (not isinstance(column, str) or not column.startswith("_") or len(column.split()) != 1):
        raise ValueError(f"params.class_column must be a column name as the table writes it (text starting with _, "
                         f"e.g. _rlnMicrographName), got {column!r}")
    pattern = src.params.get("class_pattern")
    rx = _pattern(pattern)
    classes = _class_names(src.params.get("classes"))
    if rx is not None and classes is not None:
        never = [c for c in classes if not rx.fullmatch(c.encode())]
        if never:
            raise ValueError(f"params.classes {never[:SHOWN]} do not match params.class_pattern {pattern!r}, so no "
                             "folder it finds can be one of them: classes are the folder names the pattern matches, "
                             "as the paths write them")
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
    address = _address(volume)
    table.scan(io.fetch(url), None if stack is None else stack.encode(), address.encode())
    of, found = _folder_classes(table, pattern, rx)
    offered = _listed(found, "names")
    if classes is None:
        raise ValueError(f"params.classes is required: the folder names that class_pattern {pattern!r} matches, in "
                         f"class id order (id = position, from 1); it may name classes this table has no row of, "
                         f"so that one list serves every table of a dataset. In {column} of {url} the pattern finds "
                         f"{offered}")
    ids = {c.encode(): k for k, c in enumerate(classes, 1)}
    unnamed = {name: n for name, n in found.items() if name not in ids}
    if unnamed:
        raise ValueError(f"params.classes {classes} lacks folders that class_pattern {pattern!r} finds in {column} of "
                         f"{url}: {_listed(unnamed, 'names')}. The pattern finds {offered}; classes must hold each "
                         "of them once, in class id order (and may hold classes this table has no row of)")
    if not table.picked:
        name = address.rsplit("/", 1)[-1].encode()
        named = {m: n for m, n in table.stacks.items() if m.rsplit(b"/", 1)[-1] == name}
        if stack is not None:
            why = f"params.stack {stack!r} is no stack that {IMAGE} of {url} names"
        else:
            why = f"no stack that {IMAGE} of {url} names is the end of the path of {volume}"
        if named:
            why += (f"; of its stacks, these have the file name {_text(name)!r}: {_listed(named, 'stacks')}. If one "
                    "of them is this file, set params.stack to it, as written here")
        else:
            why += (f", and none has the file name {_text(name)!r}: the table has no row for this file, or names it "
                    f"otherwise (then set params.stack to the path it writes after the @). The table has "
                    f"{_listed(table.stacks, 'stacks')}")
        raise ValueError(why)
    if len(table.picked) > 1:
        raise ValueError(f"{len(table.picked)} stacks that {IMAGE} of {url} names are the end of the path of "
                         f"{volume}: {sorted(map(_text, table.picked))[:SHOWN]}; set params.stack to the one it is")
    out = np.zeros(nz, np.uint8)
    lines: dict[int, int] = {}
    for line, index, member, folder in table.rows:
        k, name = int(index), of[folder]
        if not 1 <= k <= nz:
            raise ValueError(f"{url} line {line}: image {k} of {_text(member)!r}, but {volume} has {nz} images "
                             f"(1 to {nz}): it is not the stack these rows name ({table.stacks[member]} rows name it)")
        if out[k - 1] not in (0, ids[name]):
            raise ValueError(f"{url} lines {lines[k]} and {line} both name image {k} of {_text(member)!r}, with the "
                             f"classes {classes[out[k - 1] - 1]!r} and {_text(name)!r}")
        out[k - 1] = ids[name]
        lines[k] = line
    return _Classes((nz, ny, nx), voxel, out)
