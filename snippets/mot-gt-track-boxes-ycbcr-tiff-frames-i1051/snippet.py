"""One sequence of a MOT (Multiple Object Tracking) folder: the frames `<sequence>/img1/<frame number>.tif(f)`
and the track table `<sequence>/gt/gt.txt`, members of a zip (or plain URLs).

The urls decide what is read:

- the table and the frames: the label. `gt.txt` has no header and one box per line,
  `<frame>,<id>,<bb_left>,<bb_top>,<bb_width>,<bb_height>,<conf>,<x>,<y>,<z>`: the frame is the number in the
  name of a frame file (`00001.tif` is frame 1), the box is in pixels of that frame (x across, y down, edges
  from 0 at the top left, fractional) and the id is the track's, the same cell through the frames. Every row's
  box is filled with its id on the z plane of its frame: `zyx`, an instance label whose ids follow a cell
  through z. The planes are the frame files in the order of the urls, which is the order a snippet that reads
  the frames stacks them in, and their height and width come from the TIFF header of the first frame. Where
  boxes overlap, a pixel takes the box whose centre is nearest.
- the frames alone: the raw, for the one layout that tifffile does not decode: single-page 8-bit YCbCr TIFFs
  with subsampled chroma in PackBits or uncompressed strips (ffmpeg's TIFF encoder writes them), whose chroma is
  neutral everywhere, that is, grey pictures stored as colour. A frame is returned as its luma samples as stored,
  `zyx` uint8. A frame with any colour raises.

`open_array` reads the table whole and the header of the first frame. `read` of a label paints from memory; `read`
of the raw unpacks, of each frame it is asked for, the strips that hold the rows asked for.
"""
import math
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, NamedTuple

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "mot-gt-track-boxes-ycbcr-tiff-frames-i1051"
FRAME_ENDS = (".tif", ".tiff")
SHOWN = 8                   # names, rows or values quoted in an error
OFFERED = 60                # folder patterns an error lists before it only counts the rest
COLUMNS = ("frame", "id", "bb_left", "bb_top", "bb_width", "bb_height", "conf")
CELLS = (7, 10)             # a MOT line has these 7 cells and up to 3 more (x, y, z or class, visibility)
NEUTRAL = 128               # the chroma code of no colour, where the file's ReferenceBlackWhite does not say
UNPACKED, PACKBITS = 1, 32773       # the TIFF compression codes read: uncompressed strips, PackBits
Region = dict[str, int | slice]


def _name(url: str) -> str:
    """The file name of a plain or member url: what follows its last `/` (or the `::` of a top-level member)."""
    return url.rsplit("/", 1)[-1].rsplit("::", 1)[-1]


def _some(items: list[str]) -> str:
    """The first SHOWN of a list, for an error."""
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _runs(numbers: list[int]) -> str:
    """Whole numbers as runs, for an error: 1..50, 52, 60..100."""
    runs: list[list[int]] = []
    for n in sorted(set(numbers)):
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return _some([str(a) if a == b else f"{a}..{b}" for a, b in runs])


def _offers(names: list[str]) -> str:
    """What a zip or directory offers this snippet, short enough for an error: its frame files (.tif, .tiff) and
    its tables (.txt) counted by folder."""
    count: Counter[str] = Counter()
    for n in names:
        folder, _, base = n.rpartition("/")
        end = "." + base.rpartition(".")[2].lower()
        if n.endswith("/") or n.startswith("__MACOSX/") or end not in FRAME_ENDS + (".txt",):
            continue
        count[f"{folder + '/' if folder else ''}*.{base.rpartition('.')[2]}"] += 1
    if not count:
        return "no .tif, .tiff or .txt file"
    lines = [f"{pattern} ({count[pattern]})" for pattern in sorted(count)]
    return ", ".join(lines[:OFFERED]) + (f" and {len(lines) - OFFERED} more" if len(lines) > OFFERED else "")


def _files(urls: tuple[str, ...], io: IO) -> list[str]:
    """The files the urls stand for: each url expanded (a glob's files sorted by name), in binding order."""
    files: list[str] = []
    for url in urls:
        try:
            files += io.expand(url)
        except ValueError as e:         # a glob that matches nothing: say what there is to match
            container = url.split("::", 1)[0]
            raise ValueError(f"{e}. {container} holds {_offers(io.list(container))}") from None
    if len(set(files)) != len(files):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return files


