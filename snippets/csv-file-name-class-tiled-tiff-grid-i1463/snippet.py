"""The class a CSV table gives one whole-slide image by its file name, as a yx uint8 label on the full-resolution
pixel grid of that slide: every pixel holds the id of the slide's class.

Such a dataset is a set of slides, each a tiled TIFF of its own height and width at a plain URL (Zenodo 12818228:
70 OME-TIFFs `<6 hex digits>.ome.tiff`), and one table for all of them with a row per slide: a column with the
slide's file name and a column with its class as text (`OWN_WNS_BX_v1_anon_PARTS_1_AND_2.csv`: `GT,file_name`,
then `luad,dfa642.ome.tiff`, ...). The slides' pixels are read by tiff-tiled-http, one array per slide. This snippet
presents the annotation the same way, one array per slide, so that each pairs with its slide:

- the urls are the table and the slide, in any order;
- the slide is asked for the height and width of level 0 of its series 0, the page tiff-tiled-http reads, and for
  the pixel size its OME header states; no pixel is decoded;
- the slide's row is the one whose `image_column` is the slide's file name (`a155cf.ome.tiff` for
  `.../files/a155cf.ome.tiff/content`), or `name` where the url does not say it. The table may hold rows of
  slides that are not bound (the one above lists the slides of two deposits); a slide without a row is refused;
- the label is the 1-based position of that row's `class_column` in `classes`, on every pixel.

`open_array` reads the table whole (3 kB here) and the slide's header, first IFD and OME-XML (3 MiB of
a155cf.ome.tiff in io's 1 MiB blocks, the ones tiff-tiled-http fetches when it opens the slide); `read` touches no
file and builds the box it is asked for.
"""
import csv
import re
import struct
from collections import Counter
from io import StringIO
from pathlib import Path
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "csv-file-name-class-tiled-tiff-grid-i1463"
URLS = (f"{NAME} takes two urls, in any order: the CSV table with a row per slide, and the one slide (a TIFF, e.g. "
        "an OME-TIFF) this array is the label of")
LISTED = 40                     # columns, values, names or lines named in an error
VALUES_SHOWN = 12               # a column with at most this many distinct values is listed with all of them
MAX_TABLE = 16 << 20            # bytes; a longer file is not a table with a row per slide
MAX_CLASSES = 255               # ids are uint8, and 0 is 'no class'
TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")       # classic and BigTIFF, either byte order
BINARY_MAGIC = (b"\x89HDF", b"PK\x03\x04", b"MATLAB ", b"\x89PNG", b"\x1f\x8b", b"\xff\xd8\xff")
DELIMITERS = ",;\t|"
ESCAPE = re.compile(rb"%([0-9A-Fa-f]{2})")
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}          # as tiff-tiled-http reads the OME units
Region = dict[str, int | slice]


class _SlideClass:
    """The label: yx, the slide's grid, every pixel the id of the slide's class."""

    def __init__(self, label: int, height: int, width: int, voxel_size_nm: dict[str, float] | None,
                 classes: list[str], name: str) -> None:
        self._label = label
        self.axes: str = "yx"
        self.shape: tuple[int, ...] = (height, width)
        self.dtype: np.dtype = np.dtype(np.uint8)
        self.voxel_size_nm: dict[str, float] | None = voxel_size_nm
        self.access: str = "chunk"                  # a box costs nothing: no file is read for it
        self.classes, self.name = classes, name     # for a test or a debugging round: ids in order, the row's name

    def read(self, region: Region) -> np.ndarray:
        sides: list[int] = []                       # the lengths of y and x that the block keeps
        for axis, n in zip(self.axes, self.shape):
            sel = region.get(axis, slice(None))
            if isinstance(sel, slice):
                sides.append(len(range(n)[sel]))
            else:
                range(n)[sel]                       # IndexError, as numpy raises it; an index drops its axis
        return np.full(sides, self._label, dtype=self.dtype)


# ---- the table ------------------------------------------------------------------------------------------------

