"""One column of a CSV table as a per-plane class label on the grid of an HDF5 stack of images: plane k is filled
with the class of the table's data row k.

Such a dataset keeps its images as one rank 3 dataset of an HDF5 file, one image per plane (`sections`, uint8,
stored [16144, 500, 500] in sections_500.hdf5 of Zenodo 4997933), and what is known of each image as one row of a
plain CSV beside it (metadata.csv: `participant,stack,age,phototype,testing,bodysite,strata`, 16144 data rows, row
i for image i). The images are read by hdf5-zip-member-krokicki-134. This snippet reads one column of the table
(`column`) and presents it on the images' grid, zyx [16144, 500, 500], so that it pairs with them.

The urls are the table and then the HDF5 file. The HDF5 file is asked for the stored shape of one dataset
(`dataset`) and for nothing else; the table must have as many data rows as that dataset has planes.

A class is what the column writes, a whole number or a word, and its id is its 1-based position in `classes`:
0 is "no class" to the harness, and a column that codes a real class as 0 (stratum corneum here) would lose it
if its numbers were the ids. A value of the column that `classes` does not list is refused with every value the
column holds and its number of rows, so no class is dropped or merged unseen.

`open_array` reads the table whole (388 kB here) and the HDF5 file's metadata; `read` touches no file.
"""
import csv
import re
from collections import Counter
from io import StringIO
from pathlib import Path
from typing import BinaryIO

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "csv-column-class-hdf5-planes-i934"
LISTED = 40                     # columns, datasets or values named in an error
VALUES_SHOWN = 12               # distinct values of one column shown where the columns are listed
MAX_TABLE = 64 << 20            # bytes; a longer file is not a per-plane table this snippet reads whole
HDF5_MAGIC = b"\x89HDF\r\n\x1a\n"
BINARY_MAGIC = (HDF5_MAGIC, b"PK\x03\x04", b"MATLAB ", b"\x89PNG", b"II*\0", b"MM\0*", b"\x1f\x8b")
DELIMITERS = ",;\t|"
WHOLE = re.compile(r"[+-]?\d+(\.0*)?")
Value = int | str               # what a cell holds: a whole number, or its text
Region = dict[str, int | slice]


class _ClassPlanes:
    """The label: zyx, one plane per row of the table, every pixel of plane k the class id of row k."""

    def __init__(self, ids: np.ndarray, height: int, width: int) -> None:
        self._ids = ids                             # one unsigned integer per plane
        self.axes: str = "zyx"
        self.shape: tuple[int, ...] = (int(ids.size), height, width)
        self.dtype: np.dtype = ids.dtype
        self.voxel_size_nm: dict[str, float] | None = None
        self.access: str = "chunk"                  # a box costs nothing: no file is read for it

    def read(self, region: Region) -> np.ndarray:
        picked = self._ids[region.get("z", slice(None))]        # IndexError for a plane that is not there
        sides: list[int] = []                                   # the lengths of y and x that the block keeps
        for a, n in zip("yx", self.shape[1:]):
            sel = region.get(a, slice(None))
            if isinstance(sel, slice):
                sides.append(len(range(n)[sel]))
            else:
                range(n)[sel]                                   # IndexError, as numpy raises it
        if picked.ndim == 0:
            return np.full(sides, picked, dtype=self.dtype)
        column = picked.reshape((picked.size,) + (1,) * len(sides))
        return np.array(np.broadcast_to(column, (picked.size, *sides)), order="C")


# ---- the table ------------------------------------------------------------------------------------------------

def _value(text: str) -> Value:
    """A cell, or an entry of params.classes, as it is compared: a whole number as that number ('1', '01' and
    '1.0' are 1), anything else as its text without the white space around it."""
    text = text.strip()
    return int(text.split(".")[0]) if WHOLE.fullmatch(text) else text


def _order(v: Value) -> tuple[bool, Value]:
    """Numbers by size, then words by spelling."""
    return (isinstance(v, str), v)


def _holds(counts: Counter) -> str:
    """The distinct values of a column, each with its number of rows, as an error names them."""
    rows = [f"{v!r} (x{counts[v]})" for v in sorted(counts, key=_order)]
    more = f" and {len(rows) - LISTED} more" if len(rows) > LISTED else ""
    plural = "s" if len(rows) != 1 else ""
    return f"{len(rows)} distinct value{plural}, each with its rows: {', '.join(rows[:LISTED])}{more}"


