"""One JPEG image, or one of the tile tables AMFinder keeps for it, painted on the image's pixel grid.

AMFinder (amf, amfbrowser) cuts an image X.jpg into square tiles from its top left corner and stores what was
annotated in X.zip beside it: `settings.json` gives the tile edge in pixels ({"tile_edge": 126}), and each table
(`col.tsv`, `myc.tsv`) is tab-separated with a header `row`, `col` and one 0/1 column per class, one line per
annotated tile.

With one url, the JPEG, the array is the image (a colour JPEG's samples are the c axis). With two urls, the JPEG
and `<its zip>::<table>.tsv`, it is a label on the image's grid: the pixels of tile (row, col), rows
[row * edge, (row + 1) * edge) and columns [col * edge, (col + 1) * edge), hold

- with `params.classes`, the 1-based position in `classes` of the class column that is 1 in the tile's line
  (a table with exactly one class per tile, like col.tsv);
- with `params.column`, 1 where that column is 1 (a table where a tile may have several, like myc.tsv).

Tiles without a line, and the strip right of and below the last whole tile, are 0.

`open_array` reads the image's frame header (nothing is decoded) and, for labels, the table and settings.json.
`read` decodes the image; a label region is made from the table alone.
"""
import csv
import json
import re

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MAX_CLASSES = 255           # ids are uint8, 0 is "no line for this tile"
HEAD = 1 << 16              # bytes read at a time while looking for the frame header
SETTINGS = "settings.json"
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
# settings.json as amfbrowser wrote it in one zip: a Python dict's repr, {'tile_edge': 40}, which is not JSON
EDGE = re.compile(r"""(['"])tile_edge\1\s*:\s*(\d+)\s*[,}]""")


def _frame(data: bytes, name: str, whole: bool) -> tuple[int, int, int] | None:
    """(Y, X, samples) from the start-of-frame segment of a JPEG's first bytes; None when `data` ends before it
    and is not the `whole` file. Nothing is decoded."""
    if data[:2] != b"\xff\xd8":
        raise ValueError(f"{name} is not a JPEG (starts {data[:4]!r})")
    pos = 2
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xFF:                              # a fill byte before the marker
            pos += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:    # markers without a length
            pos += 2
            continue
        if marker in SOF:
            if pos + 10 > len(data):
                break
            bits, ny, nx, ns = (data[pos + 4], int.from_bytes(data[pos + 5:pos + 7], "big"),
                                int.from_bytes(data[pos + 7:pos + 9], "big"), data[pos + 9])
            if bits != 8 or ns not in (1, 3) or ny == 0 or nx == 0:
                raise ValueError(f"{name}: a {bits}-bit JPEG of {ny}x{nx} with {ns} samples; this snippet reads "
                                 "8-bit grey and three-sample JPEGs only")
            return ny, nx, ns
        if marker == 0xDA:                              # a scan before any frame header
            raise ValueError(f"{name}: no JPEG start-of-frame segment before the first scan")
        pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    if whole:
        raise ValueError(f"{name}: no JPEG start-of-frame segment found")
    return None


def _header(url: str, io: IO) -> tuple[int, int, int]:
    """(Y, X, samples) of the JPEG at `url`, from as few of its first bytes as hold the frame header (an ICC
    profile or a thumbnail may come first). By range where the file can be read so, else from the staged file."""
    try:
        fh = io.open(url)
    except NeedsFetch:
        fh = open(io.fetch(url), "rb")
    with fh:
        data = b""
        while True:
            more = fh.read(HEAD)
            data += more
            frame = _frame(data, url, not more)
            if frame is not None:
                return frame


class _Image:
    """The image at one url: [c]yx, uint8."""
    access = "plane"            # one file: any region costs fetching and decoding the whole image
    voxel_size_nm = None        # neither the JPEG nor AMFinder's zip gives a pixel size
    dtype = np.dtype("uint8")
    # The last image decoded by any array of this snippet. One slot for all of them, so a binding with one array
    # per image holds one decoded image (3 bytes a pixel), not one per array it has read.
    _last: tuple[str, np.ndarray] | None = None

    def __init__(self, url: str, io: IO, ny: int, nx: int, ns: int):
        self._url, self._io = url, io
        self._file_shape = (ny, nx) if ns == 1 else (ny, nx, ns)
        self.axes = "yx" if ns == 1 else "cyx"
        self.shape = (ny, nx) if ns == 1 else (ns, ny, nx)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        img = self._decoded()
        if img.ndim == 3:
            img = np.moveaxis(img, 2, 0)                # a view: (Y, X, 3) as (c, Y, X)
        return img[tuple(region.get(a, slice(None)) for a in self.axes)]

    def _decoded(self) -> np.ndarray:
        last = _Image._last
        if last is not None and last[0] == self._url:
            return last[1]
        _Image._last = None                             # let the previous image go before decoding the next
        data = self._io.fetch(self._url).read_bytes()
        if data[:2] != b"\xff\xd8":
            raise ValueError(f"{self._url} is not a JPEG (starts {data[:4]!r})")
        img = np.asarray(imagecodecs.jpeg_decode(data))     # libjpeg: baseline and progressive
        if img.shape != self._file_shape or img.dtype != self.dtype:
            raise ValueError(f"{self._url}: decoded as {img.dtype} {img.shape}, not the uint8 {self._file_shape} "
                             "of its frame header")
        _Image._last = (self._url, img)
        return img


