"""One class column of a CSV table as an image-level class label on the grid of one level array of an OME-Zarr
0.5 image (Zarr v3) whose store is a zip: the whole array is filled with the class of the slide the zip holds.

Such a dataset is a set of whole slide images, one zipped OME-Zarr per slide, and a table beside them with one
row per case: a column that names the case's slide file or files and columns that hold what is known of the case
(SR386_labels_v02.csv of S-BIAD1285: `source_image` = `SR386_WSIs/SR386_40X_HE_T001_01.czi`, `mmr_loss_binary`
= `0` or `1`, 427 rows; the slide is `ome-zarr/SR386_40X_HE_T001_01.ome.zarr.zip`). The pixels are read by
ome-zarr3-zip-i330 from `<zip url>::<slide>.ome.zarr/<level>`. This snippet presents the table on that grid: the
same url gives the level's shape, and every voxel is the 1-based position in `params.classes` of the value the
slide's row has in `params.class_column`.

The slide is matched by name: the zip's file name without `.ome.zarr.zip` against each file an `image_column`
cell names (several are separated by `;`), without its folders and its extension. A slide that no row names, one
that two rows name, and a row whose value is not in `classes` are each refused, with what the table holds. The
table is fetched whole and the zip's directory, the level's `zarr.json` and its group's are read when the array
is opened; no chunk is ever read, and a read of a region touches no file.
"""
import csv
import json
import operator
import re
from collections import Counter
from io import StringIO
from pathlib import Path

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "csv-slide-class-ome-zarr3-zip-grid-i1377"
RAW = "ome-zarr3-zip-i330"                       # the snippet that reads the pixels of the same url
SEPARATOR = ";"                                  # between the files of one image_column cell
STORES = (".ome.zarr.zip", ".zarr.zip", ".ome.zarr", ".zarr", ".ozx", ".zip")   # what a zipped store's name ends with
EXTENSION = re.compile(r"(\.ome)?\.[A-Za-z][A-Za-z0-9]{0,4}$")   # of an image file: .czi, .svs, .ndpi, .ome.tiff
STORED_AXES = "tczyx"                            # letters an axis name may map to
NM_PER_UNIT: dict[str, float] = {                # OME-Zarr space units (UDUNITS-2 names) this snippet converts
    "picometer": 1e-3, "angstrom": 0.1, "nanometer": 1.0, "micrometer": 1e3, "millimeter": 1e6,
    "centimeter": 1e7, "decimeter": 1e8, "meter": 1e9,
}
LISTED = 40                 # columns, values or arrays named in an error
SHOWN = 12                  # a column with at most this many distinct values is listed with all of them
EXAMPLES = 6                # slide names or rows named in an error
MAX_CLASSES = 255           # ids are uint8, 0 is never used
MAX_TABLE = 1 << 28         # bytes of a table this snippet reads whole


class _Table:
    """A CSV table as text: the header's names, and each data row with the line it ends on."""

    def __init__(self, url: str, header: list[str], rows: list[list[str]], lines: list[int]) -> None:
        self.url, self.header, self.rows, self.lines = url, header, rows, lines

    def column(self, index: int) -> list[str]:
        return [row[index] for row in self.rows]


