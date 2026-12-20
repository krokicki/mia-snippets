"""A label only: the nucleus points that one CSV table per image holds, marked on the grid of JPEG images that are
members of the same zip, one image per z plane. An image and its table are paired by the number their file names
start with (`0001-ASC-US-1170-19--1-_jpg.rf.<hash>.jpg` and `0001.csv`), never by a name inside the table.

The one url names the zip. `params.glob` picks the images among its members, the raw's own pattern, and plane k is
the k-th match in member name order, as the raw has it. `params.tables` picks the tables. A table is comma-separated
text with a header line that names the columns nucleus_x and nucleus_y (and bethesda_system, the class); any other
column is not read:

  image_id,image_filename,image_doi,cell_id,bethesda_system,nucleus_x,nucleus_y
  401,192fdf242a51220e.png,null,11535,Negative,786,338

A row marks the one pixel that holds its point, row floor(nucleus_y - origin) and column floor(nucleus_x - origin),
with its 1-based row number in its table or, given `params.classes`, with the 1-based position of its
bethesda_system value in that list. Every other pixel is 0.

`open_array` reads the zip's directory, the header of the first image (height and width; nothing is decoded) and
the table of every image, so that a missing table, a row, a class or a point that does not fit raises there with
what the zip and the tables hold. `read` paints a plane from the rows read at open, after it has read the header of
that plane's image, which must have the first image's size.
"""
import csv
from collections import Counter
from fnmatch import fnmatchcase
from math import floor, isfinite
from zipfile import BadZipFile, ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

X, Y, CLASS = "nucleus_x", "nucleus_y", "bethesda_system"
ID_MAX = 65535          # the label is uint16
SHOWN = 12              # names or values listed in an error before it is cut
HEAD = 1 << 16          # bytes of an image read at a time until its frame header is found
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}

Row = tuple[int, float, float, str]     # line in its table, x, y, class text ('' when the table has no class column)


def _cut(items: list[str], shown: int = SHOWN) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items)} in all)" if len(items) > shown else "")


def _base(member: str) -> str:
    return member.rpartition("/")[2]


def _number(member: str) -> int | None:
    """The whole number a member's file name starts with ('0514-ASCUS-K25144-18_jpg.rf.8ebe.jpg' -> 514)."""
    base = _base(member)
    digits = base[:len(base) - len(base.lstrip("0123456789"))]
    return int(digits) if digits else None


def _folders(names: list[str]) -> str:
    """Members as file counts by folder and extension: what params.glob and params.tables choose from."""
    kinds = Counter(f"{n.rpartition('/')[0]}/*{'.' + _base(n).rpartition('.')[2] if '.' in _base(n) else ''}"
                    for n in names)
    return _cut([f"{count} {kind!r}" for kind, count in sorted(kinds.items())]) or "no file"


def _bases(names: list[str], shown: int = 5) -> str:
    return _cut([repr(_base(n)) for n in names], shown)


def _orientation(exif: bytes) -> int | None:
    """The Orientation tag (0x0112) of a TIFF-structured Exif block's first IFD, or None."""
    order = {b"II": "little", b"MM": "big"}.get(exif[:2])
    if order is None or len(exif) < 8:
        return None
    ifd = int.from_bytes(exif[4:8], order)
    for k in range(int.from_bytes(exif[ifd:ifd + 2], order)):
        entry = exif[ifd + 2 + 12 * k:ifd + 14 + 12 * k]
        if len(entry) == 12 and int.from_bytes(entry[:2], order) == 0x0112:
            return int.from_bytes(entry[8:10], order)
    return None