class _Tiles:
    """The value of every pixel's tile: yx, uint8, made from the tile grid on each read."""
    # A region costs nothing after open, whatever its size. Reported as `plane`, the unit of the image it pairs
    # with, so that the harness looks for annotated tiles over the whole label instead of testing only the box it
    # drew: a structure may be on a few percent of an image's tiles, and such boxes are nearly always empty.
    access = "plane"
    voxel_size_nm = None
    axes = "yx"
    dtype = np.dtype("uint8")

    def __init__(self, ny: int, nx: int, edge: int, grid: np.ndarray):
        self.shape = (ny, nx)
        self._edge = edge
        self._grid = grid       # (ceil(ny / edge), ceil(nx / edge)): value per tile, 0 without a line

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        rows = np.arange(self.shape[0])[region.get("y", slice(None))] // self._edge     # IndexError as numpy
        cols = np.arange(self.shape[1])[region.get("x", slice(None))] // self._edge
        return self._grid[rows][..., cols]


def _whole(text: str) -> int | None:
    """The whole number >= 0 that `text` writes ('84' or '84.0'), else None."""
    try:
        value = float(text)
    except ValueError:
        return None
    return int(value) if value.is_integer() and value >= 0 else None    # nan and inf are not integers


def _tile_edge(data: bytes, name: str) -> int:
    """`tile_edge` of a settings.json: JSON, or the Python dict repr amfbrowser wrote in its place."""
    text = data.decode("utf-8-sig", "replace")
    try:
        doc = json.loads(text)
        edge = doc.get("tile_edge") if isinstance(doc, dict) else None
    except ValueError:
        found = EDGE.search(text)
        edge = int(found.group(2)) if found else None
    if isinstance(edge, bool) or not isinstance(edge, int) or edge < 1:
        raise ValueError(f"{name} does not give the tile edge as a whole number of pixels under 'tile_edge'; it "
                         f"holds {text[:200]!r}")
    return edge


def _table(data: bytes, name: str) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """(header, [(line number, cells)]) of a tab-separated table, blank lines dropped."""
    lines = list(csv.reader(data.decode("utf-8-sig").splitlines(), delimiter="\t"))
    header = [h.strip() for h in lines[0]] if lines else []
    if header.count("row") != 1 or header.count("col") != 1 or len(set(header)) != len(header) or len(header) < 3:
        raise ValueError(f"{name} is not a tile table: its first line must name `row`, `col` and the class "
                         f"columns, tab-separated and each once; it reads {header}")
    rows = [(n, cells) for n, cells in enumerate(lines[1:], start=2) if any(cell.strip() for cell in cells)]
    for n, cells in rows:
        if len(cells) != len(header):
            raise ValueError(f"{name} line {n}: {len(cells)} fields, the header has {len(header)}")
    return header, rows