def _columns(header: list[str], rows: list[list[str]]) -> str:
    """The table's columns as an error names them: each with the values it holds and their rows where they are
    few, which is what tells a class column from an identifier."""
    shown: list[str] = []
    for i, name in enumerate(header[:LISTED]):
        counts = Counter(_value(row[i]) for row in rows if len(row) > i)
        values = sorted(counts, key=_order)
        if len(values) <= VALUES_SHOWN:
            shown.append(f"{name!r}: " + (", ".join(f"{v!r} (x{counts[v]})" for v in values) or "no rows"))
        else:
            shown.append(f"{name!r}: {len(values)} distinct values, {values[0]!r} to {values[-1]!r}")
    more = f"; and {len(header) - LISTED} more columns" if len(header) > LISTED else ""
    return (f"the table has {len(rows)} data rows and the columns (each with its values and their rows): "
            f"{'; '.join(shown)}{more}")


def _whole(io: IO, url: str, what: str) -> bytes:
    """The whole file: read by range, or staged where ranges will not do (a deflated zip member). A file longer
    than MAX_TABLE is refused before it is read."""
    def check(size: int) -> None:
        if size > MAX_TABLE:
            raise ValueError(f"{what} {url} is {size} bytes, more than the {MAX_TABLE} this snippet reads whole "
                             f"for a table with one row per plane. {NAME} takes two urls: the CSV table, then "
                             "the HDF5 file of the stack")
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


def _table(data: bytes, url: str) -> tuple[list[str], list[list[str]], list[int]]:
    """(header, data rows, the line each row ends on) of a delimited text table whose first row names the
    columns. The delimiter is the one of , ; tab | that the header line holds most often. Empty lines are no
    rows."""
    if data.startswith(BINARY_MAGIC) or b"\0" in data[:4096]:
        raise ValueError(f"{url} is not a text table (its first bytes are {data[:8]!r}). {NAME} takes two urls: "
                         "the CSV table, then the HDF5 file of the stack")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    first = next((line for line in text.splitlines() if line.strip()), "")
    delimiter = max(DELIMITERS, key=first.count)
    header: list[str] | None = None
    rows: list[list[str]] = []
    lines: list[int] = []
    reader = csv.reader(StringIO(text, newline=""), delimiter=delimiter)
    for row in reader:
        if not row or (len(row) == 1 and not row[0].strip()):   # an empty line; ',,,' is a row of empty cells
            continue
        if header is None:
            header = [cell.strip() for cell in row]
        else:
            rows.append(row)
            lines.append(reader.line_num)
    if header is None:
        raise ValueError(f"the table {url} is empty")
    return header, rows, lines


def _column(header: list[str], rows: list[list[str]], lines: list[int], column: object, url: str) -> list[Value]:
    """The cells of the column named `column`, one per data row, in the table's order."""
    if not isinstance(column, str) or not column.strip():
        raise ValueError(f"params.column is needed, the header of the column that holds each plane's class (got "
                         f"{column!r}); {_columns(header, rows)}")
    at = [i for i, name in enumerate(header) if name == column.strip()]
    if len(at) != 1:
        raise ValueError(f"params.column {column!r} is the header of {len(at)} columns of the table {url}; "
                         f"{_columns(header, rows)}")
    short = [line for row, line in zip(rows, lines) if len(row) <= at[0]]
    if short:
        raise ValueError(f"the table {url} has rows without a cell in column {column!r} (column "
                         f"{at[0] + 1} of {len(header)}): {len(short)}, on lines {', '.join(map(str, short[:LISTED]))}"
                         f"{' ...' if len(short) > LISTED else ''}. A plane would have no class")
    return [_value(row[at[0]]) for row in rows]


def _ids(values: list[Value], classes: object, column: str) -> np.ndarray:
    """The class id of every row, the 1-based position of its value in `classes`, in the smallest of uint8,
    uint16 and uint32 that holds the number of classes. Refused: a class list that is not a list of different
    words and whole numbers, and a column that holds a value the list does not name."""
    counts = Counter(values)
    holds = _holds(counts)
    present = sorted(counts, key=_order)
    listed = list(classes) if isinstance(classes, (list, tuple)) else []
    named: list[Value] = []
    for entry in listed:
        if isinstance(entry, float) and entry.is_integer():     # 3.0, as a binding that went through JSON writes it
            entry = int(entry)
        if isinstance(entry, bool) or not isinstance(entry, (int, str)):
            named = []
            break
        named.append(_value(entry) if isinstance(entry, str) else entry)
    if not named or len(set(named)) != len(named):
        raise ValueError(f"params.classes is needed: the values of column {column!r} in class id order, each once, "
                         f"as the table writes them (whole numbers or words; got {classes!r}). The id of a class "
                         "is its position in the list, from 1, because 0 is 'no class' to the harness: a value the "
                         f"table writes as 0 gets an id of its own. The column holds {holds}. Listing them all, "
                         f"{present}, gives the ids {list(range(1, len(present) + 1))}; say in the binding's reasons "
                         "what each value means and where that is written")
    unlisted = [v for v in present if v not in set(named)]
    if unlisted:
        raise ValueError(f"params.classes {named} does not list every value of column {column!r}: not listed "
                         f"{unlisted}. The column holds {holds}. A row whose value has no id would be a plane "
                         "without a class, so every value is listed (the id of each is its position, from 1); a "
                         "column with values that are not classes ('' is an empty cell) is not one this snippet "
                         "presents as a label")
    position = {v: i + 1 for i, v in enumerate(named)}
    dtype = np.uint8 if len(named) <= 0xFF else np.uint16 if len(named) <= 0xFFFF else np.uint32
    return np.fromiter((position[v] for v in values), dtype=dtype, count=len(values))


