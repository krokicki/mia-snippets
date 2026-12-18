"""The per-image class column of a CSV table as a label over TIFFs of differing height and width that are members
of a zip, on the canvas planes of tiff-grey-lut-zip-canvas-glob-i493: plane k holds the class of image k on the
pixels image k occupies, and 0 around them.

Such a dataset is a zip of single-plane TIFFs, one per image and not all of one size, and a CSV beside it with one
row per image: a column with the image's file name and a column with its class as text (Zenodo 15689363:
`images.zip` with 229 `images/<Class><NNN>.tif`, and `split0.csv` with the columns `nombre_foto`, `clase`, `set`).
The images are read by tiff-grey-lut-zip-canvas-glob-i493, zyx, one image per z plane, each unchanged in the centre
of a canvas (height, width) with 0 around it. This snippet presents the table on those planes, zyx uint8: the same
members (`params.glob`), in the same order (`params.key`, digit runs comparing as numbers), on the same canvas
(`params.canvas`, or the largest height and the largest width among the images), and the rectangle image k
occupies, rows (H - h) // 2 to + h and columns (W - w) // 2 to + w, filled with the 1-based position in
`params.classes` of the class of image k's row. The fill around an image is 0: it is no image, so it has no class.

The table and the members must be the same set of images: a member without a row, a row without a member, two
rows for one image and a class value the binding does not name are each refused, naming them. The table is fetched
whole and each zip's directory is read when the array is opened. Of an image only the height and width in its first
IFD are read (the start of the member is inflated up to the end of that IFD; no pixel is decoded): of every image
at open when the canvas is measured, of the first image at open and of image k when plane k is read when the canvas
is given.
"""
import csv
import re
import struct
from collections import Counter
from fnmatch import fnmatchcase
from io import StringIO
from pathlib import Path
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile, ZipInfo

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "csv-image-class-tiff-zip-canvas-glob-i1071"
RAW = "tiff-grey-lut-zip-canvas-glob-i493"                  # the snippet that reads the images on the same planes
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")     # classic and BigTIFF, either byte order
WIDTH, LENGTH = 256, 257                                    # the TIFF tags ImageWidth and ImageLength
WHOLE = {3: "H", 4: "I", 16: "Q"}                           # TIFF field types SHORT, LONG, LONG8 as struct codes
OFFER_MAX = 40              # folders, columns or values listed in an error
SHOWN = 12                  # a column with at most this many distinct values is listed with all of them
EXAMPLES = 10               # file names or rows named in an error
MAX_CLASSES = 255           # ids are uint8, and 0 is the fill
MAX_TABLE = 1 << 28         # bytes of a table this snippet reads whole
Key = tuple[str, ...]


# ---- the images: the members of the zips, their order and their sizes (as tiff-grey-lut-zip-canvas-glob-i493) ----

class _Zip:
    """One zip: its directory through `zipfile`, and the file it is read from (range reads, or a staged file)."""

    def __init__(self, url: str, number: int, io: IO) -> None:
        self.url, self.number = url, number     # its place among the urls
        try:
            self._fh: BinaryIO = io.open(url)   # a plain URL or a stored member of an outer zip: read by range
            self.zf = ZipFile(self._fh)
        except NeedsFetch:                      # a deflated member of an outer zip, a server without Range
            self._fh = open(io.fetch(url), "rb")
            self.zf = ZipFile(self._fh)
        self.size = self._fh.seek(0, 2)         # of the zip, in bytes

    def whole(self, io: IO) -> None:
        """Take the zip whole: one download in large pieces, staged once and kept for the jobs that follow, where
        range reads are a request for every member."""
        self._fh = open(io.fetch(self.url), "rb")
        self.zf = ZipFile(self._fh)


