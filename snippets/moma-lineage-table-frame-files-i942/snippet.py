"""A label only: the cells of a MoMA lineage table (`<lane>_frames.txt`), marked on the grid of the lane's frame
files as `zyx` instance ids, one plane per frame.

MoMA (the Mother Machine Analyzer) tracks the cells of one growth lane of a mother machine through a time-lapse.
Its curated export, parsed to one table per lane, is tab-separated text: two comment lines that name the fields,
then one block per cell, a `>CELL` line followed by one row for every frame the cell lives in:

    #CELL lane_ID   cell_ID   parent_ID  daughter-type  first-frame  last-frame  type_of_end  genealogy
    #frame  vertical_top  vertical_botom  cell_num_in_lane  total_cell_in_lane  length(pixel)  ...
    >CELL pos_0_GL_01   0   -1   UNKNOWN   0   2   div   0:
    0   314   358   8   8   43.1   4179.7   1285.9   0
    1   313   357   8   8   20.1   4118.6   1487.6   0

A lane is a column of cells, so the table gives each cell a span of rows (`vertical_top` to `vertical_botom`,
both inside the cell) and no columns. The rows count from the top of the region MoMA tracked in, which starts
some rows below the top of the image; MoMA's own export of the lane, `ExportedCellStats_<lane>.csv`, states that
region in its header (`trackRegionInterval = [35,406]`), and the row of the image is the table's plus its first
number.

`urls` are the table, the lane's frame files (`<lane>_t<frame>_c<channel>.tif`, the files the paired raw reads,
as plain urls or globs; only their names and the header of the first are read) and, for the row offset, the
`ExportedCellStats_<lane>.csv` of the lane (its first block is read). A frame of the table is the file whose
number is one higher: MoMA counts the frames it loaded from 0 and names its files from 1.

A cell's rows hold `cell_ID + 1` (a `cell_ID` of 0 is a cell, and 0 is the label's background), over the whole
width of the image or over `params.width` columns about its centre. `read` paints the region it is asked for.
"""
import math
import re
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "moma-lineage-table-frame-files-i942"
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3, "micron": 1e3,
      "micrometer": 1e3, "mm": 1e6}                              # ImageJ length units
GLOB_CHARS = "*?["
FRAME = re.compile(r"^(?P<lane>.*)_t(?P<t>[0-9]+)(?:_c[0-9]+)?\.tiff?$", re.I)   # <lane>_t0001_c0001.tif
LANE_ID = re.compile(r"pos_?([0-9]+)_GL_?([0-9]+)", re.I)       # pos_0_GL_01 in the table, pos0_GL01 in a file name
STATS_NAME = re.compile(r"^ExportedCellStats_(?P<lane>.+)\.csv$")
TABLE_NAME = re.compile(r"^(?P<lane>.+)_frames\.txt$")
INTERVAL = re.compile(r"^trackRegionInterval\s*=\s*\[\s*([0-9]+)\s*,\s*([0-9]+)\s*\]\s*$", re.M)
HEIGHT = re.compile(r"^imageHeight\s*=\s*([0-9]+)\s*$", re.M)
TABLE_MAX = 64 << 20            # a row is about 60 bytes; more than this is not one lane's lineage
HEAD = 4096                     # bytes in which a file says what it is; the header of an ExportedCellStats csv
ID_MAX = 2**32 - 2              # cell_ID + 1 must fit uint32
LISTED = 30                     # runs of frames, or names, that an error lists at most
BOTTOM = ("vertical_botom", "vertical_bottom")                  # MoMA's spelling, and the word
READS = ("this snippet reads a MoMA lineage table (tab-separated text: the comment lines '#CELL lane_ID, cell_ID, "
         "parent_ID, ...' and '#frame, vertical_top, vertical_botom, ...', then for each cell a '>CELL' line and "
         "one row per frame), the frame files of its growth lane (<lane>_t<frame>_c<channel>.tif) and, for the row "
         "offset, MoMA's ExportedCellStats_<lane>.csv")
Index = int | slice


def _file(io: IO, url: str) -> BinaryIO:
    """The file, seekable: by range, or staged whole when ranges will not do."""
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range
        return open(io.fetch(url), "rb")


def _split(url: str) -> tuple[str, str | None]:
    """(container url, member or glob, or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    """The file's name without its folders: a zip member's, or a plain url's without its query."""
    container, member = _split(url)
    return (member if member is not None else container.partition("?")[0]).rsplit("/", 1)[-1]