def _grid(header: list[str], rows: list[tuple[int, list[str]]], name: str, ny: int, nx: int, edge: int,
          classes: list[str] | None, column: str | None) -> np.ndarray:
    """The table as a value per tile, shape (ceil(ny / edge), ceil(nx / edge)); 0 where no line names the tile."""
    offered = [h for h in header if h not in ("row", "col")]
    several = sum(1 for _, cells in rows if sum(cells[header.index(k)].strip() in ("1", "1.0") for k in offered) > 1)
    kind = (f"{several} of its {len(rows)} lines set several of them, so a tile has no single class id: give "
            f"params.column, one of {offered}, for the mask of that column" if several else
            f"each of its {len(rows)} lines sets at most one of them: give params.classes, these names in class "
            f"id order (e.g. {offered}), for class ids, or params.column, one of them, for its mask")
    if (classes is None) == (column is None):
        raise ValueError(f"a tile label takes exactly one of params.classes and params.column, got classes "
                         f"{classes!r}, column {column!r}. {name} has the class columns {offered}; {kind}")
    if column is not None and column not in offered:
        raise ValueError(f"params.column {column!r} is not a class column of {name}, which has {offered}")
    if classes is not None and sorted(classes) != sorted(offered):
        raise ValueError(f"params.classes {classes} must name every class column of {name} once, in class id "
                         f"order; the table has {offered}. For one column's mask give params.column instead")
    r, c = header.index("row"), header.index("col")
    at = [header.index(k) for k in (classes if classes is not None else [column])]
    grid = np.zeros((-(-ny // edge), -(-nx // edge)), np.uint8)
    seen: set[tuple[int, int]] = set()
    for line, cells in rows:
        row, col = _whole(cells[r]), _whole(cells[c])
        if row is None or col is None:
            raise ValueError(f"{name} line {line}: row {cells[r]!r}, col {cells[c]!r} are not whole numbers >= 0")
        if (row + 1) * edge > ny or (col + 1) * edge > nx:
            raise ValueError(f"{name} line {line}: tile row {row}, col {col} of {edge} pixels ends at y "
                             f"{(row + 1) * edge}, x {(col + 1) * edge}, outside the {ny}x{nx} image (height x "
                             f"width); the table or the tile_edge of its {SETTINGS} is not this image's")
        if (row, col) in seen:
            raise ValueError(f"{name} line {line}: a second line for tile row {row}, col {col}")
        seen.add((row, col))
        flags = [_whole(cells[k]) for k in at]
        if any(f not in (0, 1) for f in flags):
            raise ValueError(f"{name} line {line}: cells {[cells[k] for k in at]} are not all 0 or 1; this "
                             "snippet paints annotations, not the probabilities of a predictions table")
        if sum(flags) > 1:
            raise ValueError(f"{name} line {line}: tile row {row}, col {col} has several classes set "
                             f"({[k for k, f in zip(classes or [], flags) if f]}); a tile takes one class id. "
                             f"{kind}")
        if sum(flags) == 1:
            grid[row, col] = flags.index(1) + 1
    return grid


def _ext(url: str) -> str:
    return url.rpartition(".")[2].lower()


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    classes, column = p.get("classes"), p.get("column")
    urls = list(src.urls)
    images = [u for u in urls if "::" not in u and _ext(u) in ("jpg", "jpeg")]
    tables = [u for u in urls if "::" in u and _ext(u) == "tsv"]
    if len(urls) == 1 and len(images) == 1:
        if classes is not None or column is not None:
            raise ValueError("params.classes and params.column apply to a tile table only: give the table's url, "
                             "<image without its extension>.zip::col.tsv or ::myc.tsv, after the image's, or drop "
                             "them to read the image")
        return _Image(images[0], io, *_header(images[0], io))
    if len(urls) != 2 or len(images) != 1 or len(tables) != 1:
        raise ValueError("an image array takes one url, the .jpg or .jpeg file; a tile label array takes two, "
                         f"that image and <its zip>::<table>.tsv; got {urls}")
    if classes is not None and not (isinstance(classes, list) and classes and len(classes) <= MAX_CLASSES
                                    and len(set(map(str, classes))) == len(classes)
                                    and all(isinstance(k, str) and k for k in classes)):
        raise ValueError(f"params.classes must be a list of 1 to {MAX_CLASSES} distinct column names, got "
                         f"{classes!r}")
    if column is not None and not (isinstance(column, str) and column):
        raise ValueError(f"params.column must be one column name, got {column!r}")
    image, table = images[0], tables[0]
    archive, _, member = table.partition("::")
    if archive != image[:image.rindex(".")] + ".zip":
        raise ValueError(f"{table} is not a table of {image}: AMFinder keeps the annotations of X.jpg in X.zip "
                         f"beside it, here {image[:image.rindex('.')]}.zip")
    names = io.list(archive)
    offered = sorted(n for n in names if _ext(n) == "tsv")
    if member not in names:
        raise ValueError(f"{archive} has no member {member!r}; its tables are {offered} (col.tsv and myc.tsv hold "
                         "annotations, predictions/ a model's probabilities)")
    if SETTINGS not in names:
        raise ValueError(f"{archive} has no {SETTINGS}, which gives the tile edge its tables count in; it holds "
                         f"{sorted(names)}")
    edge = _tile_edge(io.fetch(f"{archive}::{SETTINGS}").read_bytes(), f"{archive}::{SETTINGS}")
    ny, nx, _ = _header(image, io)
    header, rows = _table(io.fetch(table).read_bytes(), table)
    return _Tiles(ny, nx, edge, _grid(header, rows, table, ny, nx, edge, classes, column))