def _tiff_size(f: BinaryIO, name: str) -> tuple[int, int]:
    """(height, width) of the first image of the TIFF that `f` reads from its start: ImageLength and ImageWidth
    of its first IFD. The file is read up to the end of that IFD and no further: a few hundred bytes where the
    IFD follows the header, as ImageJ writes it, and the whole file where the IFD follows the pixels."""
    buf = bytearray()

    def first(n: int) -> bytearray:
        """The file's first `n` bytes."""
        if len(buf) < n:
            buf.extend(f.read(n - len(buf)))
        if len(buf) < n:
            raise ValueError(f"{name} starts like a TIFF but ends after {len(buf)} bytes, inside its header or "
                             f"before its first IFD (which needs {n})")
        return buf

    buf.extend(f.read(4))
    if bytes(buf) not in TIFF:
        raise ValueError(f"{name} is not a TIFF: its first bytes are {bytes(buf + f.read(4))!r}; params.glob must "
                         "match the images only")
    order = "<" if buf[:2] == b"II" else ">"
    if 43 in buf[2:4]:      # BigTIFF: offsets and counts of 8 bytes, entries of 20
        offset = struct.unpack_from(order + "Q", first(16), 8)[0]
        count_code, count_size, entry_size, word = "Q", 8, 20, 8
    else:
        offset = struct.unpack_from(order + "I", first(8), 4)[0]
        count_code, count_size, entry_size, word = "H", 2, 12, 4
    entries = struct.unpack_from(order + count_code, first(offset + count_size), offset)[0]
    first(offset + count_size + entries * entry_size)
    found: dict[int, int] = {}
    for at in range(offset + count_size, offset + count_size + entries * entry_size, entry_size):
        tag, kind = struct.unpack_from(order + "HH", buf, at)
        if tag in (WIDTH, LENGTH):
            count = struct.unpack_from(order + count_code.replace("H", "I"), buf, at + 4)[0]
            if kind not in WHOLE or count != 1:
                raise ValueError(f"{name}: TIFF tag {tag} ({'ImageWidth' if tag == WIDTH else 'ImageLength'}) has "
                                 f"field type {kind} and count {count}, not one whole number")
            found[tag] = struct.unpack_from(order + WHOLE[kind], buf, at + 4 + word)[0]
    if not found.get(WIDTH) or not found.get(LENGTH):
        raise ValueError(f"{name}: the first IFD of the TIFF ({entries} entries at byte {offset}) states no "
                         f"ImageWidth and ImageLength above 0 (found {found}), so the image has no size")
    return found[LENGTH], found[WIDTH]


class _File:
    """One image: its zip, its member, the name errors call it by and the file name its row is found by."""

    def __init__(self, z: _Zip, info: ZipInfo) -> None:
        self.zip, self.info = z, info
        self.name = f"{z.url}::{info.filename}"
        self.base = info.filename.rpartition("/")[2]
        self._size: tuple[int, int] | None = None

    def size(self) -> tuple[int, int]:
        """(height, width) from the file's header, read once."""
        if self._size is None:
            with self.zip.zf.open(self.info) as f:      # raises for an encrypted member
                self._size = _tiff_size(f, self.name)
        return self._size


def _natural(key: Key) -> list[list[tuple[int, int | str]]]:
    """Sort key under which digit runs compare as numbers (image 9 before image 10), and before any other text."""
    return [[(0, int(t)) if t.isdigit() else (1, t) for t in re.split(r"(\d+)", part) if t] for part in key]


def _offer(infos: list[ZipInfo]) -> str:
    """What a zip holds, as file counts by folder and extension: an error's reader chooses a glob from it."""
    counts: dict[str, dict[str, int]] = {}
    for info in infos:
        folder, _, base = info.filename.rpartition("/")
        ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
        by_ext = counts.setdefault(folder + "/" if folder else "(top level)", {})
        by_ext[ext] = by_ext.get(ext, 0) + 1
    lines = [f"{folder!r}: " + ", ".join(f"{n} {ext}" for ext, n in sorted(by_ext.items()))
             for folder, by_ext in sorted(counts.items())]
    more = [f"... ({len(lines)} folders in all)"] if len(lines) > OFFER_MAX else []
    return (f"it holds {len(infos)} files: " + "; ".join(lines[:OFFER_MAX] + more) + ". params.glob is the pattern "
            f"that the paired raw's snippet ({RAW}) is bound with")


