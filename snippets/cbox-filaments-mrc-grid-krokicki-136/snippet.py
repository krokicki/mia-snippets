"""A label only: the filaments of one crYOLO CBOX file (STAR-style text: `data_` blocks, `loop_`, `_Name #n` column
lines, one whitespace-separated row per point) drawn as instance ids on the grid of the single-section MRC micrograph
they were traced on.

`urls` are two files, in either order, told apart by their first bytes: the CBOX table and the MRC micrograph. Of the
MRC only the 1024-byte header is read, for the grid and the pixel size; never a pixel. `open_array` reads that header
and the whole table and checks every row of the table it draws.

A CBOX file of filaments holds the same filaments in more than one table (`data_filament_vertices`: the points a
trace runs through; `data_cryolo`: the boxes laid along it), so `table` names the one that is drawn. Its columns are
taken by name: `_CoordinateX`, `_CoordinateY`, `_filamentid`, and `_Width`, `_Height` when a row is a box corner.
The rows of one `_filamentid` are, in row order, the points of one filament:

    point x = X                (anchor: centre)     or  X + _Width / 2    (anchor: corner)
    point y = Y                (anchor: centre)     or  Y + _Height / 2   (anchor: corner)
    column  = point x
    row     = point y          (y_origin: first_row)    or  ny - 1 - point y   (y_origin: last_row)

Pixel (column i, row j) is the point (i, j). It gets `_filamentid + 1` when it lies within `width / 2` pixels of the
polyline through that filament's points, and 0 otherwise. The file does not say whether a row is a point or a box
corner, nor which way Y runs against the stored rows, so `anchor` and `y_origin` are required: the binding states
them, on evidence. `read` paints only the region it is asked for; nothing is kept between reads.
"""
import math
import struct

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

X, Y, FILAMENT, WIDTH, HEIGHT, Z = "_CoordinateX", "_CoordinateY", "_filamentid", "_Width", "_Height", "_CoordinateZ"
NEEDED = (X, Y, FILAMENT)                       # the columns of a table this snippet can draw
ANCHORS = ("centre", "corner")
Y_ORIGINS = ("first_row", "last_row")
MRC_MODES = (0, 1, 2, 6, 12)                    # the modes mrc-http-3 reads: this label pairs with what it opens
TABLE_MAX = 64 << 20                            # a CBOX file is about 60 bytes a row; more than this is not one
WIDTH_MAX = 4096                                # pixels; a wider line is not a mark on a micrograph
SHOWN = 20                                      # entries listed in an error at most
BAND = 64                                       # rows painted at a time: bounds the memory of a whole-plane read
Index = int | slice
Point = tuple[float, float]


def _head(io: IO, url: str, n: int) -> bytes:
    """The first n bytes of a file (fewer when it is shorter)."""
    try:
        with io.open(url) as f:
            return f.read(n)
    except NeedsFetch:          # a server without Range, a deflated zip member: stage the whole file
        with open(io.fetch(url), "rb") as f:
            return f.read(n)


def _is_text(head: bytes) -> bool:
    """Whether a file's first bytes are text, as a CBOX file's are. An MRC header is binary integers: it has NULs."""
    return b"\0" not in head


def _grid(h: bytes, url: str) -> tuple[tuple[int, int, int], dict[str, float] | None]:
    """((nz, ny, nx), voxel size in nm or None) from an MRC header, read as mrc-http-3 reads it."""
    if len(h) < 1024:
        raise ValueError(f"{url}: {len(h)} bytes, too short for an MRC header; one of the two urls must be the MRC "
                         "micrograph the filaments were traced on and the other the CBOX table")
    order = ">" if h[212] == 0x11 else "<"                      # MACHST: 0x44 little, 0x11 big
    nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
    mx, my, mz, *cell = struct.unpack_from(order + "3i3f", h, 28)
    maps = struct.unpack_from(order + "3i", h, 64)
    if mode not in MRC_MODES or min(nx, ny, nz) < 1:
        raise ValueError(f"{url}: not an MRC header this snippet reads (n = {nx, ny, nz}, mode {mode}; modes "
                         f"{list(MRC_MODES)}); one of the two urls must be the MRC micrograph the filaments were "
                         "traced on and the other the CBOX table")
    if maps != (1, 2, 3):
        raise ValueError(f"{url}: unsupported axis order mapc/mapr/maps = {maps}, only 1 2 3")
    # cell is in Å over m samples (MRC2014); fall back to n when m is unset
    n = [m if m > 0 else k for m, k in zip((mx, my, mz), (nx, ny, nz))]
    voxel = {a: c / k / 10 for a, c, k in zip("xyz", cell, n)} if all(c > 0 for c in cell) else None
    return (nz, ny, nx), voxel