def _more(items: list[str], limit: int = LISTED) -> str:
    """`items` joined, cut at `limit` with the number left out."""
    rest = f" and {len(items) - limit} more" if len(items) > limit else ""
    return f"{', '.join(items[:limit]) or 'none'}{rest}"


def _holds(values: list[str]) -> str:
    """The distinct values of a column, each with its number of rows, as an error names them."""
    counts = Counter(values)
    plural = "s" if len(counts) != 1 else ""
    return (f"{len(counts)} distinct value{plural}, each with its rows: "
            f"{_more([f'{v!r} (x{counts[v]})' for v in sorted(counts)])}")


class _Table:
    """A delimited text table whose first row names the columns. Columns without a header and rows without a
    value are not part of it: a spreadsheet exports them as runs of delimiters."""

    def __init__(self, data: bytes, url: str) -> None:
        self.url = url
        if data.startswith(BINARY_MAGIC + TIFF_MAGIC) or b"\0" in data[:4096]:
            raise ValueError(f"{url} is not a text table (its first bytes are {data[:8]!r}). {URLS}")
        try:
            text = data.decode("utf-8-sig")         # a byte order mark is not part of the first header
        except UnicodeDecodeError:
            text = data.decode("latin-1")
        first = next((line for line in text.splitlines() if line.strip()), "")
        delimiter = max(DELIMITERS, key=first.count)
        header: list[str] | None = None
        self.rows: list[list[str]] = []
        self.lines: list[int] = []                  # the line each row ends on, from 1
        reader = csv.reader(StringIO(text, newline=""), delimiter=delimiter)
        try:
            for row in reader:
                if not any(cell.strip() for cell in row):       # an empty line, or one of delimiters only
                    continue
                if header is None:
                    header = [cell.strip() for cell in row]
                else:
                    self.rows.append(row)
                    self.lines.append(reader.line_num)
        except csv.Error as e:
            raise ValueError(f"{url} line {reader.line_num}: not a delimited text table ({e}). {URLS}") from None
        if header is None:
            raise ValueError(f"the table {url} is empty. {URLS}")
        self.header = header
        self.named = [i for i, name in enumerate(header) if name]

    def cells(self, at: int) -> list[str]:
        """The cells of column `at`, one per row; a row that ends before it has an empty one."""
        return [row[at].strip() if len(row) > at else "" for row in self.rows]

    def columns(self) -> str:
        """The table's columns as an error names them: each with the values it holds and their rows where they
        are few, examples where they are many, which is what tells a class column from a file name column."""
        shown: list[str] = []
        for i in self.named[:LISTED]:
            values = self.cells(i)
            counts = Counter(values)
            if len(counts) <= VALUES_SHOWN:
                shown.append(f"{self.header[i]!r}: " + (", ".join(f"{v!r} (x{counts[v]})" for v in sorted(counts))
                                                        or "no rows"))
            else:
                examples = ", ".join(repr(v) for v in list(counts)[:3])
                shown.append(f"{self.header[i]!r}: {len(counts)} distinct values, e.g. {examples}")
        more = f"; and {len(self.named) - LISTED} more columns" if len(self.named) > LISTED else ""
        unnamed = len(self.header) - len(self.named)
        blank = f" ({unnamed} further columns have no header and are not read)" if unnamed else ""
        return (f"the table {self.url} has {len(self.rows)} data rows and the columns (each with its values and "
                f"their rows): {'; '.join(shown) or 'none with a header'}{more}{blank}")

    def column(self, param: str, name: object, what: str) -> int:
        """The position of the column whose header is `name`, the value of params.<param>."""
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"params.{param} is needed, the header of the column that holds {what} (got "
                             f"{name!r}); {self.columns()}")
        at = [i for i in self.named if self.header[i] == name.strip()]
        if len(at) != 1:
            raise ValueError(f"params.{param} {name!r} is the header of {len(at)} columns; it must be the header, "
                             f"spelled as the table spells it, of the one column that holds {what}; "
                             f"{self.columns()}")
        return at[0]