class _Grid:
    """What the zip says of one level array, without a chunk: its shape, and from the image group above it the
    axes and the voxel size, read as ome-zarr3-zip-i330 reads them."""

    def __init__(self, io: IO, url: str) -> None:
        zip_url, _, member = url.rstrip("/").partition("::")
        member = member.strip("/")
        if member == "zarr.json" or member.endswith("/zarr.json"):
            member = member[:-len("zarr.json")].rstrip("/")
        self.zip_url = zip_url
        self.url = f"{zip_url}::{member}"
        under = f"{self.url}/" if member else f"{zip_url}::"
        names = set(io.list(zip_url))
        nodes = {n[:-len("zarr.json")].rstrip("/") for n in names if n == "zarr.json" or n.endswith("/zarr.json")}
        parents = {n[:i] for n in nodes for i, ch in enumerate(n) if ch == "/"} | ({""} if nodes - {""} else set())
        arrays = sorted(nodes - parents)             # the nodes with no node below them
        offered = (_more(arrays, LISTED) if arrays else "none (no <dir>/zarr.json member: not a Zarr v3 store"
                   + (", but it has .zarray members: Zarr v2" if any(n.endswith(".zarray") for n in names) else "")
                   + ")")
        if member not in nodes:
            raise FileNotFoundError(
                f"{url}: the url must be <zip url>::<array dir> (or its zarr.json member) of one Zarr v3 level "
                f"array, the url the paired raw is bound with ({RAW}); {member + '/' if member else ''}zarr.json "
                f"is not a member. Arrays in this zip: {offered}")
        meta = _json(io, f"{under}zarr.json")
        shape = meta.get("shape")
        if (meta.get("zarr_format") != 3 or meta.get("node_type") != "array" or not isinstance(shape, list)
                or not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in shape)):
            below = [a for a in arrays if a.startswith(f"{member}/" if member else "")]
            raise ValueError(f"{under}zarr.json is a {meta.get('node_type')!r} of zarr_format "
                             f"{meta.get('zarr_format')!r} with shape {shape!r}, not a Zarr v3 array. Arrays "
                             f"below it: {_more(below, LISTED)}")
        stored = tuple(int(n) for n in shape)
        group = member.rpartition("/")[0]
        doc = f"{group}/zarr.json" if group else "zarr.json"
        attrs = (_json(io, f"{zip_url}::{doc}").get("attributes") or {}) if member and doc in names else {}
        ome = attrs.get("ome") if isinstance(attrs.get("ome"), dict) else attrs
        found = _multiscale(ome, member.rpartition("/")[2])
        if found is not None:
            listed = found[0].get("axes") if isinstance(found[0].get("axes"), list) else []
            axes = [str(a.get("name") if isinstance(a, dict) else a).lower() for a in listed]
            units: list[object] = [a.get("unit") if isinstance(a, dict) else None for a in listed]
            source = f"{zip_url}::{doc} multiscales axes"
        else:                                       # no image group lists this array: its own dimension_names
            axes = [str(n).lower() for n in meta.get("dimension_names") or []]
            units = [None] * len(axes)
            source = (f"{under}zarr.json dimension_names (no multiscales of {zip_url}::{doc} lists dataset "
                      f"{member.rpartition('/')[2]!r})")
        if (len(axes) != len(stored) or any(a not in tuple(STORED_AXES) for a in axes)
                or len(set(axes)) != len(axes) or not {"y", "x"} <= set(axes)):
            raise ValueError(f"{source} {axes} are not {len(stored)} distinct axes named t, c, z, y, x with y and "
                             f"x among them, one per dimension of the array {stored}")
        self.stored_axes = "".join(axes)
        self.stored_shape = stored
        # the raw's snippet fixes t and presents c; a class is of the whole slide, so the label has neither
        self.axes = "".join(a for a in axes if a in "zyx")
        self.shape = tuple(n for a, n in zip(axes, stored) if a in "zyx")
        self.voxel_nm: dict[str, float] | None = None
        if found is not None:
            self.voxel_nm = _voxel_nm(self.stored_axes, units, [found[1].get("coordinateTransformations"),
                                                                found[0].get("coordinateTransformations")])


class _ClassFill:
    """The label: the level's z, y and x, every voxel the class id of the slide."""

    def __init__(self, class_id: int, grid: _Grid) -> None:
        self._id = class_id
        self.axes: str = grid.axes
        self.shape: tuple[int, ...] = grid.shape
        self.dtype: np.dtype = np.dtype(np.uint8)
        self.voxel_size_nm: dict[str, float] | None = grid.voxel_nm    # the grid's, as the raw reports it
        self.access: str = "chunk"              # a box costs what it holds: nothing is fetched or decoded

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"region keys {unknown} are not axes of this array ({self.axes})")
        sides: list[int] = []                   # the lengths of the axes that the block keeps
        for a, n in zip(self.axes, self.shape):
            sel = region.get(a, slice(None))
            if isinstance(sel, slice):
                sides.append(len(range(n)[sel]))
            else:
                range(n)[operator.index(sel)]   # IndexError for an index outside the array, as numpy raises it
        return np.full(sides, self._id, dtype=self.dtype)


def _more(items: list[str], limit: int) -> str:
    """`items` joined, cut at `limit` with the number left out."""
    rest = f" and {len(items) - limit} more" if len(items) > limit else ""
    return f"{', '.join(items[:limit]) or 'none'}{rest}"


def _counts(values: list[str]) -> str:
    """The distinct values with the rows that have each, as an error names them."""
    counts = Counter(values)
    return _more([f"{v!r} (x{counts[v]})" for v in sorted(counts)], LISTED)


def _columns(table: _Table) -> str:
    """What the table offers: each column, with its values and their rows when they are few, else examples."""
    out: list[str] = []
    for i, name in enumerate(table.header):
        values = table.column(i)
        distinct = len(set(values))
        if distinct <= SHOWN:
            out.append(f"{name!r} ({distinct} distinct: {_counts(values)})")
        else:
            first = list(dict.fromkeys(values))[:3]
            out.append(f"{name!r} ({distinct} distinct, e.g. {', '.join(repr(v) for v in first)})")
    return (f"the table has {len(table.rows)} rows and the columns {_more(out, LISTED)}. params.image_column is "
            "the one that names each row's slide file or files, params.class_column the one that holds the class")