def _images(urls: list[str], glob: object, key: object, io: IO) -> list[_File]:
    """The images in plane order, as tiff-grey-lut-zip-canvas-glob-i493 chooses and orders them: the members of
    each zip that are no folder and match the glob, ordered by key (what the capture groups of `key` hold in the
    base name, or the base name without its extension), digit runs comparing as numbers."""
    rx = None
    if key is not None:
        if not isinstance(key, str) or not key:
            raise ValueError(f"params.key must be a regular expression with a capture group, got {key!r}")
        try:
            rx = re.compile(key)
        except re.error as e:
            raise ValueError(f"params.key {key!r} is not a regular expression: {e}") from None
        if not rx.groups:
            raise ValueError(f"params.key {key!r} has no capture group; a file's key is what its groups capture")
    for url in urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the images (at most one '::'); the pattern "
                             "for the images inside it goes in params.glob")
    urls = [u for url in urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    by_key: dict[Key, _File] = {}
    for number, url in enumerate(urls):
        try:
            z = _Zip(url, number, io)
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}); the urls are the class table (a url ending .csv) and the "
                             "zip that holds the images, and params.glob names the images inside it") from e
        infos = [i for i in z.zf.infolist() if not i.is_dir()]
        if not isinstance(glob, str) or not glob:
            raise ValueError(f"params.glob is needed, a member name pattern such as 'images/*.tif' (got {glob!r}); "
                             f"{url}: {_offer(infos)}")
        matched = sorted((i for i in infos if fnmatchcase(i.filename, glob)), key=lambda i: i.filename)
        if not matched:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; {_offer(infos)}")
        for info in matched:
            file = _File(z, info)
            if rx is None:
                k: Key = (file.base.rpartition(".")[0] or file.base,)
            else:
                m = rx.fullmatch(file.base)
                if m is None:
                    raise ValueError(f"params.key {key!r} does not match the base name {file.base!r} of "
                                     f"{file.name}; it is matched against the whole base name of every file, "
                                     "extension included")
                k = tuple(g or "" for g in m.groups())
            if k in by_key:
                raise ValueError(f"{by_key[k].name} and {file.name} have the same key {k}; "
                                 + ("params.key must tell the files of one array apart" if rx is not None else
                                    "without params.key the key is the base name without its extension"))
            by_key[k] = file
    return [by_key[k] for k in sorted(by_key, key=_natural)]


# ---- the table: its columns, the class of each row and the row of each image ----

class _Table:
    """A CSV table as text: the header's names, and each data row with the line it ends on."""

    def __init__(self, url: str, header: list[str], rows: list[list[str]], lines: list[int]) -> None:
        self.url, self.header, self.rows, self.lines = url, header, rows, lines

    def column(self, index: int) -> list[str]:
        return [row[index] for row in self.rows]


def _more(items: list[str], limit: int) -> str:
    """`items` joined, cut at `limit` with the number left out."""
    rest = f" and {len(items) - limit} more" if len(items) > limit else ""
    return f"{', '.join(items[:limit]) or 'none'}{rest}"


def _counts(values: list[str]) -> str:
    """The distinct values with the rows that have each, as an error names them."""
    counts = Counter(values)
    return _more([f"{v!r} (x{counts[v]})" for v in sorted(counts)], OFFER_MAX)


def _columns(table: _Table) -> str:
    """What the table offers: each column, with its values and their rows when they are few, else examples."""
    out: list[str] = []
    for i, name in enumerate(table.header):
        values = table.column(i)
        distinct = len(set(values))
        if distinct <= SHOWN:
            out.append(f"{name!r} ({distinct} distinct: {_counts(values)})")
        else:
            examples = list(dict.fromkeys(values))[:3]
            out.append(f"{name!r} ({distinct} distinct, e.g. {', '.join(repr(v) for v in examples)})")
    return (f"the table has {len(table.rows)} rows and the columns {_more(out, OFFER_MAX)}. params.image_column is "
            "the one that holds each image's file name, params.class_column the one that holds its class")


def _read_table(path: Path, url: str) -> _Table:
    """The CSV at `path` (comma separated, UTF-8, a BOM accepted): a header line, then one row per image. Names
    and cells lose the blanks around them. Empty lines are passed over; a row with another number of fields than
    the header raises."""
    if path.stat().st_size > MAX_TABLE:
        raise ValueError(f"{url} is {path.stat().st_size} bytes, more than the {MAX_TABLE} of a class table this "
                         "snippet reads whole")
    data = path.read_bytes()
    if data[:4] == b"PK\x03\x04":
        raise ValueError(f"{url} is a zip, not a CSV table: the urls are the class table (a url ending .csv) and "
                         "the zip that holds the images")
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
            if not any(cell.strip() for cell in row):
                continue
            cells = [cell.strip() for cell in row]
            if header is None:
                header = cells
            elif len(cells) != len(header):
                raise ValueError(f"{url} line {reader.line_num}: {len(cells)} fields, but the header names "
                                 f"{len(header)} columns ({_more([repr(h) for h in header], OFFER_MAX)}); this "
                                 "snippet reads a comma separated table with a header line")
            else:
                rows.append(cells)
                lines.append(reader.line_num)
    except csv.Error as e:
        raise ValueError(f"{url} line {reader.line_num}: not CSV ({e})") from e
    if header is None or not rows:
        raise ValueError(f"{url} has no rows under a header line: not a table with one row per image")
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