def _number(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


class _Table:
    """One `loop_` of a CBOX file: its data block, its column names and its rows as (line number, values)."""

    def __init__(self, block: str | None, line: int) -> None:
        self.block, self.line = block, line
        self.columns: list[str] = []
        self.rows: list[tuple[int, list[str]]] = []
        self.open = True            # still taking column lines

    def drawable(self) -> bool:
        return all(c in self.columns for c in NEEDED)

    def describe(self) -> str:
        block = "no data_ block" if self.block is None else f"data_{self.block}"
        columns = ", ".join(self.columns[:SHOWN]) + (", ..." if len(self.columns) > SHOWN else "")
        rows = f"{len(self.rows)} rows"
        if self.drawable():         # how many filaments its rows are of: what tells a table of traces from one of boxes
            at = self.columns.index(FILAMENT)
            rows += f" of {len({v[at] for _, v in self.rows if len(v) > at})} filaments"
        return f"{block} (loop_ on line {self.line}: {rows}; columns {columns or 'none'})"


def _tables(data: bytes, url: str) -> list[_Table]:
    """Every loop_ of a CBOX file. `#` lines are comments, blank lines nothing; a `_name value` pair outside a loop's
    column lines is a block's single value (`_cbox_format_version 1.0`) and ends the loop before it."""
    if len(data) > TABLE_MAX:
        raise ValueError(f"{url}: more than {TABLE_MAX} bytes, not a CBOX file this snippet reads")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not text: starts {data[:16]!r}; this snippet reads a CBOX file (data_ blocks, "
                         "loop_, _Name #n column lines, one row per point)") from None
    tables: list[_Table] = []
    block: str | None = None
    table: _Table | None = None
    for number, raw in enumerate(text.split("\n"), 1):
        row = raw.strip()
        if not row or row.startswith("#"):
            continue
        if row.startswith("data_"):
            block, table = row[5:], None
        elif row == "loop_":
            table = _Table(block, number)
            tables.append(table)
        elif row.startswith("_"):
            if table is not None and table.open:
                table.columns.append(row.split()[0])
            else:
                table = None                # a single value of the block
        elif table is not None and table.columns:
            table.open = False
            table.rows.append((number, row.split()))
        else:
            raise ValueError(f"{url} line {number}: {row[:80]!r} is outside any loop_; this snippet reads a CBOX "
                             "file (data_ blocks, loop_, _Name #n column lines, one row per point)")
    return tables


def _pick(tables: list[_Table], name: str | None, url: str) -> _Table:
    """The table `params.table` names, or the file's only drawable one. Any other case lists what the file has."""
    having = [t for t in tables if t.drawable()]
    names = [t.block for t in having]
    found = "; ".join(t.describe() for t in tables[:SHOWN]) or "no loop_ at all"
    if len(set(names)) != len(names) or None in names:
        raise ValueError(f"{url}: its tables with the columns {', '.join(NEEDED)} do not each have a data_ block name "
                         f"of their own, so params.table cannot name one. The file has: {found}")
    if name is None:
        if len(having) == 1:
            return having[0]
        raise ValueError(f"{url}: {len(having)} of its tables have the columns {', '.join(NEEDED)}; set params.table "
                         f"to the one to draw, one of {names}. The file has: {found}")
    if name not in names:
        raise ValueError(f"params.table {name!r} is not a table of {url} with the columns {', '.join(NEEDED)}; "
                         f"those are {names}. The file has: {found}")
    return having[names.index(name)]


def _filaments(table: _Table, anchor: str, url: str) -> list[tuple[int, list[int], list[Point]]]:
    """(filament id as the file gives it, the lines of its rows, its points in row order) for every filament of the
    table, in file order. The points are in the table's own x and y, moved to the box centre for `anchor: corner`."""
    twice = sorted({c for c in table.columns if table.columns.count(c) > 1})
    if twice:
        raise ValueError(f"{url}: {table.describe()} names a column twice: {', '.join(twice[:SHOWN])}")
    need = NEEDED + ((WIDTH, HEIGHT) if anchor == "corner" else ())
    missing = [c for c in need if c not in table.columns]
    if missing:
        raise ValueError(f"{url}: params.anchor is 'corner', the point of a row being X + _Width / 2, Y + _Height / "
                         f"2, but {table.describe()} has no column {', '.join(missing)}; only anchor 'centre' reads it")
    at = [table.columns.index(c) for c in need]
    depth = table.columns.index(Z) if Z in table.columns else None
    out: list[tuple[int, list[int], list[Point]]] = []
    seen: dict[int, int] = {}                                   # filament id -> line of its first row
    for line, values in table.rows:
        if len(values) != len(table.columns):
            raise ValueError(f"{url} line {line}: {len(values)} values for the table's {len(table.columns)} columns: "
                             f"{' '.join(values)[:120]!r}")
        if depth is not None and _number(values[depth]) is not None:
            raise ValueError(f"{url} line {line}: {Z} is {values[depth][:30]}: a table of 3D positions (a tomogram's)"
                             ", and this snippet draws the filaments of one micrograph, which have no Z")
        numbers = [_number(values[i]) for i in at]
        if None in numbers:
            raise ValueError(f"{url} line {line}: {', '.join(need)} are not finite numbers: "
                             f"{[values[i][:30] for i in at]}")
        px, py, fid = float(numbers[0]), float(numbers[1]), float(numbers[2])
        if fid < 0 or fid != math.floor(fid):
            raise ValueError(f"{url} line {line}: {FILAMENT} is {values[at[2]][:30]}, not a whole number >= 0: it "
                             "numbers the filament a row belongs to")
        if anchor == "corner":
            w, h = float(numbers[3]), float(numbers[4])
            if w < 0 or h < 0:
                raise ValueError(f"{url} line {line}: a box of {WIDTH} {w:g} and {HEIGHT} {h:g} has no centre")
            px, py = px + w / 2, py + h / 2
        k = int(fid)
        if out and out[-1][0] == k:
            out[-1][1].append(line)
            out[-1][2].append((px, py))
        elif k in seen:
            raise ValueError(f"{url} line {line}: {FILAMENT} {k} again, after the rows of another filament (its "
                             f"first row is on line {seen[k]}); the rows of a filament are read in row order as its "
                             "points, so they must follow each other")
        else:
            seen[k] = line
            out.append((k, [line], [(px, py)]))
    return out


class _Lines:
    """zyx instance ids on one section: each filament's id within width / 2 pixels of its polyline, 0 elsewhere."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the table is read at open): the harness may search it whole

    def __init__(self, shape: tuple[int, int, int], voxel: dict[str, float] | None, ids: np.ndarray,
                 segments: np.ndarray, width: int) -> None:
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = voxel     # the micrograph's: the points are in its pixels
        self.dtype: np.dtype = np.dtype("uint16" if int(ids.max(initial=0)) <= 65535 else "uint32")
        # one row per stretch between two points of a filament: ax, ay, bx, by in columns and rows of the grid (a
        # filament of one point is one stretch of no length), with the label id of its filament; ids ascend
        self._ids, self._segments, self._width = ids, segments, width
        self.n_filaments = len(set(ids.tolist()))

    def _paint(self, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 (ends excluded). A pixel in reach of several filaments takes the nearest,
        and the lower id of two equally near. Each pixel is decided alone, from its own column and row, so a region
        reads as the same pixels of the whole array."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        half = self._width / 2
        m = half + 1                                             # reach of a line, and a pixel of slack for rounding
        s = self._segments
        if not len(s) or not out.size:
            return out
        near = np.flatnonzero((np.maximum(s[:, 0], s[:, 2]) >= x0 - m) & (np.minimum(s[:, 0], s[:, 2]) <= x1 + m)
                              & (np.maximum(s[:, 1], s[:, 3]) >= y0 - m) & (np.minimum(s[:, 1], s[:, 3]) <= y1 + m))
        stretches = [(int(self._ids[i]), *(float(v) for v in s[i])) for i in near.tolist()]
        for r0 in range(y0, y1, BAND) if stretches else ():
            r1 = min(r0 + BAND, y1)
            best = np.full((r1 - r0, x1 - x0), np.inf)          # squared distance to the pixel's filament
            lo, hi = r0 - m, r1 - 1 + m
            for k, ax, ay, bx, by in stretches:                  # ids ascend: the lower id first
                if max(ay, by) < lo or min(ay, by) > hi:
                    continue
                # the part of the stretch that pixels of these rows can be within reach of, and its columns
                if ay == by:
                    xa, xb = min(ax, bx), max(ax, bx)
                else:
                    ta, tb = sorted(((lo - ay) / (by - ay), (hi - ay) / (by - ay)))
                    ta, tb = max(ta, 0.0), min(tb, 1.0)
                    xa, xb = sorted((ax + ta * (bx - ax), ax + tb * (bx - ax)))
                ca, cb = max(x0, math.floor(xa - m)), min(x1, math.ceil(xb + m) + 1)
                ra, rb = max(r0, math.floor(min(ay, by) - m)), min(r1, math.ceil(max(ay, by) + m) + 1)
                if ca >= cb or ra >= rb:
                    continue
                dx, dy = np.arange(ca, cb) - ax, (np.arange(ra, rb) - ay)[:, None]
                ux, uy = bx - ax, by - ay
                length2 = ux * ux + uy * uy
                if length2 > 0:                                  # to the nearest point of the stretch, ends included
                    t = np.clip((dx * ux + dy * uy) / length2, 0.0, 1.0)
                    ex, ey = dx - t * ux, dy - t * uy
                    d = ex * ex + ey * ey
                else:
                    d = dx * dx + dy * dy
                rows, cols = slice(ra - r0, rb - r0), slice(ca - x0, cb - x0)
                take = (d <= half * half) & (d < best[rows, cols])
                best[rows, cols][take] = d[take]
                out[r0 - y0:r1 - y0][rows, cols][take] = k
        return out

    def read(self, region: dict[str, Index]) -> np.ndarray:
        nz, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in self.axes)
        planes, rows, cols = np.arange(nz)[z], np.arange(ny)[y], np.arange(nx)[x]    # an int out of range raises
        ys, xs = np.atleast_1d(rows), np.atleast_1d(cols)
        plane = np.zeros(rows.shape + cols.shape, self.dtype)
        if ys.size and xs.size:
            y0, x0 = int(ys.min()), int(xs.min())
            box = self._paint(y0, int(ys.max()) + 1, x0, int(xs.max()) + 1)
            plane = box[np.ix_(ys - y0, xs - x0)].reshape(rows.shape + cols.shape)
        if planes.ndim == 0:
            return plane
        return np.repeat(plane[None], planes.size, axis=0)      # the grid has one section: 0 or 1 planes


def _choice(params: dict, key: str, choices: tuple[str, ...], what: str) -> str:
    value = params.get(key)
    if not isinstance(value, str) or value not in choices:
        raise ValueError(f"params.{key} must be one of {list(choices)} ({what}), got {value!r}; the file does not "
                         "say, so the binding states it with its evidence")
    return value


def _span(values: list[float]) -> str:
    return f"{min(values):g}..{max(values):g}"


def open_array(src: Source, io: IO) -> Array:
    anchor = _choice(src.params, "anchor", ANCHORS,
                     "whether _CoordinateX/_CoordinateY of a row is the point itself or the corner of the _Width x "
                     "_Height box whose centre is the point")
    y_origin = _choice(src.params, "y_origin", Y_ORIGINS,
                       "whether Y counts from the first row the MRC stores or from its last")
    width = src.params.get("width", 1)
    if isinstance(width, bool) or not isinstance(width, int) or not 1 <= width <= WIDTH_MAX:
        raise ValueError(f"params.width must be a whole number of pixels from 1 to {WIDTH_MAX}, got {width!r}")
    name = src.params.get("table")
    if name is not None and not isinstance(name, str):
        raise ValueError(f"params.table must be the name of a data_ block as the file writes it (text), got {name!r}")
    if len(src.urls) != 2:
        raise ValueError("this snippet reads two urls, the CBOX table and the MRC micrograph whose pixels its "
                         f"coordinates are in, got {len(src.urls)}")
    heads = [(url, _head(io, url, 1024)) for url in src.urls]
    texts = [url for url, h in heads if _is_text(h)]
    grids = [(url, h) for url, h in heads if not _is_text(h)]
    if len(texts) != 1:
        raise ValueError(f"{len(texts)} of the two urls start as text; exactly one must, the CBOX table, and the "
                         "other must be the MRC micrograph the filaments were traced on: "
                         + ", ".join(f"{url} starts {h[:8]!r}" for url, h in heads))
    cbox, (micrograph, header) = texts[0], grids[0]
    (nz, ny, nx), voxel = _grid(header, micrograph)
    table = _pick(_tables(_head(io, cbox, TABLE_MAX + 1), cbox), name, cbox)
    if nz != 1:
        raise ValueError(f"{micrograph} has {nz} sections, and the rows of {cbox} have an X and a Y but no section: "
                         "this snippet draws the filaments of one micrograph on a grid of one section, and does not "
                         "decide which sections of a stack or tomogram they are in")
    filaments = _filaments(table, anchor, cbox)
    # A trace that leaves the micrograph is cut at its edge, which these files write as 0 and as nx or ny (one past
    # the last pixel), so a point may lie on the edge itself and no further.
    points = [(k, line, p) for k, lines, ps in filaments for line, p in zip(lines, ps)]
    outside = [p for p in points if not (0 <= p[2][0] <= nx and 0 <= p[2][1] <= ny)]
    if outside:
        k, line, (px, py) = outside[0]
        other = ""
        if WIDTH in table.columns and HEIGHT in table.columns:
            turned = ANCHORS[1 - ANCHORS.index(anchor)]
            try:
                again = [p for _, _, ps in _filaments(table, turned, cbox) for p in ps]
                other = (f" Read with anchor {turned!r} they span x {_span([p[0] for p in again])}, "
                         f"y {_span([p[1] for p in again])}.")
            except ValueError:
                pass
        raise ValueError(f"{cbox}: {len(outside)} of the {len(points)} points of data_{table.block} lie outside the "
                         f"{nx} x {ny} pixels (x, y) of {micrograph}, the first on line {line} (filament {k}): x "
                         f"{px:g}, y {py:g}. With anchor {anchor!r} the points span x "
                         f"{_span([p[2][0] for p in points])}, y {_span([p[2][1] for p in points])}, and a point of "
                         f"this micrograph lies in 0..{nx}, 0..{ny}.{other} Either anchor is wrong for this table or "
                         "the table is not in pixels of this micrograph (bind the micrograph it was traced on, at "
                         "the same binning)")
    if filaments and max(k for k, _, _ in filaments) + 1 > np.iinfo(np.uint32).max:
        raise ValueError(f"{cbox}: {FILAMENT} {max(k for k, _, _ in filaments)} plus 1 does not fit a uint32 id")
    ids: list[int] = []
    segments: list[tuple[float, float, float, float]] = []
    for k, _, ps in sorted(filaments, key=lambda f: f[0]):     # by id, so that the lower id is painted first
        if y_origin == "last_row":
            ps = [(px, ny - 1 - py) for px, py in ps]
        for a, b in zip(ps, ps[1:]) if len(ps) > 1 else [(ps[0], ps[0])]:
            ids.append(k + 1)                                   # the file's ids count from 0, and 0 is background
            segments.append((a[0], a[1], b[0], b[1]))
    return _Lines((nz, ny, nx), voxel, np.array(ids, np.int64), np.array(segments, np.float64).reshape(-1, 4), width)