def _read_table(path: Path, url: str) -> _Table:
    """The CSV at `path` (comma separated, UTF-8, a BOM accepted, quoted cells as Python's csv reads them): a
    header line, then one row per case. Names and cells lose the blanks around them. Empty lines are passed over;
    a row with another number of fields than the header raises."""
    if path.stat().st_size > MAX_TABLE:
        raise ValueError(f"{url} is {path.stat().st_size} bytes, more than the {MAX_TABLE} of a class table this "
                         "snippet reads whole")
    data = path.read_bytes()
    if data[:4] == b"PK\x03\x04":
        raise ValueError(f"{url} is a zip, not a CSV table: the urls are the table (ending .csv) and "
                         "<zip url>::<array dir> of the slide")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{url} is not UTF-8 text ({e}), so it is not a CSV table this snippet reads") from e
    header: list[str] | None = None
    rows: list[list[str]] = []
    lines: list[int] = []
    reader = csv.reader(StringIO(text, newline=""))
    try:
        for row in reader:
            if not row or not any(cell.strip() for cell in row):
                continue
            cells = [cell.strip() for cell in row]
            if header is None:
                header = cells
            elif len(cells) != len(header):
                raise ValueError(f"{url} line {reader.line_num}: {len(cells)} fields, but the header names "
                                 f"{len(header)} columns ({_more([repr(h) for h in header], LISTED)})")
            else:
                rows.append(cells)
                lines.append(reader.line_num)
    except csv.Error as e:
        raise ValueError(f"{url} line {reader.line_num}: not CSV ({e})") from e
    if header is None or not rows:
        raise ValueError(f"{url} has no rows under a header line: not a table with one row per case")
    return _Table(url, header, rows, lines)


def _column(table: _Table, name: object, param: str, what: str) -> int:
    """The index of the column `name`, which must be one of the header's, once."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"params.{param} is needed, the name of the column that holds {what} (got {name!r}); "
                         f"{_columns(table)}")
    found = [i for i, h in enumerate(table.header) if h == name.strip()]
    if len(found) != 1:
        problem = "is not a column of" if not found else f"names {len(found)} columns of"
        raise KeyError(f"params.{param}: {name!r} {problem} {table.url}; {_columns(table)}")
    return found[0]


def _slide(zip_url: str) -> str:
    """The slide a zip holds, by its file name: without the query, the folders and what a zipped store's name
    ends with (`…/SR386_40X_HE_T001_01.ome.zarr.zip` -> `SR386_40X_HE_T001_01`)."""
    path = zip_url.partition("?")[0].partition("#")[0].rstrip("/").removesuffix("/content")
    name = path.rpartition("::")[2].rpartition("/")[2]
    for suffix in STORES:
        if name.lower().endswith(suffix) and len(name) > len(suffix):
            return name[:-len(suffix)]
    return name


def _file_slide(entry: str) -> str:
    """The slide a file named in an image cell is of: its name without folders and without what a store's name
    ends with or, failing that, its extension (`SR386_WSIs/SR386_40X_HE_T001_01.czi` -> `SR386_40X_HE_T001_01`)."""
    name = entry.strip().replace("\\", "/").rpartition("/")[2]
    for suffix in STORES:
        if name.lower().endswith(suffix) and len(name) > len(suffix):
            return name[:-len(suffix)]
    cut = EXTENSION.search(name)
    return name[:cut.start()] if cut and cut.start() else name


def _row(table: _Table, column: int, slide: str, zip_url: str) -> int:
    """The index of the one row whose image cell names `slide`. Refused: no such row, and several."""
    name = table.header[column]
    cells = table.column(column)
    found = [k for k, cell in enumerate(cells)
             if slide in {_file_slide(entry) for entry in cell.split(SEPARATOR) if entry.strip()}]
    if len(found) == 1:
        return found[0]
    if found:
        rows = [f"line {table.lines[k]} ({cells[k]!r})" for k in found]
        raise ValueError(f"{len(found)} rows of {table.url} name the slide {slide!r} in column {name!r}: "
                         f"{_more(rows, EXAMPLES)}. A slide has one row, and this snippet does not choose "
                         "between two")
    slides = list(dict.fromkeys(_file_slide(entry) for cell in cells for entry in cell.split(SEPARATOR)
                                if entry.strip()))
    raise KeyError(f"no row of {table.url} names the slide {slide!r} in column {name!r}. The slide is the file "
                   f"name of {zip_url} without what a zipped store ends with ({', '.join(STORES)}), and a row "
                   f"names it by a file of that name without folders and extension, several files in a cell "
                   f"separated by {SEPARATOR!r}. The column names {len(slides)} slides in {len(cells)} rows, e.g. "
                   f"{_more([repr(s) for s in slides[:EXAMPLES]], EXAMPLES)} (first cell {cells[0]!r}); "
                   f"{_columns(table)}")


def _class_id(table: _Table, column: int, classes: object, row: int, slide: str) -> int:
    """The class id of the slide: the 1-based position in `classes` of its row's value in the class column.
    Refused: a list that names a value no row has, and a row whose value the list does not name."""
    name = table.header[column]
    values = table.column(column)
    holds = f"column {name!r} holds {len(set(values))} distinct values, each with its rows: {_counts(values)}"
    named = [str(c).strip() if isinstance(c, (str, int)) and not isinstance(c, bool) else None
             for c in (classes if isinstance(classes, (list, tuple)) else [None])]
    if not named or None in named or len(set(named)) != len(named) or len(named) > MAX_CLASSES:
        raise ValueError(f"params.classes is needed, the values of column {name!r} that are classes, in class id "
                         f"order (id = position, from 1; each once, at most {MAX_CLASSES}; got {classes!r}); "
                         f"{holds}")
    position = {str(c): k + 1 for k, c in enumerate(named)}
    absent = [c for c in position if c not in set(values)]
    if absent:
        raise ValueError(f"params.classes {list(position)} names values that no row of the class column has: "
                         f"{absent[:LISTED]}; {holds}. A class that no row has is not confirmed by the table: "
                         "name the column's values as they are written")
    value = values[row]
    if value not in position:
        raise ValueError(f"the slide {slide!r} (line {table.lines[row]} of {table.url}) has {value!r} in column "
                         f"{name!r}, which is not one of params.classes {list(position)}: it has no class id, and "
                         f"this snippet gives no slide 0. {holds}. Name the value in classes if it is a class, or "
                         "leave this slide out of the binding")
    return position[value]


def _json(io: IO, url: str) -> dict:
    """A JSON member: by range when the zip stores it, staged when it is deflated."""
    try:
        with io.open(url) as fh:
            data = fh.read()
    except NeedsFetch:
        data = io.fetch(url).read_bytes()
    doc = json.loads(data)
    if not isinstance(doc, dict):
        raise ValueError(f"{url} is not a JSON object")
    return doc


def _multiscale(ome: dict, path: str) -> tuple[dict, dict] | None:
    """(multiscale, dataset) of the entry of the group's `multiscales` whose `datasets` list the directory `path`."""
    multiscales = ome.get("multiscales")
    for ms in multiscales if isinstance(multiscales, list) else []:
        for ds in ms.get("datasets") or [] if isinstance(ms, dict) else []:
            if isinstance(ds, dict) and str(ds.get("path")).strip("/") == path:
                return ms, ds
    return None


