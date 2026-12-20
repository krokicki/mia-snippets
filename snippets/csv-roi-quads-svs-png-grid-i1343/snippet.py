"""The regions of interest (ROIs) of one slide in a CSV table of one row per ROI, each a quadrilateral given by
four corners in eight columns (top_left, top_right, bottom_left, bottom_right, x and y), as a label, yx.

Two urls in any order, told apart by their first bytes: the table, and the image whose grid the label is on.

- An Aperio SVS: the ROIs of the slide `slide_name`, each filled on the slide's full-resolution grid (the first
  page: ImageLength x ImageWidth, voxel size from the Aperio MPP) with its `roi_column` number
  (`rois: instance`, uint32) or with the 1-based position of its `class_column` value in `classes`
  (`rois: semantic`, uint8). The corners are full-resolution pixels, x right and y down, and may be turned by
  any angle: a pixel belongs to a ROI when its centre lies inside the quadrilateral. 0 is background; where
  two ROIs overlap the later row of the table is on top. Of the SVS only the first page's tags are read.
- A PNG that is one ROI cut out of its slide and resampled: the row `slide_name`, `roi_idx`, whose class
  (`rois: semantic`) fills the whole PNG grid. Of the PNG only the header is read.

The table is read whole at open; a read paints the ROIs its region touches and fetches nothing."""
import collections
import csv
import math
from io import StringIO
from typing import BinaryIO, Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "csv-roi-quads-svs-png-grid-i1343"
MODES = ("instance", "semantic")
TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
NAME_COLUMN, ROI_COLUMN = "slide_name", "roi_idx"
CORNER_COLUMNS = ["top_left_x", "top_left_y", "top_right_x", "top_right_y",
                  "bottom_left_x", "bottom_left_y", "bottom_right_x", "bottom_right_y"]
TABLE_MAX = 64 << 20    # bytes of the largest table read: a url that is neither image is read whole as the table
FEW, LISTED = 40, 1500  # a column with at most FEW distinct values, LISTED characters long, has them all in an error
BAND = 1024             # rows of a ROI painted at once
T = TypeVar("T")


def _span(key: int | slice, n: int) -> tuple[int, int, int | slice | np.ndarray]:
    """What `key` asks of an axis of length n: (lo, hi, index into [lo, hi)); an int index drops the axis."""
    if isinstance(key, slice):
        start, stop, step = key.indices(n)
        if step == 1:       # the usual box: [lo, hi) as it is, without a copy
            return start, max(stop, start), slice(None)
        idx = np.arange(n)[key]
        if idx.size == 0:
            return 0, 0, idx
        lo = int(idx.min())
        return lo, int(idx.max()) + 1, idx - lo
    k = int(key) + (n if key < 0 else 0)
    if not 0 <= k < n:
        raise IndexError(f"index {key} is outside an axis of length {n}")
    return k, k + 1, 0


def _pixels(lo: float, hi: float) -> tuple[int, int]:
    """The pixels [a, b) whose centres (index + 0.5) lie in [lo, hi)."""
    return math.ceil(lo - 0.5), math.ceil(hi - 0.5)


class _Quads:
    """Filled convex quadrilaterals on a (ny, nx) grid, yx. A pixel holds the value of the last quadrilateral
    (in table order) that its centre lies in; 0 where it lies in none."""

    def __init__(self, shape: tuple[int, int], quads: np.ndarray, values: np.ndarray, dtype: np.dtype,
                 voxel_size_nm: dict[str, float] | None):
        self._quads, self._values = quads, values       # (n, 4, 2): the corners in order around, as (x, y)
        ny, nx = shape
        self._boxes = np.array([(*_pixels(q[:, 1].min(), q[:, 1].max()), *_pixels(q[:, 0].min(), q[:, 0].max()))
                                for q in quads], np.int64).reshape(-1, 4)       # rows of y0, y1, x0, x1
        self._boxes = np.clip(self._boxes, 0, [ny, ny, nx, nx])
        self.axes, self.shape, self.dtype = "yx", shape, dtype
        self.voxel_size_nm = voxel_size_nm
        # both files were read at open, so a read fetches nothing and a whole plane costs only its memory. `plane`
        # lets the harness look over a plane that is small enough to hold for the few ROIs on it
        self.access = "plane"

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self.shape
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        b = self._boxes
        for k in np.flatnonzero((b[:, 0] < y1) & (b[:, 1] > y0) & (b[:, 2] < x1) & (b[:, 3] > x0)):
            ra, rb, ca, cb = max(int(b[k, 0]), y0), min(int(b[k, 1]), y1), max(int(b[k, 2]), x0), min(int(b[k, 3]), x1)
            cols = np.arange(ca, cb)
            for r in range(ra, rb, BAND):
                rows = np.arange(r, min(r + BAND, rb))
                first, after = _row_spans(self._quads[k], rows)
                inside = (cols >= first[:, None]) & (cols < after[:, None])
                out[r - y0:r - y0 + len(rows), ca - x0:cb - x0][inside] = self._values[k]
        if isinstance(yi, slice) and isinstance(xi, slice):
            return out
        return np.array(out[yi][..., xi])