# ---- the stack ------------------------------------------------------------------------------------------------

def _numeric(f: h5py.File) -> list[h5py.Dataset]:
    """The datasets a binding can name: every array of numbers in the file."""
    found: list[h5py.Dataset] = []

    def visit(name: str, obj: h5py.Group | h5py.Dataset) -> None:
        # '#refs#' is where MATLAB keeps the cells its variables refer to, not variables
        if isinstance(obj, h5py.Dataset) and obj.dtype.kind in "biuf" and not name.startswith("#refs#"):
            found.append(obj)

    f.visititems(visit)
    return found


def _offers(datasets: list[h5py.Dataset]) -> str:
    """The file's numeric datasets, each with its dtype and stored shape, as an error names them."""
    rows = [f"{ds.name.lstrip('/')!r} ({ds.dtype} {list(ds.shape)})" for ds in datasets]
    more = f" and {len(rows) - LISTED} more" if len(rows) > LISTED else ""
    return (f"the file's datasets (dtype, stored shape): {', '.join(rows[:LISTED]) or 'none'}{more}. "
            "params.dataset is the rank 3 stack of images the table's rows describe, the one the paired raw reads")


def _hdf5(file: BinaryIO | Path, url: str) -> h5py.File:
    """The file opened by h5py; one it refuses is reported with its url."""
    try:
        return h5py.File(file, "r", locking=False) if isinstance(file, Path) else h5py.File(file, "r")
    except OSError as e:
        raise OSError(f"{url} is not an HDF5 file that h5py can open: {e}. {NAME} takes two urls: the CSV table, "
                      "then the HDF5 file of the stack") from e


def _grid(f: h5py.File, dataset: object, rows: int, table_url: str) -> tuple[int, int]:
    """Height and width of a plane as hdf5-zip-member-krokicki-134 presents the stack `dataset`: its first
    stored dimension is the plane (z), the other two are y, x, or x, y for a MATLAB variable, whose dimensions
    are stored reversed. Left out, `dataset` is the file's one array of numbers. Refused unless the stack has
    one plane per data row of the table."""
    datasets = _numeric(f)
    if dataset is None and len(datasets) == 1:
        ds = datasets[0]
    elif not isinstance(dataset, str) or not dataset:
        raise ValueError(f"params.dataset is needed, the HDF5 path of the stack (got {dataset!r}): the file does "
                         f"not hold just one array of numbers; {_offers(datasets)}")
    else:
        ds = f.get(dataset)
        if not isinstance(ds, h5py.Dataset) or ds.dtype.kind not in "biuf":
            raise ValueError(f"params.dataset: no array of numbers {dataset!r} in the file; {_offers(datasets)}")
    name = ds.name.lstrip("/")
    stored = [int(n) for n in ds.shape]
    if ds.ndim != 3:
        raise ValueError(f"params.dataset {name!r} is stored as {stored}: the stack is a rank 3 dataset whose "
                         f"first stored dimension is the plane; {_offers(datasets)}")
    if stored[0] != rows:
        raise ValueError(f"the table {table_url} has {rows} data rows and dataset {name!r} is stored as {stored}, "
                         f"{stored[0]} planes: row k is the class of plane k only where there are as many rows as "
                         f"planes; {_offers(datasets)}")
    return (stored[2], stored[1]) if "MATLAB_class" in ds.attrs else (stored[1], stored[2])


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 2:
        raise ValueError(f"{NAME} takes two urls, the CSV table and then the HDF5 file of the stack its rows "
                         f"describe, got {len(src.urls)}: {list(src.urls)}")
    table_url, stack_url = src.urls
    header, rows, lines = _table(_whole(io, table_url, "the table"), table_url)
    column = src.params.get("column")
    values = _column(header, rows, lines, column, table_url)
    if not values:
        raise ValueError(f"the table {table_url} has a header and no data rows; {_columns(header, rows)}")
    ids = _ids(values, src.params.get("classes"), str(column).strip())
    fh: BinaryIO | None = None
    try:
        fh = io.open(stack_url)
        f = _hdf5(fh, stack_url)
    except NeedsFetch:      # a deflated zip member, or a server without Range: the file is staged whole
        f = _hdf5(io.fetch(stack_url), stack_url)
    try:
        with f:
            height, width = _grid(f, src.params.get("dataset"), len(values), table_url)
    finally:
        if fh is not None:
            fh.close()
    return _ClassPlanes(ids, height, width)