def _class_ids(table: _Table, column: int, classes: object) -> list[int]:
    """Each row's class id: the 1-based position in `classes` of the row's value in the class column. Refused: a
    list that is no list of distinct names, and one that leaves out a value the column holds."""
    name = table.header[column]
    values = table.column(column)
    holds = f"column {name!r} holds {len(set(values))} distinct values, each with its rows: {_counts(values)}"
    named = [str(c).strip() if isinstance(c, (str, int)) and not isinstance(c, bool) else None
             for c in (classes if isinstance(classes, (list, tuple)) else [None])]
    if not named or None in named or "" in named or len(set(named)) != len(named) or len(named) > MAX_CLASSES:
        raise ValueError(f"params.classes is needed, the values of column {name!r} in class id order (id = "
                         f"position, from 1; each once, at most {MAX_CLASSES}; got {classes!r}); {holds}. Name "
                         "every one of these, in the order the record lists its classes")
    position = {str(c): k + 1 for k, c in enumerate(named)}
    counts = Counter(values)
    unnamed = [f"{v!r} (x{counts[v]}, first on line {table.lines[values.index(v)]})"
               for v in sorted(counts) if v not in position]
    if unnamed:
        raise ValueError(f"params.classes {list(position)} leaves out {len(unnamed)} of the values of the class "
                         f"column: {_more(unnamed, OFFER_MAX)}. A row whose value is not a class has no id, and "
                         f"nothing is left 0 for it; {holds}. Name every one of these")
    return [position[v] for v in values]


def _pair(table: _Table, column: int, files: list[_File]) -> list[int]:
    """For each image, in plane order, the index of its row: the one whose image column equals the member's file
    name (its name without folders, extension included). Refused: two rows for one image, a member without a row
    and a row without a member."""
    name = table.header[column]
    row_of: dict[str, int] = {}
    again: dict[str, list[int]] = {}            # an image named by several rows: the lines of all of them
    for k, image in enumerate(table.column(column)):
        if image in row_of:
            again.setdefault(image, [table.lines[row_of[image]]]).append(table.lines[k])
        row_of.setdefault(image, k)
    if again:
        twice = [f"{image!r} (x{len(at)}: lines {_more([str(n) for n in at], 3)})" for image, at in again.items()]
        raise ValueError(f"column {name!r} of {table.url} names {len(again)} images more than once: "
                         f"{_more(twice, EXAMPLES)}. An image has one row, and this snippet does not choose "
                         f"between two; {_columns(table)}")
    bases = {file.base for file in files}       # distinct: two members with one file name have one key, refused
    no_row = [file.name for file in files if file.base not in row_of]
    no_member = [image for image in row_of if image not in bases]
    if no_row or no_member:
        found = [f"{len(files)} members match the glob and column {name!r} names {len(row_of)} images"]
        if no_row:
            found.append(f"{len(no_row)} members have no row: {_more([repr(n) for n in no_row], EXAMPLES)}")
        if no_member:
            listed = [f"{image!r} (line {table.lines[row_of[image]]})" for image in no_member]
            found.append(f"{len(no_member)} rows have no member: {_more(listed, EXAMPLES)}")
        raise ValueError(f"the table and the zip do not name the same images: {'; '.join(found)}. A row is matched "
                         f"by the member's file name without folders, extension included (the first is "
                         f"{files[0].name!r} -> {files[0].base!r}); {_columns(table)}")
    return [row_of[file.base] for file in files]


# ---- the label ----