def _voxel_nm(axes: str, units: list[object], transforms: list[object]) -> dict[str, float] | None:
    """The dataset's `scale` (times the multiscale's own, when it has one) in nm for each spatial axis; None when
    there is no scale, one is malformed or not positive, or a spatial axis has no length unit this snippet knows.
    `translation` is not read."""
    scale, found = [1.0] * len(axes), False
    for listed in transforms:
        for tr in listed if isinstance(listed, list) else []:
            if isinstance(tr, dict) and tr.get("type") == "scale":
                s = tr.get("scale")
                if (not isinstance(s, list) or len(s) != len(axes)
                        or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in s)):
                    return None
                scale, found = [a * float(b) for a, b in zip(scale, s)], True
    voxel = {a: s * NM_PER_UNIT.get(str(u), 0.0) for a, s, u in zip(axes, scale, units) if a in "zyx"}
    return voxel if found and voxel and all(v > 0 for v in voxel.values()) else None


def _is_table(url: str) -> bool:
    """Whether the url names the table: its path ends .csv (a query and a trailing /content left out)."""
    path = url.partition("?")[0].partition("#")[0].lower()
    return path.removesuffix("/content").endswith(".csv")


def open_array(src: Source, io: IO) -> Array:
    tables = [u for u in src.urls if _is_table(u)]
    stores = [u for u in src.urls if not _is_table(u)]
    if len(tables) != 1 or len(stores) != 1:
        raise ValueError(f"{NAME} takes two urls, the class table (a url ending .csv) and <zip url>::<array dir> "
                         f"of the slide's level array (the url the paired raw is bound with), got {list(src.urls)}")
    table = _read_table(io.fetch(tables[0]), tables[0])
    image_column = _column(table, src.params.get("image_column"), "image_column",
                           "each row's slide file or files")
    class_column = _column(table, src.params.get("class_column"), "class_column", "each row's class")
    zip_url = stores[0].partition("::")[0]
    slide = _slide(zip_url)
    row = _row(table, image_column, slide, zip_url)
    class_id = _class_id(table, class_column, src.params.get("classes"), row, slide)
    return _ClassFill(class_id, _Grid(io, stores[0]))