def _whole(io: IO, url: str) -> bytes:
    """The whole table: read by range, or staged where ranges will not do (a deflated zip member). A file longer
    than MAX_TABLE is refused before it is read."""
    def check(size: int) -> None:
        if size > MAX_TABLE:
            raise ValueError(f"{url} is {size} bytes, more than the {MAX_TABLE} this snippet reads whole for a "
                             f"table with a row per slide. {URLS}")
    try:
        fh: BinaryIO = io.open(url)
    except NeedsFetch:
        path: Path = io.fetch(url)
        check(path.stat().st_size)
        return path.read_bytes()
    with fh:
        check(fh.seek(0, 2))
        fh.seek(0)
        return fh.read()


def _classes(classes: object, column: str, holds: str) -> list[str]:
    """params.classes as the values it names, in id order. Refused: anything but a list of 1 to 255 different
    words (or whole numbers, compared as the table writes them)."""
    named: list[str] = []
    for entry in classes if isinstance(classes, (list, tuple)) else []:
        if isinstance(entry, float) and entry.is_integer():     # 3.0, as a binding that went through JSON writes it
            entry = int(entry)
        if isinstance(entry, bool) or not isinstance(entry, (int, str)) or not str(entry).strip():
            named = []
            break
        named.append(str(entry).strip())
    if not named or len(named) > MAX_CLASSES or len(set(named)) != len(named):
        raise ValueError(f"params.classes is needed: the values of column {column!r} in class id order, 1 to "
                         f"{MAX_CLASSES} of them, each once, spelled as the table spells them (got "
                         f"{str(classes)[:200]!r}). The id of a class is its position in the list, from 1, because "
                         f"0 is 'no class' to the harness. Column {column!r} holds {holds}. Give every slide of "
                         "one dataset the same list, so that an id is the same class on all of them, and say in "
                         "the binding's reasons what each value means and where that is written")
    return named


# ---- the slide ------------------------------------------------------------------------------------------------

def _file_name(url: str) -> str:
    """The name of the file a url stands for: the last part of a zip member's path, or of the url's path without
    its query and fragment; where that path ends `files/<name>/content` (Zenodo's API), `<name>`."""
    if "::" in url:
        parts = [p for p in url.split("::")[-1].split("/") if p]
    else:
        parts = [p for p in url.split("#", 1)[0].split("?", 1)[0].split("/") if p]
        if len(parts) >= 3 and parts[-1] == "content" and parts[-3] == "files":
            parts.pop()
    name = parts[-1] if parts else ""
    return ESCAPE.sub(lambda m: bytes([int(m.group(1), 16)]), name.encode()).decode("utf-8", "replace")


def _base(cell: str) -> str:
    """A cell of the file name column without the folders before the name, written with / or with a backslash."""
    return re.split(r"[/\\]", cell)[-1]