class _ClassCanvas:
    """zyx uint8, one plane per image: the class id of image k on the pixels image k occupies in the centre of
    its plane, 0 on the rest."""

    def __init__(self, files: list[_File], ids: np.ndarray, classes: list[str], canvas: tuple[int, int],
                 measured: bool) -> None:
        self._files, self._ids = files, ids             # one file and one uint8 id per z plane
        self._canvas, self._measured = canvas, measured
        self.classes = classes                          # the class names in id order: id = position, from 1
        self.axes: str = "zyx"                          # z is there for one image too
        self.shape: tuple[int, ...] = (len(files), *canvas)
        self.dtype: np.dtype = np.dtype(np.uint8)
        self.voxel_size_nm: dict[str, float] | None = None      # a class table has none, and the raw states none
        # measured: every size is known and a read touches no file. Given: plane k costs the header of image k,
        # which is the start of its member, or all of it when the IFD follows the pixels
        self.access: str = "chunk" if measured else "plane"

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = (region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z], y, x)    # IndexError when out of range, like numpy
        planes = [self._plane(k, y, x) for k in range(len(self._files))[z]]
        if not planes:      # an empty z range, as numpy
            empty = np.logical_and.outer(np.zeros(self._canvas[0], bool)[y], np.zeros(self._canvas[1], bool)[x])
            return np.zeros((0, *empty.shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """The region (y, x) of plane k: image k's class id where the region meets the image, 0 elsewhere."""
        file = self._files[k]
        (h, w), (H, W) = file.size(), self._canvas
        if h > H or w > W:
            hint = ("the file changed since open" if self._measured else
                    "nothing is cropped, so give the canvas the paired raw is bound with, one that holds the "
                    "largest image, or leave params.canvas out and the snippet measures it itself")
            raise ValueError(f"{file.name}: the image is {h}x{w} (height x width), larger than the canvas {H}x{W}; "
                             f"{hint}")
        rows, cols = np.zeros(H, bool), np.zeros(W, bool)
        rows[(H - h) // 2:(H - h) // 2 + h] = True      # where the raw's snippet puts the image: in the centre
        cols[(W - w) // 2:(W - w) // 2 + w] = True
        inside = np.logical_and.outer(rows[y], cols[x])     # IndexError for a row or column that is not there
        return np.asarray(inside, dtype=self.dtype) * self._ids[k]


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_table(url: str) -> bool:
    """Whether the url names the table: its path ends .csv (a query and a trailing /content left out)."""
    path = url.partition("?")[0].partition("#")[0].lower()
    return path.removesuffix("/content").endswith(".csv")


def open_array(src: Source, io: IO) -> Array:
    tables = [u for u in src.urls if _is_table(u)]
    zips = [u for u in src.urls if not _is_table(u)]
    if len(tables) != 1 or not zips:
        raise ValueError(f"{NAME} takes the class table (one url ending .csv) and the zip that holds the images "
                         f"(every other url, as the paired raw is bound with), got {list(src.urls)}")
    canvas = src.params.get("canvas")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "without it the snippet measures the largest height and width itself")
    table = _read_table(io.fetch(tables[0]), tables[0])
    image_column = _column(table, src.params.get("image_column"), "image_column", "each image's file name")
    class_column = _column(table, src.params.get("class_column"), "class_column", "each image's class")
    row_ids = _class_ids(table, class_column, src.params.get("classes"))
    files = _images(zips, src.params.get("glob"), src.params.get("key"), io)
    rows = _pair(table, image_column, files)
    ids = np.array([row_ids[r] for r in rows], dtype=np.uint8)
    classes = [str(c).strip() for c in src.params["classes"]]
    if canvas is not None:
        h, w = files[0].size()      # the first image's header only: the others are checked when read
        if h > canvas[0] or w > canvas[1]:
            raise ValueError(f"{files[0].name}: the image is {h}x{w} (height x width), larger than params.canvas "
                             f"{canvas[0]}x{canvas[1]}; nothing is cropped, so give the canvas the paired raw is "
                             "bound with, one that holds the largest image, or leave params.canvas out and the "
                             "snippet measures the largest height and width itself")
        return _ClassCanvas(files, ids, classes, (canvas[0], canvas[1]), False)
    # Measuring reads the header of every image. The raw's snippet measures the same canvas from the same members
    # and takes a zip whose matched members are half of it or more whole; so does this one, by the same rule, so
    # that the two share one staged file and the label asks for no range of its own.
    for z in {f.zip.url: f.zip for f in files}.values():
        if 2 * sum(f.info.compress_size for f in files if f.zip is z) >= z.size:
            z.whole(io)
    # in the order the images lie in their zip: a range-read zip is then read front to back
    sizes = [f.size() for f in sorted(files, key=lambda f: (f.zip.number, f.info.header_offset))]
    return _ClassCanvas(files, ids, classes, (max(s[0] for s in sizes), max(s[1] for s in sizes)), True)