def _some(names: list[str]) -> str:
    return ", ".join(names[:LISTED]) + (f", … ({len(names)} in all)" if len(names) > LISTED else "") or "none"


def _runs(values: list[int], width: int = 0) -> str:
    """Whole numbers as runs: '0..531' or '50, 99..101'; with a width, zero-padded as file names write them."""
    runs: list[str] = []
    values = sorted(set(values))
    first = last = values[0]
    for v in values[1:] + [None]:
        if v is not None and v == last + 1:
            last = v
            continue
        runs.append(f"{first:0{width}d}" if first == last else f"{first:0{width}d}..{last:0{width}d}")
        first = last = v
    return _some(runs)


def _whole(text: str) -> int | None:
    """A whole number written as an integer or as a decimal without a fraction ('12', '12.0'); else None."""
    try:
        value = float(text)
    except ValueError:
        return None
    return int(value) if math.isfinite(value) and value == math.floor(value) else None


def _lane_number(text: str) -> tuple[int, int] | None:
    """(position, growth lane) as a lane_ID or a file name writes them: pos_0_GL_01, Pos0_GL01."""
    found = LANE_ID.search(text)
    return (int(found.group(1)), int(found.group(2))) if found else None


def _voxel_size(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """The pixel size an ImageJ TIFF states (its unit, and pixels per unit in X/YResolution); None when the file
    does not say. A plain TIFF's resolution tags are a print resolution, and are not read. z counts frames."""
    meta = tif.imagej_metadata if tif.is_imagej else None
    if not meta or meta.get("unit") not in NM:
        return None
    out: dict[str, float] = {}
    tags = tif.pages[0].tags
    for a, tag in (("y", "YResolution"), ("x", "XResolution")):
        num, den = tags[tag].value if tag in tags else (0, 0)
        if num and den:
            out[a] = den / num * NM[meta["unit"]]
    return out or None


def _grid(io: IO, url: str) -> tuple[int, int, dict[str, float] | None]:
    """(rows, columns, voxel size) of a frame file, from its header: one grey page."""
    with _file(io, url) as fh:
        try:
            tif = tifffile.TiffFile(fh, name=_name(url))
        except tifffile.TiffFileError as e:
            raise ValueError(f"{url} is named like a frame file and is not a TIFF ({e}); {READS}") from None
        with tif:
            page = tif.pages[0]
            if len(tif.pages) != 1 or page.axes != "YX":
                raise ValueError(f"{url}: {len(tif.pages)} pages, the first of axes {page.axes!r} and shape "
                                 f"{tuple(page.shape)}; a frame file is one grey page, one frame of one channel of "
                                 "the lane (a lane saved as one stack of all its frames is another layout, which "
                                 "this snippet does not read)")
            return int(page.shape[0]), int(page.shape[1]), _voxel_size(tif)


class _Table:
    """One lane's lineage: for every row its frame, top and bottom (as the table writes them), cell_ID and line."""

    def __init__(self, text: str, url: str) -> None:
        self.url = url
        cell_names: list[str] | None = None
        row_names: list[str] | None = None
        lines = text.split("\n")
        for line in lines:
            if not line.startswith("#"):
                if line.strip():
                    break
                continue
            names = [n.strip() for n in line[1:].rstrip("\r").split("\t")]
            if names[0].startswith("CELL"):
                cell_names = [names[0][4:].strip()] + names[1:]
            elif names[0] == "frame":
                row_names = names
        offered = (f"its comment lines name {_some([repr(n[:40]) for n in cell_names or []])} for a cell and "
                   f"{_some([repr(n[:40]) for n in row_names or []])} for a row")
        bottom = next((n for n in BOTTOM if row_names and n in row_names), None)
        if (cell_names is None or row_names is None or "cell_ID" not in cell_names or "frame" not in row_names
                or "vertical_top" not in row_names or bottom is None):
            raise ValueError(f"{url}: the table does not start with the two comment lines that name its fields, "
                             "'#CELL lane_ID<TAB>cell_ID<TAB>...' and '#frame<TAB>vertical_top<TAB>vertical_botom"
                             f"<TAB>...', which this snippet reads the columns by; {offered}. {READS}")
        self.cell_names, self.row_names = cell_names, row_names
        id_at = cell_names.index("cell_ID")
        lane_at = cell_names.index("lane_ID") if "lane_ID" in cell_names else None
        at = [row_names.index(n) for n in ("frame", "vertical_top", bottom)]
        total_at = row_names.index("total_cell_in_lane") if "total_cell_in_lane" in row_names else None
        frames: list[int] = []
        tops: list[int] = []
        bottoms: list[int] = []
        ids: list[int] = []
        totals: list[int] = []
        numbers: list[int] = []
        lanes: dict[str, int] = {}
        seen: dict[int, int] = {}
        cell: int | None = None
        for number, line in enumerate(lines, 1):
            line = line.rstrip("\r")
            if not line.strip() or line.startswith("#"):
                continue
            fields = line.split("\t")
            if line.startswith(">"):
                if not fields[0].startswith(">CELL") or len(fields) != len(cell_names):
                    found = (f"a cell line is '>CELL <lane_ID>' and then the fields the '#CELL' comment names, "
                             f"{len(cell_names)} in all, separated by tabs; this one has {len(fields)}")
                else:
                    fields[0] = fields[0][5:].strip()
                    cell = _whole(fields[id_at])
                    if cell is None or not 0 <= cell <= ID_MAX:
                        found = f"its cell_ID {fields[id_at]!r} is not a whole number from 0 to {ID_MAX}"
                    elif cell in seen:
                        found = f"cell_ID {cell} has a block already, at line {seen[cell]}; an id names one cell"
                    else:
                        seen[cell] = number
                        if lane_at is not None:
                            lanes.setdefault(fields[lane_at], number)
                        continue
            elif cell is None:
                found = "a row before the first '>CELL' line belongs to no cell"
            elif len(fields) != len(row_names):
                found = (f"it has {len(fields)} tab-separated fields and the '#frame' comment names "
                         f"{len(row_names)}")
            else:
                frame, top, low = (_whole(fields[k]) for k in at)
                total = _whole(fields[total_at]) if total_at is not None else 0
                if frame is None or frame < 0:
                    found = f"its frame {fields[at[0]]!r} is not a whole number from 0"
                elif top is None or low is None or not 0 <= top <= low:
                    found = (f"its vertical_top {fields[at[1]]!r} and {bottom} {fields[at[2]]!r} are not two whole "
                             "numbers from 0, the top not below the bottom")
                elif total is None or total < 0:
                    found = f"its total_cell_in_lane {fields[total_at]!r} is not a whole number from 0"
                else:
                    totals.append(total)
                    frames.append(frame)
                    tops.append(top)
                    bottoms.append(low)
                    ids.append(cell)
                    numbers.append(number)
                    continue
            raise ValueError(f"{url} line {number}: {line.strip()[:160]!r}: {found}; {READS}")
        if not ids:
            raise ValueError(f"{url}: the comment lines and no row of any cell; {READS}")
        if len(lanes) > 1:
            raise ValueError(f"{url}: its cells are of {len(lanes)} lanes ({_some(sorted(lanes))}); a table is one "
                             "growth lane's, whose frames the label is painted on")
        self.lane: str | None = next(iter(lanes), None)
        self.n_cells = len(seen)
        self.frames = np.array(frames, np.int64)
        self.tops = np.array(tops, np.int64)
        self.bottoms = np.array(bottoms, np.int64)
        self.ids = np.array(ids, np.int64)
        self.totals = np.array(totals, np.int64)        # the cells MoMA counted in the lane at the row's frame
        self.counts_lane = total_at is not None
        self.lines = np.array(numbers, np.int64)
        order = np.lexsort((self.frames, self.ids))
        twice = np.flatnonzero((self.ids[order][1:] == self.ids[order][:-1])
                               & (self.frames[order][1:] == self.frames[order][:-1]))
        if twice.size:
            a, b = int(order[twice[0]]), int(order[twice[0] + 1])
            raise ValueError(f"{url}: cell_ID {int(self.ids[a])} has two rows at frame {int(self.frames[a])}, lines "
                             f"{int(self.lines[a])} and {int(self.lines[b])}; a cell is at one place of the lane at "
                             "a frame")
        # rows in the order of their frame, then of their top: neighbours in a lane are neighbours here
        order = np.lexsort((self.tops, self.frames))
        same = self.frames[order][1:] == self.frames[order][:-1]
        clash = np.flatnonzero(same & (self.tops[order][1:] <= self.bottoms[order][:-1]))
        if clash.size:
            a, b = int(order[clash[0]]), int(order[clash[0] + 1])
            raise ValueError(f"{url}: at frame {int(self.frames[a])} two rows share rows of the lane: line "
                             f"{int(self.lines[a])} (cell_ID {int(self.ids[a])}, {int(self.tops[a])} to "
                             f"{int(self.bottoms[a])}) and line {int(self.lines[b])} (cell_ID {int(self.ids[b])}, "
                             f"{int(self.tops[b])} to {int(self.bottoms[b])}); a pixel holds one id, so one of the "
                             f"two would be lost ({clash.size} such pairs in the table)")

    def short(self) -> np.ndarray:
        """The frames at which the table has fewer rows than the lane has cells (total_cell_in_lane): cells that
        MoMA counted there and the table does not list."""
        frames, listed = np.unique(self.frames, return_counts=True)
        most = np.maximum.reduceat(self.totals[np.argsort(self.frames, kind="stable")], np.cumsum(listed) - listed)
        return frames[listed < most]

    def covered(self, first_file: int, width: int) -> str:
        frames = np.unique(self.frames).tolist()
        whole = sorted(set(frames) - set(self.short().tolist()))
        return (f"{self.url} has rows at the frames {_runs(frames)} ({len(frames)} frames, {self.n_cells} cells, "
                f"{len(self.ids)} rows), which are the files _t{_runs([f + first_file for f in frames], width)}"
                + (f", and lists every cell of the lane (as many rows as total_cell_in_lane) at {len(whole)} of "
                   f"them, the frames {_runs(whole)}, the files _t{_runs([f + first_file for f in whole], width)}"
                   if self.counts_lane and whole else ""))


class _Lane:
    """zyx instance ids: plane k is the frame of the k-th file number; a cell's rows hold its value over the
    columns of the band, every other pixel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the table is read at open): the harness may search it whole

    def __init__(self, shape: tuple[int, int, int], voxel: dict[str, float] | None, dtype: np.dtype,
                 spans: list[np.ndarray], left: int, width: int) -> None:
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = voxel
        self.dtype: np.dtype = dtype
        self._spans = spans                     # per plane: (top row, bottom row, value) of each of its cells
        self._band = np.zeros(shape[2], bool)
        self._band[left:left + width] = True
        self.n_cells_marked = sum(len(s) for s in spans)

    def read(self, region: dict[str, Index]) -> np.ndarray:
        picks = [range(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]   # an int out of
        shape = tuple(len(p) for p in picks if isinstance(p, range))                             # range raises
        planes, rows, cols = (p if isinstance(p, range) else range(p, p + 1) for p in picks)
        out = np.zeros((len(planes), len(rows), len(cols)), self.dtype)
        if not out.size:
            return out.reshape(shape)
        band = self._band[np.asarray(cols)]
        if band.any():
            ids = np.zeros(self.shape[1], self.dtype)           # the id of each row of the lane at one frame
            for n, k in enumerate(planes):
                ids[:] = 0
                for top, low, value in self._spans[k].tolist():
                    ids[top:low + 1] = value
                out[n][:, band] = ids[np.asarray(rows)][:, None]
        return out.reshape(shape)


def _int_param(params: dict, name: str, lo: int, hi: int | None, what: str) -> int | None:
    value = params.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < lo or (hi is not None and value > hi):
        raise ValueError(f"params.{name} must be {what}, a whole number from {lo}"
                         + (f" to {hi}" if hi is not None else "") + f", got {value!r}")
    return value


def open_array(src: Source, io: IO) -> Array:
    first_file = _int_param(src.params, "first_file", 0, None, "the number in the name of the file of the table's "
                            "frame 0 (MoMA names its files from 1 and counts the frames it loaded from 0)")
    first_file = 1 if first_file is None else first_file
    offset = _int_param(src.params, "row_offset", 0, None, "the row of the image at which the table's vertical "
                        "position 0 lies (the first number of trackRegionInterval in MoMA's ExportedCellStats csv)")

    # the urls: frame files by their names, anything else by what it holds
    files: dict[str, None] = {}
    folders: dict[str, None] = {}
    for url in src.urls:
        container, member = _split(url)
        if member is not None and container.endswith("/") and any(ch in member for ch in GLOB_CHARS):
            folders[container] = None
        files.update(dict.fromkeys(io.expand(url)))
    frames: dict[int, str] = {}                 # file number -> its first file
    digits = 4
    lanes: dict[str, str] = {}                  # the lane a frame file's name carries -> one such file
    others: list[str] = []
    for url in files:
        named = FRAME.match(_name(url))
        if named is None:
            others.append(url)
            continue
        number = int(named.group("t"))
        if number not in frames:
            frames[number], digits = url, len(named.group("t"))
        lanes.setdefault(named.group("lane"), url)
    table: _Table | None = None
    stats: tuple[str, int | None, int, int] | None = None       # url, imageHeight, trackRegionInterval
    unknown: list[str] = []
    for url in others:
        with _file(io, url) as fh:
            head = fh.read(HEAD)
            start = head.lstrip(b"\xef\xbb\xbf\r\n\t ")
            if start.startswith((b"#CELL", b"#frame", b">CELL")) and table is None:
                data = head + fh.read(TABLE_MAX + 1 - len(head))
                if len(data) > TABLE_MAX:
                    raise ValueError(f"{url}: more than {TABLE_MAX} bytes, not one lane's lineage; {READS}")
                try:
                    table = _Table(data.decode("utf-8-sig"), url)
                except UnicodeDecodeError:
                    raise ValueError(f"{url}: not text: starts {data[:16]!r}; {READS}") from None
                continue
            text = head.decode("utf-8", "replace")
            interval = INTERVAL.search(text)
            if interval is not None and stats is None:
                height = HEIGHT.search(text)
                stats = (url, int(height.group(1)) if height else None, int(interval.group(1)),
                         int(interval.group(2)))
                continue
            unknown.append(f"{url} (starts {head[:24]!r})")
    urls = (f"{NAME}: the urls are one lineage table, the frame files of its lane (plain urls or globs; a frame "
            "file is named <lane>_t<frame>_c<channel>.tif or <lane>_t<frame>.tif) and at most one "
            f"ExportedCellStats csv; {READS}")
    if unknown or table is None or not frames:
        raise ValueError(f"{urls}. Got {len(frames)} frames in {len(files) - len(others)} frame files, "
                         f"{'a' if table else 'no'} table, {'an' if stats else 'no'} ExportedCellStats csv, and "
                         f"{len(unknown)} files that are none of these: {_some(unknown)}. Narrow a glob to the "
                         "frame files (*_t[0-9][0-9][0-9][0-9]_c[0-9][0-9][0-9][0-9].tif)")
    if len(lanes) > 1:
        raise ValueError(f"the frame files are of {len(lanes)} lanes (the part of the name before _t<frame>): "
                         f"{_some([repr(n) for n in sorted(lanes)])}; a label is one lane's. Narrow the urls to "
                         "one lane's folder")

    # one lane: the names of the three kinds of file, and the table's lane_ID
    lane = next(iter(lanes))
    for kind, url, pattern in (("table", table.url, TABLE_NAME),) + (
            (("ExportedCellStats csv", stats[0], STATS_NAME),) if stats else ()):
        named = pattern.match(_name(url))
        if named is not None and named.group("lane") != lane:
            raise ValueError(f"the {kind} {_name(url)} is of the lane {named.group('lane')!r} and the frame files "
                             f"of {lane!r} ({_name(lanes[lane])}): a lane's cells are marked on its own frames. "
                             f"Bind the {kind} of {lane}")
    theirs, ours = _lane_number(lane), _lane_number(table.lane or "")
    if theirs is not None and ours is not None and theirs != ours:
        raise ValueError(f"{table.url}: its cells are of the lane {table.lane!r} (position {ours[0]}, growth lane "
                         f"{ours[1]}) and the frame files of {lane!r} (position {theirs[0]}, growth lane "
                         f"{theirs[1]}): a lane's cells are marked on its own frames")

    numbers = sorted(frames)
    rows, cols, voxel = _grid(io, frames[numbers[0]])

    # where a row of the table lies in the image
    region = ""
    if stats is not None:
        url, height, start, end = stats
        region = f" ({_name(url)}: trackRegionInterval = [{start},{end}]" + (
            f", imageHeight = {height})" if height is not None else ")")
        if height is not None and height != rows:
            raise ValueError(f"{url} is of images {height} rows high (imageHeight) and the frame files have {rows} "
                             f"rows ({_name(frames[numbers[0]])}): the export is not of these frames")
        if offset is not None and offset != start:
            raise ValueError(f"params.row_offset is {offset} and {url} says the tracked region starts at row "
                             f"{start} (trackRegionInterval = [{start},{end}]); leave row_offset out, the csv "
                             "gives it")
        offset = start
        limit = end
    elif offset is None:
        found = [f"{folder}{n}" for folder in folders for n in io.list(folder) if STATS_NAME.match(n)]
        raise ValueError(
            "the row of the image at which the table's vertical position 0 lies is not known: MoMA counts "
            "vertical_top and vertical_botom from the top of the region it tracked in, which starts some rows "
            "below the top of the image and differs from lane to lane. Add the lane's ExportedCellStats_<lane>.csv "
            "to the urls (MoMA's own export, in the folder of the frame files; its header states "
            "'trackRegionInterval = [first,last]' and only its first block is read)"
            + (f": {_some(found)}" if found else "") + ", or set params.row_offset to that first number. "
            f"The frame files have {rows} rows and the table's positions run {int(table.tops.min())} to "
            f"{int(table.bottoms.max())}")
    else:
        limit = rows - 1
    lowest = int(np.argmax(table.bottoms))
    if int(table.bottoms[lowest]) + offset > limit:
        raise ValueError(f"{table.url} line {int(table.lines[lowest])}: cell_ID {int(table.ids[lowest])} at frame "
                         f"{int(table.frames[lowest])} ends at vertical position {int(table.bottoms[lowest])}, "
                         f"row {int(table.bottoms[lowest]) + offset} of the image with the row offset {offset}"
                         f"{region}, below the last row {limit} of "
                         + ("the tracked region" if stats else f"the {rows} rows of the frame files")
                         + ": the table's positions are not of these frames, or the offset is not theirs")

    # the columns a cell is marked over
    width = _int_param(src.params, "width", 1, cols, f"the number of columns marked about the centre of the "
                       f"image's {cols} columns")
    if width is None:
        width = cols
    elif (cols - width) % 2:
        raise ValueError(f"params.width is {width} and the frame files have {cols} columns: a band about the "
                         f"centre has as many columns on its left as on its right, so with {cols} columns the "
                         f"width is an {'odd' if cols % 2 else 'even'} number")

    # every plane is a frame the table has rows at
    wanted = np.array(numbers, np.int64) - first_file
    has = np.isin(wanted, table.frames)
    if not has.all():
        missing = [n for n, h in zip(numbers, has.tolist()) if not h]
        raise ValueError(f"the urls name {len(numbers)} frames (files _t{_runs(numbers, digits)}), and the table "
                         f"has no row at {len(missing)} of them: _t{_runs(missing, digits)}. "
                         f"{table.covered(first_file, digits)}, a frame of the table being the file whose number "
                         f"is {first_file} higher (params.first_file). A frame without rows was not tracked, "
                         "which is not a frame without cells, so it is no plane of the label: narrow the urls of "
                         "this label and of its raw to the frames the table covers")
    unlisted = src.params.get("unlisted_cells")
    if unlisted is not None and not isinstance(unlisted, bool):
        raise ValueError(f"params.unlisted_cells must be true or false, got {unlisted!r}: true takes the frames at "
                         "which the table lists fewer cells than the lane holds (total_cell_in_lane), the cells it "
                         "does not list being left as background")
    short = np.isin(wanted, table.short())
    if short.any() and not unlisted:
        partly = [n for n, h in zip(numbers, short.tolist()) if h]
        raise ValueError(f"at {len(partly)} of the {len(numbers)} frames the urls name, the table lists fewer cells "
                         f"than MoMA counted in the lane (fewer rows than their total_cell_in_lane): the files "
                         f"_t{_runs(partly, digits)}. A cell the table does not list would be background there. "
                         f"{table.covered(first_file, digits)}. Narrow the urls of this label and of its raw to "
                         "those, or set params.unlisted_cells to true to take the frames as the table has them")
    order = np.argsort(table.frames, kind="stable")
    starts = np.searchsorted(table.frames[order], wanted, "left")
    ends = np.searchsorted(table.frames[order], wanted, "right")
    marks = np.stack([table.tops + offset, table.bottoms + offset, table.ids + 1], 1)[order]
    spans = [marks[a:b] for a, b in zip(starts.tolist(), ends.tolist())]
    # the type of every frame of the same table: its largest cell_ID decides it, not the frames bound
    dtype = np.dtype("uint16" if int(table.ids.max()) + 1 <= 65535 else "uint32")
    return _Lane((len(numbers), rows, cols), voxel, dtype, spans, (cols - width) // 2, width)