def _row_spans(quad: np.ndarray, rows: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Per pixel row, the columns [first, after) whose centres lie inside the convex quadrilateral: the line
    through the row's centres crosses two of its edges (an edge holds its upper end and not its lower one, so a
    corner counts once), and the pixels between the crossings are inside."""
    yc = rows + 0.5
    lo, hi = np.full(len(rows), np.inf), np.full(len(rows), -np.inf)
    for i in range(4):
        (xa, ya), (xb, yb) = quad[i], quad[(i + 1) % 4]
        if ya == yb:
            continue
        hit = (yc >= min(ya, yb)) & (yc < max(ya, yb))
        x = xa + (yc[hit] - ya) * ((xb - xa) / (yb - ya))
        lo[hit], hi[hit] = np.minimum(lo[hit], x), np.maximum(hi[hit], x)
    crossed = np.isfinite(lo)
    first = np.where(crossed, np.ceil(np.where(crossed, lo, 0.0) - 0.5), 0).astype(np.int64)
    after = np.where(crossed, np.ceil(np.where(crossed, hi, 0.0) - 0.5), 0).astype(np.int64)
    return first, after


def _read(io: IO, url: str, use: Callable[[BinaryIO], T]) -> T:
    """`use(file)` on the url read by range, or, where ranges will not do (known at open or at the first read),
    on the whole file staged."""
    try:
        with io.open(url) as fh:
            return use(fh)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as fh:
            return use(fh)


def _mpp(description: str) -> float | None:
    """`MPP = <micrometres per pixel>` of an Aperio description ('header|key = value|...'); None when absent."""
    for item in description.split("|")[1:]:
        key, _, value = item.partition("=")
        if key.strip() == "MPP":
            try:
                mpp = float(value)
            except ValueError:
                return None
            return mpp if math.isfinite(mpp) and mpp > 0 else None
    return None


def _load(fh: BinaryIO, url: str) -> tuple[str, object]:
    """What one url is, by its first bytes: ('slide', ((ny, nx), voxel size)) for an Aperio SVS, of which only the
    first page's tags are read; ('png', (ny, nx)) from a PNG's header; ('table', its bytes) for anything else."""
    head = fh.read(24)
    fh.seek(0)
    if head[:4] in TIFF_MAGIC:
        with tifffile.TiffFile(fh) as tif:
            page = tif.pages[0]     # only this IFD is parsed: the full-resolution level
            description = getattr(page, "description", "") or ""
            if not description.startswith("Aperio"):
                raise ValueError(f"{url}: a TIFF, but not an Aperio SVS (its first page's description does not "
                                 f"start with 'Aperio': {description[:60]!r}); the grid of another TIFF was "
                                 "never tested here")
            shape = (int(page.imagelength), int(page.imagewidth))
        mpp = _mpp(description)
        return "slide", (shape, {"y": mpp * 1e3, "x": mpp * 1e3} if mpp else None)
    if head[:8] == PNG_SIGNATURE:
        width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
        if len(head) < 24 or head[12:16] != b"IHDR" or not width or not height:
            raise ValueError(f"{url}: a PNG without a valid IHDR header: {head!r}")
        return "png", (height, width)
    data = fh.read(TABLE_MAX + 1)
    if len(data) > TABLE_MAX:
        raise ValueError(f"{url}: neither a TIFF nor a PNG (first bytes {head[:8]!r}), and longer than the "
                         f"{TABLE_MAX} bytes a table is read up to")
    return "table", data


def _table(url: str, data: bytes) -> tuple[list[str], list[list[str]]]:
    """Header and rows (cells stripped) of a comma-separated table; every row has the header's number of cells."""
    try:
        rows = [r for r in csv.reader(StringIO(data.decode("utf-8-sig"), newline="")) if r]
    except (UnicodeDecodeError, csv.Error) as e:
        raise ValueError(f"{url}: neither a TIFF nor a PNG, and not a UTF-8 comma-separated table: {e}") from None
    if len(rows) < 2:
        raise ValueError(f"{url}: a table needs a header and at least one row; it starts {data[:60]!r}")
    for n, r in enumerate(rows[1:], 2):
        if len(r) != len(rows[0]):
            raise ValueError(f"{url}: row {n} has {len(r)} cells, the header {len(rows[0])}: not a comma-separated "
                             "table with one header row")
    return [h.strip() for h in rows[0]], [[c.strip() for c in r] for r in rows[1:]]