def _holds(page: tifffile.TiffPage, pages: int) -> str:
    """What a TIFF holds, for an error: its pages and the first page's layout."""
    cut = (f"tiles of {page.tilelength}x{page.tilewidth}" if page.is_tiled
           else f"strips of {page.rowsperstrip} row{'s' if page.rowsperstrip != 1 else ''}")
    sub = page.tags.get(530)
    chroma = f", chroma subsampling {tuple(sub.value)} (across, down)" if sub is not None else ""
    return (f"a TIFF of {pages} page{'s' if pages != 1 else ''}, the first {page.dtype} "
            f"{page.imagelength}x{page.imagewidth} (height x width), {page.bitspersample} bits a sample, "
            f"{page.samplesperpixel} sample{'s' if page.samplesperpixel != 1 else ''} a pixel"
            f"{', one plane per sample (planar)' if page.samplesperpixel > 1 and page.planarconfig == 2 else ''}, "
            f"photometric {page.photometric.name}{chroma}, compression {page.compression.name}, in {cut}")


@contextmanager
def _tiff(io: IO, url: str) -> Iterator[tuple[tifffile.TiffPage, int]]:
    """The first page of the TIFF at `url`, open for reading, and the file's number of pages. A file that can be
    read by range is read by range; a deflated zip member (or a server without Range) is staged whole."""
    handle: BinaryIO | None = None
    source: BinaryIO | Path
    try:
        handle = source = io.open(url)
    except NeedsFetch:
        source = io.fetch(url)
    try:
        with tifffile.TiffFile(source) as tif:
            page = tif.pages[0]
            if not isinstance(page, tifffile.TiffPage) or not page.imagelength or not page.imagewidth:
                raise ValueError(f"{url}: the first page of the TIFF states no height and width")
            yield page, len(tif.pages)
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url}: tifffile cannot read it as a TIFF ({e}); the frame urls must stand for TIFFs "
                         "only, so anchor the glob at the sequence's img1 folder (a bare '*.tif' also matches "
                         "macOS sidecars such as '__MACOSX/.../img1/._00001.tif')") from None
    finally:
        if handle is not None:
            handle.close()


# ---- the raw: grey frames stored as YCbCr with subsampled chroma ------------------------------------------------

class _Layout(NamedTuple):
    """What the frames of one array share."""
    height: int
    width: int
    across: int         # luma samples per chroma sample along a row (YCbCrSubSampling, horizontal)
    down: int           # and down a column (vertical)
    rows: int           # rows per strip

    def __str__(self) -> str:
        return (f"uint8 {self.height}x{self.width} (height x width), chroma subsampling "
                f"({self.across}, {self.down}), strips of {self.rows} rows")