def _frame(data: bytes, where: str) -> tuple[int, int] | None:
    """(height, width) from the segments before the scan of a JPEG that starts with `data`; None when `data` ends
    before the frame header. Nothing is decoded."""
    if data[:2] != b"\xff\xd8":
        raise ValueError(f"{where} is not a JPEG (it starts {data[:8]!r}); this snippet places the points on the "
                         "grid of JPEG images, read from their headers: params.glob must pick JPEGs only")
    pos, orientation = 2, None
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            raise ValueError(f"{where}: not a JPEG segment at byte {pos}")
        marker = data[pos + 1]
        if marker == 0xFF:                                          # a fill byte before the marker
            pos += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:        # markers without a length
            pos += 2
            continue
        if marker in (0xD9, 0xDA):                                  # the end or a scan: no frame header before it
            raise ValueError(f"{where}: a JPEG without a frame header before its image data")
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        if marker in SOF:
            if pos + 9 > len(data):
                return None
            ny, nx = int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big")
            if not (ny and nx):
                raise ValueError(f"{where}: its JPEG frame header gives {ny} x {nx} (height x width)")
            if orientation not in (None, 0, 1):
                raise ValueError(f"{where}: Exif orientation {orientation}, so the stored pixels are not the "
                                 "picture as it is shown, and the tables do not say which of the two their points "
                                 "are in; this snippet does not guess")
            return ny, nx
        if marker == 0xE1 and orientation is None:
            if pos + 2 + length > len(data):
                return None
            if data[pos + 4:pos + 10] == b"Exif\x00\x00":
                orientation = _orientation(data[pos + 10:pos + 2 + length])
        pos += 2 + length
    return None


def _header(zf: ZipFile, name: str, where: str) -> tuple[int, int]:
    """(height, width) of the JPEG member `name`, from as much of its start as holds the frame header."""
    with zf.open(name) as fh:
        data = fh.read(HEAD)
        while (frame := _frame(data, where)) is None:
            more = fh.read(HEAD)
            if not more:
                raise ValueError(f"{where}: a JPEG that ends before its frame header")
            data += more
    return frame