def _voxel_size(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """The pixel size along y and x as tiff-tiled-http states it, so that label and raw agree: the first OME
    image's PhysicalSizeY/X in its unit; None when the file is not OME or does not say."""
    out: dict[str, float] = {}
    if tif.is_ome and tif.ome_metadata:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        for a in "yx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if v and unit in NM:
                out[a] = float(v) * NM[unit]
    return out or None


def _grid(fh: BinaryIO, url: str) -> tuple[int, int, dict[str, float] | None]:
    """(rows, columns, pixel size) of a slide's full-resolution level: level 0 of series 0 as tifffile lists it,
    which is the page tiff-tiled-http reads (in an OME-TIFF the first image of the OME header, else the first
    page). Only the header, the IFDs of that series and the OME-XML are read."""
    try:
        with tifffile.TiffFile(fh) as tif:
            if not tif.series:
                raise ValueError(f"{url}: the TIFF holds no image series")
            key = tif.series[0].levels[0].keyframe
            height, width = int(key.imagelength), int(key.imagewidth)
            voxel = _voxel_size(tif)
    except (tifffile.TiffFileError, struct.error) as e:     # struct: a file that ends inside its header or IFD
        raise ValueError(f"{url}: not a TIFF file that tifffile can open ({e}). {URLS}") from None
    if height < 1 or width < 1:
        raise ValueError(f"{url}: level 0 of series 0 states {height} rows and {width} columns")
    return height, width, voxel


def _open(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range: the file is staged whole
        return io.fetch(url).open("rb")


def _split(urls: list[str], io: IO) -> tuple[str, str]:
    """(the table's url, the slide's url): the slide is the one that starts as a TIFF does."""
    if len(urls) != 2:
        raise ValueError(f"{URLS}; got {len(urls)}: {urls[:LISTED]}")
    tiff: list[bool] = []
    for url in urls:
        with _open(io, url) as fh:
            tiff.append(fh.read(4) in TIFF_MAGIC)
    if tiff[0] == tiff[1]:
        raise ValueError(f"{URLS}; got {'two TIFF files' if tiff[0] else 'no TIFF file'}: {urls}. One array is "
                         "the label of one slide: bind a label per slide, each with the table and its slide")
    return (urls[1], urls[0]) if tiff[0] else (urls[0], urls[1])


def open_array(src: Source, io: IO) -> Array:
    table_url, slide_url = _split([u for url in src.urls for u in io.expand(url)], io)
    table = _Table(_whole(io, table_url), table_url)
    image_at = table.column("image_column", src.params.get("image_column"), "each row's slide, by its file name")
    class_at = table.column("class_column", src.params.get("class_column"), "each row's class")
    if image_at == class_at:
        raise ValueError(f"params.image_column and params.class_column both name {table.header[image_at]!r}: the "
                         f"file name and the class are two columns; {table.columns()}")
    image_name, class_name = table.header[image_at], table.header[class_at]
    images, values = table.cells(image_at), table.cells(class_at)
    holds = _holds(values)
    # said after the table was read, so that the error lists the values to choose from
    named = _classes(src.params.get("classes"), class_name, holds)
    name = src.params.get("name")
    if name is not None and (not isinstance(name, str) or not name.strip()):
        raise ValueError(f"params.name must be the slide's cell of column {image_name!r}, a file name; got "
                         f"{name!r}. Column {image_name!r} holds {len(set(images))} names: "
                         f"{_more([repr(v) for v in dict.fromkeys(images)])}")
    said = "params.name" if name is not None else "the file name in its url"
    name = name.strip() if name is not None else _file_name(slide_url)
    mine = [k for k, cell in enumerate(images) if name and (cell == name or _base(cell) == name)]
    if not mine:
        raise ValueError(f"no row of the table {table_url} has {image_name!r} = {name!r}, the name of the slide "
                         f"{slide_url} (from {said}); a row is the slide's when its cell is that name, with or "
                         f"without folders before it. Column {image_name!r} holds {len(set(images))} names: "
                         f"{_more([repr(v) for v in dict.fromkeys(images)])}. A slide the table spells otherwise "
                         "is bound with params.name, its cell of that column; a slide without a row has no "
                         "class: leave its label out of the binding")
    found = sorted({values[k] for k in mine})
    if len(found) != 1:
        raise ValueError(f"the table {table_url} has {len(mine)} rows with {image_name!r} = {name!r}, on lines "
                         f"{[table.lines[k] for k in mine][:LISTED]}, and they give {class_name!r} as {found}: the "
                         "snippet does not choose between them")
    if found[0] not in named:
        raise ValueError(f"params.classes {named} does not name {found[0]!r}, the value of column {class_name!r} "
                         f"in the row with {image_name!r} = {name!r} (line {table.lines[mine[0]]}), the row of "
                         f"the slide {slide_url}. Column {class_name!r} holds {holds}. A value that is no class "
                         "('' is an empty cell) leaves its slide without a label: leave that label out of the "
                         "binding")
    with _open(io, slide_url) as fh:
        height, width, voxel = _grid(fh, slide_url)
    return _SlideClass(named.index(found[0]) + 1, height, width, voxel, named, name)