def _layout(page: tifffile.TiffPage, pages: int, url: str) -> _Layout:
    """The layout of a frame this snippet reads as a raw; any other TIFF raises, saying what it holds."""
    sub = page.tags.get(530)
    across, down = (int(v) for v in sub.value) if sub is not None else (2, 2)    # TIFF 6.0: the default is 2, 2
    height, width = int(page.imagelength), int(page.imagewidth)
    rows = min(int(page.rowsperstrip), height)
    if (pages != 1 or page.photometric.name != "YCBCR" or page.samplesperpixel != 3 or page.bitspersample != 8
            or page.dtype != np.uint8 or page.planarconfig != 1 or page.is_tiled or page.imagedepth != 1
            or int(page.compression) not in (UNPACKED, PACKBITS) or across not in (1, 2, 4)
            or down not in (1, 2, 4)):
        raise ValueError(
            f"{url}: {_holds(page, pages)}. As a raw, {NAME} reads single-page 8-bit YCbCr TIFFs (photometric "
            "YCBCR, three samples a pixel, interleaved) in uncompressed or PackBits strips only: the frames that "
            "tifffile does not decode. Frames that are grey or RGB pages are another snippet's "
            "(tiff-grey-rgb-zip-glob-i400 reads a grey page, or an RGB page whose samples are equal, as zyx); "
            "their gt.txt is still this snippet's, bound with the same frame urls")
    if rows % down and rows < height:
        raise ValueError(f"{url}: {_holds(page, pages)}: strips of {rows} rows do not hold whole chroma rows "
                         f"(one for every {down} rows)")
    strips = -(-height // rows)
    if len(page.dataoffsets) != strips or len(page.databytecounts) != strips:
        raise ValueError(f"{url}: the TIFF lists {len(page.dataoffsets)} offsets and {len(page.databytecounts)} "
                         f"byte counts of strips where its tags make it {strips}")
    return _Layout(height, width, across, down, rows)


def _neutral(page: tifffile.TiffPage) -> tuple[float, float]:
    """The Cb and Cr codes that mean no colour: ReferenceBlackWhite's black of each, 128 where the tag is not
    there."""
    tag = page.tags.get(532)
    if tag is None:
        return NEUTRAL, NEUTRAL
    v = [float(x) for x in np.asarray(tag.value, dtype=np.float64).ravel()]
    if len(v) == 12:                                # six rationals as numerator, denominator
        v = [n / d if d else math.nan for n, d in zip(v[0::2], v[1::2])]
    if len(v) != 6:
        return NEUTRAL, NEUTRAL
    return v[2], v[4]


def _luma(page: tifffile.TiffPage, lay: _Layout, url: str, y0: int, y1: int) -> np.ndarray:
    """Rows y0..y1-1 of the frame's luma, all columns, unpacking only the strips that hold them. A strip is a run
    of data units, each the `across * down` luma samples of a block of pixels (row by row) and then the one Cb
    and the one Cr the block shares (TIFF 6.0 section 21); the blocks of a strip are stored row by row, and
    blocks that reach past the right or the lower edge are stored whole. Chroma other than neutral raises."""
    out = np.zeros((y1 - y0, lay.width), np.uint8)
    block = lay.across * lay.down
    across_blocks = -(-lay.width // lay.across)
    cb0, cr0 = _neutral(page)
    fh = page.parent.filehandle
    for strip in range(y0 // lay.rows, -(-y1 // lay.rows)):
        top = strip * lay.rows
        rows = min(lay.rows, lay.height - top)
        down_blocks = -(-rows // lay.down)
        count = int(page.databytecounts[strip])
        fh.seek(int(page.dataoffsets[strip]))
        data = fh.read(count)
        if not count or len(data) != count:
            raise ValueError(f"{url}: strip {strip} of the TIFF is {count} bytes at offset "
                             f"{int(page.dataoffsets[strip])}, of which the file holds {len(data)}")
        if int(page.compression) == PACKBITS:
            data = imagecodecs.packbits_decode(data)
        need = down_blocks * across_blocks * (block + 2)
        if len(data) < need:
            raise ValueError(f"{url}: strip {strip} of the TIFF unpacks to {len(data)} bytes where {rows} rows of "
                             f"{lay.width} pixels in data units of {block} luma samples, Cb and Cr are {need}")
        units = np.frombuffer(data, np.uint8, need).reshape(down_blocks, across_blocks, block + 2)
        coloured = (units[..., block] != cb0) | (units[..., block + 1] != cr0)
        if coloured.any():
            cb, cr = units[..., block], units[..., block + 1]
            raise ValueError(
                f"{url}: {int(coloured.sum())} of the {coloured.size} chroma samples of rows {top}.."
                f"{top + rows - 1} are not neutral (Cb holds {cb.min()}..{cb.max()}, Cr {cr.min()}..{cr.max()}, "
                f"neutral is {cb0:g} and {cr0:g}): a colour picture. {NAME} returns a YCbCr frame as its luma, "
                "which is the whole picture only where the chroma says no colour; it does not convert to RGB")
        luma = units[..., :block].reshape(down_blocks, across_blocks, lay.down, lay.across)
        luma = luma.transpose(0, 2, 1, 3).reshape(down_blocks * lay.down, across_blocks * lay.across)
        a, b = max(top, y0), min(top + rows, y1)
        out[a - y0:b - y0] = luma[a - top:b - top, :lay.width]
    return out


def _span(sel: int | slice, n: int) -> tuple[int, int, int | slice]:
    """The part [lo, hi) of an axis of length n that `sel` reads, and `sel` restated for that part alone."""
    if not isinstance(sel, slice):
        i = range(n)[sel]           # IndexError when out of range, like numpy
        return i, i + 1, 0
    r = range(n)[sel]
    if not len(r):
        return 0, 0, slice(0, 0)
    lo, hi = min(r[0], r[-1]), max(r[0], r[-1]) + 1
    return lo, hi, slice(r.start - lo, r.stop - lo if r.step > 0 else None, r.step)


class _Frames:
    axes = "zyx"                # z is there for one frame too: the frames of a sequence in the urls' order
    access = "plane"            # one file per plane; a deflated zip member is staged whole whatever the region
    voxel_size_nm = None        # the resolution tags of such files (72 dpi) are a print size
    dtype = np.dtype("uint8")

    def __init__(self, io: IO, urls: list[str], layout: _Layout):
        self._io, self._urls, self._layout = io, urls, layout
        self.shape = (len(urls), layout.height, layout.width)

    def read(self, region: Region) -> np.ndarray:
        z, y, x = (region.get(k, slice(None)) for k in "zyx")
        if not isinstance(z, slice):
            return self._plane(range(len(self._urls))[z], y, x)     # IndexError when out of range, like numpy
        planes = [self._plane(k, y, x) for k in range(len(self._urls))[z]]
        if planes:
            return np.stack(planes)
        blank = np.empty(self.shape[1:], self.dtype)[y, x]          # an empty z range, as numpy
        return np.empty((0, *blank.shape), self.dtype)

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """`[y, x]` of frame k; the file must be of the first frame's layout."""
        url = self._urls[k]
        y0, y1, ysel = _span(y, self._layout.height)
        with _tiff(self._io, url) as (page, pages):
            layout = _layout(page, pages, url)
            if layout[:2] != self._layout[:2]:
                raise ValueError(f"{url}: {layout}; the array's first frame ({self._urls[0]}) is {self._layout}. "
                                 "The frames of one array share height and width: bind the frames of one sequence")
            return _luma(page, layout, url, y0, y1)[ysel, x]


# ---- the label: the boxes of gt.txt -----------------------------------------------------------------------------

def _table(url: str, data: bytes) -> np.ndarray:
    """The table's lines as rows of numbers (frame, id, bb_left, bb_top, bb_width, bb_height, conf), checked."""
    says = (f"{NAME} reads a MOT track table without a header, one box per line: "
            f"{','.join(f'<{c}>' for c in COLUMNS)} and up to {CELLS[1] - CELLS[0]} more cells")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = ""
    lines = [(n, line) for n, line in enumerate(text.splitlines(), 1) if line.strip()]
    if not lines or "\0" in text:
        raise ValueError(f"{url} is not a text table (it starts {data[:8]!r}). {says}. The urls are the table "
                         f"(gt.txt) and the frames ({', '.join(FRAME_ENDS)})")
    rows = np.zeros((len(lines), len(COLUMNS)), np.float64)
    cells = 0
    for i, (n, line) in enumerate(lines):
        cell = [c.strip() for c in line.split(",")]
        try:
            rows[i] = [float(c) for c in cell[:len(COLUMNS)]]
        except ValueError:          # a word, an empty cell, or fewer cells than the columns
            rows[i] = math.nan
        if (not CELLS[0] <= len(cell) <= CELLS[1] or len(cell) != (cells or len(cell))
                or not np.isfinite(rows[i]).all()):
            raise ValueError(f"{url} line {n}: {line[:120]!r} is not {CELLS[0]} to {CELLS[1]} numbers separated "
                             f"by commas{f', {cells} as on the lines before' if cells else ''}. {says}")
        cells = len(cell)
    where = [f"line {lines[i][0]} {lines[i][1][:60]!r}" for i in
             np.flatnonzero((rows[:, :2] != np.floor(rows[:, :2])).any(axis=1) | (rows[:, 1] < 1)).tolist()]
    if where:
        raise ValueError(f"{url}: {len(where)} of the {len(rows)} lines have a frame that is no whole number or "
                         f"an id that is no whole number from 1: {_some(where)}. An id is a track's number and "
                         "fills its boxes (0 is background); a detection table (det.txt) has id -1 and no tracks")
    conf = Counter(rows[:, 6].tolist())
    if set(conf) != {1.0}:
        raise ValueError(f"{url}: the <conf> cell (the 7th) is 1 on the boxes of a ground-truth table that count; "
                         "this table has "
                         f"{', '.join(f'{v:g} (on {n} of its lines)' for v, n in sorted(conf.items()))}. "
                         "Which of them to draw is not decided here: the tested tables have 1 only")
    where = [f"line {lines[i][0]} {lines[i][1][:60]!r}" for i in
             np.flatnonzero((rows[:, 4] <= 0) | (rows[:, 5] <= 0)).tolist()]
    if where:
        raise ValueError(f"{url}: {len(where)} of the {len(rows)} lines have a box without width or height: "
                         f"{_some(where)}")
    return rows


def _frame_numbers(frames: list[str]) -> dict[int, int]:
    """The plane of each frame number: a frame file is named by its number (`00001.tif` is frame 1)."""
    plane_at: dict[int, int] = {}
    for z, url in enumerate(frames):
        stem = _name(url).rpartition(".")[0]
        if not (stem.isascii() and stem.isdecimal()):
            raise ValueError(f"{url}: the frame files of a MOT sequence are named by their frame number "
                             "(img1/00001.tif is frame 1 of gt.txt), and this name is no number; the frame urls "
                             f"stand for {_some([_name(u) for u in frames])}")
        other = plane_at.setdefault(int(stem), z)
        if other != z:
            raise ValueError(f"{frames[other]} and {url} are both frame {int(stem)}; a table is of the frames of "
                             "one sequence, so anchor the glob at one img1 folder")
    return plane_at


class _Tracks:
    """Filled boxes on the planes of a stack, each plane a (ny, nx) grid. A pixel holds the id of the box of its
    plane whose centre is nearest among those that cover it; 0 where none does. Of boxes at the same distance the
    smaller one stays, and of those the one on the later line."""
    axes = "zyx"                # as the frames: z is there for one frame too
    voxel_size_nm = None        # a table of pixel boxes states no pixel size
    access = "plane"            # the boxes are in memory after open: a whole plane costs no more than a part of it

    def __init__(self, n_planes: int, grid: tuple[int, int], plane_of: np.ndarray, boxes: np.ndarray,
                 centres: np.ndarray, ids: np.ndarray):
        self.shape = (n_planes, *grid)
        self.dtype = np.dtype("uint16" if int(ids.max()) <= np.iinfo(np.uint16).max else "uint32")
        self._planes: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}    # plane: boxes, centres, ids
        for z in np.unique(plane_of).tolist():
            at = np.flatnonzero(plane_of == z)
            b = boxes[at]
            # largest first, table order among equals: the later of two at one distance is the one that stays
            order = at[np.argsort(-(b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1]), kind="stable")]
            self._planes[z] = (boxes[order], centres[order], ids[order])

    def _plane(self, z: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0:y1 and columns x0:x1 of plane z."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        if z not in self._planes:
            return out
        nearest = np.full(out.shape, np.inf)        # squared distance to the centre of the box a pixel holds
        b, centres, ids = self._planes[z]
        for k in np.flatnonzero((b[:, 0] < y1) & (b[:, 2] > y0) & (b[:, 1] < x1) & (b[:, 3] > x0)).tolist():
            ya, xa = max(int(b[k, 0]), y0), max(int(b[k, 1]), x0)
            yb, xb = min(int(b[k, 2]), y1), min(int(b[k, 3]), x1)
            # a pixel's place is its centre, half a pixel in from its edges: the distance does not depend on the
            # region that is read
            d = (((np.arange(ya, yb) + 0.5 - centres[k, 0]) ** 2)[:, None]
                 + (np.arange(xa, xb) + 0.5 - centres[k, 1]) ** 2)
            part = (slice(ya - y0, yb - y0), slice(xa - x0, xb - x0))
            wins = d <= nearest[part]
            out[part][wins] = ids[k]
            nearest[part][wins] = d[wins]
        return out

    def read(self, region: Region) -> np.ndarray:
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        zs, rows, cols = (np.atleast_1d(a) for a in asked)
        out = np.zeros((len(zs), len(rows), len(cols)), self.dtype)
        if out.size:
            y0, y1, x0, x1 = int(rows.min()), int(rows.max()) + 1, int(cols.min()), int(cols.max()) + 1
            for i, z in enumerate(zs.tolist()):
                if z in self._planes:
                    out[i] = self._plane(z, y0, y1, x0, x1)[np.ix_(rows - y0, cols - x0)]
        return out[tuple(0 if a.ndim == 0 else slice(None) for a in asked)]


def _tracks(table_url: str, frames: list[str], io: IO) -> _Tracks:
    plane_at = _frame_numbers(frames)
    try:
        with io.open(table_url) as fh:
            data = fh.read()
    except NeedsFetch:
        data = io.fetch(table_url).read_bytes()
    rows = _table(table_url, data)

    # each row's plane: the frame file whose name is the row's frame number
    plane_of = np.array([plane_at.get(int(f), -1) for f in rows[:, 0].tolist()], np.int64)
    if (plane_of < 0).any():
        missing = rows[plane_of < 0, 0].astype(np.int64).tolist()
        raise ValueError(f"{table_url}: {len(missing)} of the {len(rows)} lines are of frames that the frame urls "
                         f"do not stand for: frames {_runs(missing)}. The urls stand for {len(frames)} frame files, "
                         f"numbered {_runs(list(plane_at))} ({_name(frames[0])} is the first). A frame is the "
                         "number in a file's name, and every line must be on a plane of the array: bind the "
                         "table with all the frames of its own sequence (its img1 folder)")

    # the grid: the first frame's, as the frames' reader takes it
    with _tiff(io, frames[0]) as (page, _):
        ny, nx = int(page.imagelength), int(page.imagewidth)

    # each row's box on it. A pixel is in a box when its centre is: column c when bb_left <= c + 0.5 < bb_left +
    # bb_width, and so the rows; a box over the edge of the plane keeps its part on the plane
    left, top, width, height = rows[:, 2], rows[:, 3], rows[:, 4], rows[:, 5]
    ya, xa, yb, xb = (np.ceil(v - 0.5).astype(np.int64) for v in (top, left, top + height, left + width))
    boxes = np.stack([np.maximum(ya, 0), np.maximum(xa, 0), np.minimum(yb, ny), np.minimum(xb, nx)], axis=1)
    off = np.flatnonzero((boxes[:, 2] <= boxes[:, 0]) | (boxes[:, 3] <= boxes[:, 1]))
    if len(off):
        where = [f"frame {int(rows[i, 0])} id {int(rows[i, 1])} (left {left[i]:g}, top {top[i]:g}, width "
                 f"{width[i]:g}, height {height[i]:g})" for i in off.tolist()]
        raise ValueError(f"{table_url}: {len(off)} of the {len(rows)} boxes hold no pixel of the {ny} x {nx} "
                         f"(height x width) plane that the header of {frames[0]} states: {_some(where)}. The "
                         f"table's boxes span columns {left.min():g}..{(left + width).max():g} and rows "
                         f"{top.min():g}..{(top + height).max():g}; a box is in pixels of the frame files, so "
                         "this table is not of these frames")
    if rows[:, 1].max() > np.iinfo(np.uint32).max:
        raise ValueError(f"{table_url}: the id {rows[:, 1].max():.0f} is more than a uint32 label holds")
    centres = np.stack([top + height / 2, left + width / 2], axis=1)
    return _Tracks(len(frames), (ny, nx), plane_of, boxes, centres, rows[:, 1].astype(np.int64))


def open_array(src: Source, io: IO) -> Array:
    files = _files(src.urls, io)
    frames = [u for u in files if _name(u).lower().endswith(FRAME_ENDS)]
    tables = [u for u in files if not _name(u).lower().endswith(FRAME_ENDS)]
    if not frames or len(tables) > 1:
        raise ValueError(f"{NAME} reads the frames of one MOT sequence (urls that stand for its "
                         "'<sequence>/img1/<frame number>.tif' or '.tiff' files, e.g. a glob over a zip's members "
                         "'<zip url>::<sequence>/img1/*.tif') as a raw, and its track table with the same frame "
                         "urls ('<zip url>::<sequence>/gt/gt.txt' and that glob) as a label. Got "
                         f"{len(frames)} frame files and {len(tables)} other files"
                         f"{': ' + _some(tables) if tables else ''}")
    if tables:
        return _tracks(tables[0], frames, io)
    with _tiff(io, frames[0]) as (page, pages):
        layout = _layout(page, pages, frames[0])
    return _Frames(io, frames, layout)