def _columns(header: list[str], rows: list[list[str]]) -> str:
    """What the table offers, for an error: each column with its values and their row counts when they are few,
    with their number and three examples otherwise."""
    parts = []
    for i, h in enumerate(header):
        held = collections.Counter(r[i] for r in rows)
        listed = ", ".join(f"{v!r}: {n}" for v, n in sorted(held.items())[:FEW])
        if len(held) <= FEW and len(listed) <= LISTED:
            parts.append(f"{h!r} ({listed})")
        else:
            parts.append(f"{h!r} ({len(held)} distinct values, e.g. {', '.join(repr(v) for v in list(held)[:3])})")
    return f"{len(rows)} rows and the columns (with each value's number of rows) " + "; ".join(parts)


def _column(params: dict, key: str, default: str | None, header: list[str], url: str, offers: str) -> int:
    """The index of the column the param `key` names (or `default`), which the header must hold exactly once."""
    name = params.get(key, default)
    if not isinstance(name, str) or header.count(name) != 1:
        said = f"params.{key} is {name!r}" if key in params else (
            f"params.{key} is not set" + (f" and its default {default!r}" if default else ""))
        raise ValueError(f"{said}: it must name one column of the table. {url} has {offers}")
    return header.index(name)


def _quad(cells: list[str], where: str) -> np.ndarray:
    """The corners of one row as (x, y) in order around the quadrilateral: top left, top right, bottom right,
    bottom left. The cells come as tl_x, tl_y, tr_x, tr_y, bl_x, bl_y, br_x, br_y."""
    try:
        v = [float(c) for c in cells]
    except ValueError:
        v = [math.nan]
    if not all(math.isfinite(x) for x in v):
        raise ValueError(f"{where}: the corner cells are not eight finite numbers: {cells}")
    quad = np.array([(v[0], v[1]), (v[2], v[3]), (v[6], v[7]), (v[4], v[5])], np.float64)
    step = np.roll(quad, -1, axis=0) - quad
    turn = step[:, 0] * np.roll(step, -1, axis=0)[:, 1] - step[:, 1] * np.roll(step, -1, axis=0)[:, 0]
    if not (np.all(turn > 0) or np.all(turn < 0)):
        raise ValueError(f"{where}: the corners top left {quad[0].tolist()}, top right {quad[1].tolist()}, bottom "
                         f"right {quad[2].tolist()}, bottom left {quad[3].tolist()} (x, y) do not go once around "
                         "a quadrilateral with four real corners: are params.corner_columns the right columns "
                         "in the order tl_x, tl_y, tr_x, tr_y, bl_x, bl_y, br_x, br_y?")
    return quad