def _finite(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if isfinite(value) else None


def _rows(data: bytes, where: str, classes: bool) -> list[Row]:
    """The points of one table, in file order."""
    try:
        if b"\0" in data:
            raise ValueError("it holds NUL bytes")
        text = data.decode("utf-8-sig")
    except ValueError as e:
        raise ValueError(f"{where} is not a text table (it starts {data[:16]!r}): {e}") from None
    reader = csv.reader(text.splitlines(keepends=True))
    header: list[str] | None = None
    out: list[Row] = []
    for fields in reader:
        if not any(field.strip() for field in fields):
            continue
        if header is None:
            header = [field.strip() for field in fields]
            needed = [X, Y] + ([CLASS] if classes else [])
            if any(header.count(column) != 1 for column in needed):
                raise ValueError(f"{where}: its first line names the columns {header}, not {' and '.join(needed)} "
                                 f"once each. A table is comma-separated text with a header line; {X} is a "
                                 f"point's distance from the image's left edge and {Y} from its top edge, in "
                                 f"pixels" + (f", and {CLASS} its class (params.classes asks for it)" * classes))
            ix, iy, ic = header.index(X), header.index(Y), header.index(CLASS) if CLASS in header else None
            continue
        x, y = (_finite(fields[ix]), _finite(fields[iy])) if len(fields) == len(header) else (None, None)
        if x is None or y is None:
            raise ValueError(f"{where} line {reader.line_num}: {fields} is not {len(header)} comma-separated "
                             f"fields with numbers in the columns {X} and {Y} of the header {header}")
        out.append((reader.line_num, x, y, "" if ic is None else fields[ic].strip()))
    if header is None:
        raise ValueError(f"{where} is empty: a table has at least its header line")
    if len(out) > ID_MAX:
        raise ValueError(f"{where}: {len(out)} rows exceed the {ID_MAX} that the uint16 row numbers hold")
    return out


class _Points:
    """The points of one table per z plane, axes zyx, uint16: a point's pixel holds its id, every other pixel 0."""

    def __init__(self, zf: ZipFile, url: str, images: list[str], marks: list[list[tuple[int, int, int]]],
                 yx: tuple[int, int]) -> None:
        self._zf, self._url, self._images, self._marks, self._yx = zf, url, images, marks, yx
        self._seen = {0}                                    # planes whose image is known to have the first's size
        self._last: tuple[int, np.ndarray] | None = None    # the last plane painted
        self.axes = "zyx"                                   # z is the image, also when there is only one
        self.shape = (len(images), *yx)
        self.dtype = np.dtype("uint16")
        self.voxel_size_nm = None       # neither the tables nor a JPEG's print density state a pixel size
        self.access = "plane"           # one image per plane: a read costs the start of that image, for its header

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._images))[z])[inner]      # IndexError out of range, like numpy
        planes = [self._plane(k)[inner] for k in range(len(self._images))[z]]
        if planes:
            return np.stack(planes)
        return np.zeros((0,) + np.zeros(self._yx, bool)[inner].shape, self.dtype)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._check(k)
            out = np.zeros(self._yx, self.dtype)
            for row, column, value in self._marks[k]:
                out[row, column] = value
            self._last = (k, out)
        return self._last[1]

    def _check(self, k: int) -> None:
        """Plane k lies on the grid of its own image, which must be the first image's: an array has one shape."""
        if k in self._seen:
            return
        name = self._images[k]
        yx = _header(self._zf, name, f"{self._url}::{name}")
        if yx != self._yx:
            raise ValueError(f"{self._url}::{name} (plane {k}) is [height, width] {list(yx)}, where the array's "
                             f"first image, {_base(self._images[0])!r}, is {list(self._yx)}. An array has one "
                             "shape: narrow params.glob, in the raw and in its labels alike, to the images of one "
                             "size, one array per size")
        self._seen.add(k)


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be, else staged whole (a server without Range, or a zip that
    is a deflated member of another)."""
    try:
        try:
            return ZipFile(io.open(url))
        except NeedsFetch:
            return ZipFile(io.fetch(url))
    except BadZipFile:
        raise ValueError(f"{url} is not a zip file; the url names the zip that holds the images and their tables, "
                         "params.glob the images inside it and params.tables the tables") from None


def _span(values: list[float]) -> str:
    return f"{min(values):g} to {max(values):g}"


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, tables, origin, classes = (p.get(k) for k in ("glob", "tables", "origin", "classes"))
    if len(src.urls) != 1:
        raise ValueError(f"the urls must be one url that names the zip, got {list(src.urls)}; the patterns for "
                         "the images and the tables inside it go in params.glob and params.tables")
    url = src.urls[0]
    zf = _open_zip(url, io)
    names = [n for n in zf.namelist() if not n.endswith("/")]
    for key, value, what in (("glob", glob, "the images, as the raw's glob does, such as '*/images/*.jpg'"),
                             ("tables", tables, "the tables, such as '*/labels/csv/*.csv'")):
        if not isinstance(value, str) or not value:
            raise ValueError(f"params.{key} must be a pattern over the zip's member names (fnmatch; `*` also "
                             f"crosses `/`) that picks {what}; got {value!r}; the zip holds {_folders(names)}")
    images = sorted(n for n in names if fnmatchcase(n, glob))
    found = sorted(n for n in names if fnmatchcase(n, tables))
    for key, pattern, matched in (("glob", glob, images), ("tables", tables, found)):
        if not matched:
            raise ValueError(f"no member of {url} matches params.{key} {pattern!r}; the zip holds {_folders(names)}")
        unnumbered = [n for n in matched if _number(n) is None]
        if unnumbered:
            raise ValueError(f"{len(unnumbered)} of the {len(matched)} members matching params.{key} {pattern!r} "
                             f"have a file name that starts with no number: {_bases(unnumbered)}, in "
                             f"{_folders(unnumbered)}. "
                             "An image and its table are paired by the number their file names start with "
                             "('0001-....jpg' and '0001.csv'); narrow the pattern to the files that have one")
        count = Counter(map(_number, matched))
        shared = sorted(n for n in matched if count[_number(n)] > 1)
        if shared:
            raise ValueError(f"{len(shared)} of the {len(matched)} members matching params.{key} {pattern!r} "
                             f"share the number their file name starts with, such as {_bases(shared, 2)}; "
                             f"they are {_folders(shared)}. The number pairs an image with its table, so it "
                             "must name one file: narrow the pattern to one of these")
    table_of = {_number(n): n for n in found}
    missing = [n for n in images if _number(n) not in table_of]
    if missing:
        raise ValueError(f"{len(missing)} of the {len(images)} images matching params.glob {glob!r} have no table "
                         f"of their number among the {len(found)} members matching params.tables {tables!r} "
                         f"({_bases(found)}): {_bases(missing, SHOWN)}. Every image of "
                         "a point label needs its table: correct params.tables, or narrow params.glob (in the raw "
                         "as well) to the images that have one")

    yx = _header(zf, images[0], f"{url}::{images[0]}")
    rows = [_rows(zf.read(table_of[_number(n)]), f"{url}::{table_of[_number(n)]}", classes is not None)
            for n in images]                    # zipfile inflates each member and checks its CRC
    xs = [x for table in rows for _, x, _, _ in table]
    ys = [y for table in rows for _, _, y, _ in table]
    ranges = (f"over the {len(xs)} points of the {len(images)} tables {X} runs from {_span(xs)} and {Y} from "
              f"{_span(ys)}, on images {yx[1]} wide and {yx[0]} high (the first one's header)") if xs else (
              f"the {len(images)} tables hold no point")
    if origin not in (0, 1) or isinstance(origin, bool):
        raise ValueError(f"params.origin must be 0 or 1, got {origin!r}: the {X} and the {Y} that the tables give "
                         "the image's first (upper left) pixel; it is subtracted from every coordinate. The "
                         f"tables cannot say which it is, the deposit's documentation does; {ranges}")
    if classes is not None:
        values = Counter(c for table in rows for _, _, _, c in table)
        counted = sorted(values.items(), key=lambda item: (-item[1], item[0]))
        holds = (f"the column {CLASS} holds, over the {len(images)} tables: "
                 + (", ".join(f"{v!r} ({n} row{'s' * (n > 1)})" for v, n in counted) or "no row"))
        if not (isinstance(classes, list) and classes and all(isinstance(c, str) and c.strip() for c in classes)
                and len({c.strip() for c in classes}) == len(classes) <= ID_MAX):
            raise ValueError(f"params.classes must be a list of the distinct {CLASS} values in the order of their "
                             f"ids (the first is 1), got {classes!r}; {holds}")
        ids = {c.strip(): i for i, c in enumerate(classes, start=1)}
        unlisted = sorted(set(values) - set(ids))
        if unlisted:
            raise ValueError(f"params.classes {classes} lacks {unlisted}, which rows of the tables hold; {holds}")

    marks: list[list[tuple[int, int, int]]] = []
    outside: list[str] = []
    for image, table in zip(images, rows):
        where = f"{url}::{table_of[_number(image)]}"
        taken: dict[tuple[int, int], tuple[int, int]] = {}      # pixel -> (the line that marks it, its id)
        plane = []
        for number, (line, x, y, cls) in enumerate(table, start=1):
            row, column = floor(y - origin), floor(x - origin)
            if not (0 <= row < yx[0] and 0 <= column < yx[1]):
                outside.append(f"{_base(where)} line {line} ({X} {x:g}, {Y} {y:g})")
                continue
            value = number if classes is None else ids[cls]
            first = taken.setdefault((row, column), (line, value))
            if first[1] != value:
                raise ValueError(f"{where}: lines {first[0]} and {line} mark the same pixel (row {row}, column "
                                 f"{column}) with the ids {first[1]} and {value}, and a pixel holds one; this "
                                 "snippet drops no point")
            plane.append((row, column, value))
        marks.append(plane)
    if outside:
        raise ValueError(f"{len(outside)} of the {len(xs)} points lie outside their image with params.origin "
                         f"{origin}: {_cut(outside)}; {ranges}. Nothing is clipped: the tables are not in the "
                         "pixels of the images that params.glob picks (another copy of the images, of another "
                         "size?), or the origin is the other one")
    return _Points(zf, url, images, marks, yx)