def _classes(params: dict, at: int, header: list[str], rows: list[list[str]], url: str) -> dict[str, int]:
    """{value of the class column: its id}, id = 1-based position in params.classes, which must be exactly the
    values the column takes in the whole table, so that every slide of the table gets the same ids."""
    held = collections.Counter(r[at] for r in rows)
    offers = (f"{url} column {header[at]!r} holds {len(held)} values (with each one's number of rows): "
              + ", ".join(f"{v!r}: {n}" for v, n in sorted(held.items())[:300]))
    classes = params.get("classes")
    if "" in held:
        raise ValueError(f"{url}: column {header[at]!r} is empty in {held['']} rows, the first being row "
                         f"{next(n for n, r in enumerate(rows, 2) if not r[at])}; a ROI without a class was "
                         "never met here and is not given one")
    if (not isinstance(classes, list) or not classes
            or not all(isinstance(c, (str, int)) and not isinstance(c, bool) for c in classes)):
        raise ValueError("params.classes is required for rois: semantic: every value of the class column (strings "
                         f"or whole numbers) in class id order, the first being 1, got {classes!r}. {offers}")
    names = [str(c).strip() for c in classes]
    if len(names) > 255:
        raise ValueError(f"params.classes has {len(names)} entries; ids above 255 are not written")
    twice = sorted(n for n, k in collections.Counter(names).items() if k > 1)
    missing, unknown = sorted(set(held) - set(names)), sorted(set(names) - set(held))
    if twice or missing or unknown:
        raise ValueError("params.classes must be exactly the values of the class column, each once"
                         + (f"; named twice: {twice}" if twice else "")
                         + (f"; not named: {missing}" if missing else "")
                         + (f"; named but in no row: {unknown}" if unknown else "") + f". {offers}")
    return {name: i for i, name in enumerate(names, 1)}


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    if len(src.urls) != 2:
        raise ValueError(f"{NAME} reads two urls, the CSV table and the image its label is on (an Aperio SVS, or "
                         f"a PNG of one ROI), in any order, got {len(src.urls)}")
    loaded = [(url, *_read(io, url, lambda fh, url=url: _load(fh, url))) for url in src.urls]
    kinds = [kind for _, kind, _ in loaded]
    if kinds.count("table") != 1:
        raise ValueError(f"{NAME} reads one CSV table and one image (an Aperio SVS or a ROI PNG), got "
                         f"{kinds[0]} and {kinds[1]}: {list(src.urls)}")
    table_url, _, data = next(item for item in loaded if item[1] == "table")
    image_url, kind, grid = next(item for item in loaded if item[1] != "table")
    header, rows = _table(table_url, data)
    offers = _columns(header, rows)

    mode = p.get("rois")
    if mode not in MODES:
        raise ValueError(f"params.rois is required: 'instance' fills each ROI of a slide with its "
                         f"{p.get('roi_column', ROI_COLUMN)!r} number, 'semantic' fills it with the 1-based "
                         f"position of its class_column value in classes; got {mode!r}. {table_url} has {offers}")
    at_name = _column(p, "name_column", NAME_COLUMN, header, table_url, offers)
    at_roi = _column(p, "roi_column", ROI_COLUMN, header, table_url, offers)
    slide = p.get("slide_name")
    mine = [(n, r) for n, r in enumerate(rows, 2) if r[at_name] == slide]
    if not isinstance(slide, str) or not mine:
        names = list(dict.fromkeys(r[at_name] for r in rows))
        raise ValueError(f"params.slide_name is {slide!r}: it must be the {header[at_name]!r} value of the rows "
                         f"of the slide that {image_url} is, or is cut from, exactly as the table writes it (in "
                         "the table this was written for, the slide's file name without '.svs'). No row has it; "
                         f"a slide without ROIs cannot be told from a wrong name. {table_url} has {len(names)} "
                         f"{header[at_name]!r} values, e.g. {', '.join(repr(n) for n in names[:10])}")
    numbers = []
    for n, r in mine:
        if not r[at_roi].isascii() or not r[at_roi].isdigit() or int(r[at_roi]) < 1:
            raise ValueError(f"{table_url} row {n}: {header[at_roi]!r} is {r[at_roi]!r}, not a whole number from 1; "
                             f"is params.roi_column right? The table has {offers}")
        numbers.append(int(r[at_roi]))
    if len(set(numbers)) != len(numbers):
        raise ValueError(f"{table_url}: the rows of {slide!r} do not have distinct {header[at_roi]!r} values "
                         f"({numbers}), so they do not number its ROIs")

    ids: dict[str, int] = {}
    at_class = -1
    if mode == "semantic":
        at_class = _column(p, "class_column", None, header, table_url, offers)
        ids = _classes(p, at_class, header, rows, table_url)
    elif p.get("class_column") is not None or p.get("classes") is not None:
        raise ValueError("params.class_column and params.classes are for rois: semantic; rois: instance fills "
                         f"each ROI with its {header[at_roi]!r} number")
    held = ", ".join(f"{k}" + (f" ({r[at_class]})" if mode == "semantic" else "") for k, (_, r) in zip(numbers, mine))

    if kind == "png":       # one ROI, cut out and resampled: the whole image is the ROI
        ny, nx = grid
        number = p.get("roi_idx")
        if mode != "semantic":
            raise ValueError(f"{image_url} is a PNG, one ROI cut out of its slide: the whole image is that ROI, so "
                             "only rois: semantic (its class over the whole image) is read on it; rois: instance "
                             "is for the slide's SVS")
        if isinstance(number, bool) or not isinstance(number, int) or number not in numbers:
            raise ValueError(f"params.roi_idx is {number!r}: on a PNG it must be the {header[at_roi]!r} number of "
                             f"the ROI the PNG is (in the table this was written for, the n of the file name "
                             f"<slide_name>_roi_<n>.png). {slide!r} has the ROIs {held}")
        if p.get("corner_columns") is not None:
            raise ValueError("params.corner_columns is for a slide: a ROI PNG is filled whole")
        _, row = mine[numbers.index(number)]
        whole = np.array([[(0, 0), (nx, 0), (nx, ny), (0, ny)]], np.float64)
        return _Quads((ny, nx), whole, np.array([ids[row[at_class]]], np.uint8), np.dtype("uint8"), None)

    (ny, nx), voxel_size_nm = grid
    if p.get("roi_idx") is not None:
        raise ValueError(f"params.roi_idx picks the row of a ROI PNG; {image_url} is a slide, on which every ROI "
                         f"of {slide!r} is filled ({held})")
    corners = p.get("corner_columns", CORNER_COLUMNS)
    if (not isinstance(corners, list) or len(corners) != 8 or len(set(map(str, corners))) != 8
            or not all(isinstance(c, str) and header.count(c) == 1 for c in corners)):
        raise ValueError(f"params.corner_columns {'is ' + repr(corners) if 'corner_columns' in p else 'is not set'}"
                         f"{'' if 'corner_columns' in p else ' and its default ' + repr(CORNER_COLUMNS)}: it must "
                         "name eight different columns of the table, in the order top left x, top left y, top "
                         f"right x, top right y, bottom left x, bottom left y, bottom right x, bottom right y. "
                         f"{table_url} has {offers}")
    at_corners = [header.index(c) for c in corners]
    quads = []
    for (n, r), number in zip(mine, numbers):
        where = f"{table_url} row {n} ({slide}, ROI {number})"
        quad = _quad([r[i] for i in at_corners], where)
        cx, cy = quad.mean(axis=0)
        if not (0 <= cx < nx and 0 <= cy < ny):
            raise ValueError(f"{where}: the ROI's centre x {cx:.0f}, y {cy:.0f} lies outside the {nx} x {ny} "
                             f"(x by y) full-resolution grid of {image_url}: these are not this slide's pixels. "
                             f"Is that url the slide {slide!r}?")
        quads.append(quad)
    if mode == "semantic":
        values, dtype = np.array([ids[r[at_class]] for _, r in mine], np.uint8), np.dtype("uint8")
    else:
        if max(numbers) > np.iinfo(np.uint32).max:
            raise ValueError(f"{table_url}: {header[at_roi]!r} {max(numbers)} of {slide!r} does not fit a uint32 id")
        values, dtype = np.array(numbers, np.uint32), np.dtype("uint32")
    return _Quads((ny, nx), np.array(quads, np.float64).reshape(-1, 4, 2), values, dtype, voxel_size_nm)
