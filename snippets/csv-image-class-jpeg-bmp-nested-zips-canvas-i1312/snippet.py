"""The per-image class column of a CSV table as a label over JPEG and BMP images that lie in a zip, or in zips
nested in it, on the canvas planes of the snippets that read those images: plane k holds the class of image k on
the pixels image k occupies in the centre of its plane, and 0 around them (`zyx`, uint8).

Such a dataset is one zip (often a zip in the zip a repository serves) that holds the images and, beside them, a
CSV with one row per image: a column with the image's path and columns with what was scored on it. The images are
read by jpeg-nested-zips-colour-canvas-glob-i1109 (JPEG) or bmp-png-tiff-zip-canvas-mixed-samples-i944 (24-bit
BMP), one image per z plane, each unchanged in the centre of a canvas. This snippet takes the url and the `glob`
of that raw and presents one column of the table on the same planes:

- the url names a zip `io` can address (a plain zip url, or `<outer zip url>::<inner zip member>`), and
  `params.glob` goes on from there with one fnmatch pattern per zip level, the levels separated by `::`;
- `params.table` names the CSV the same way, below the same url;
- a row belongs to the image whose member name ends with the row's cell in `params.image_column`, at a folder
  boundary (`2PN/P001_E01_2PN.bmp` for the member `2PN_Embryo_Day_2/2PN/P001_E01_2PN.bmp`);
- the rectangle image k occupies, rows (H - h) // 2 to + h and columns (W - w) // 2 to + w, holds the 1-based
  position in `params.classes` of the image's value in `params.class_column`; an image whose value is one of
  `params.unlabelled` (an empty cell: nothing was recorded) has no class and its plane is 0 throughout.

The table may hold rows of images the glob does not match (the other arrays of the binding); every image the glob
matches must have exactly one row. `open_array` reads the zips' directories, the table and the header of every
image (a JPEG's frame header, the first 54 bytes of a BMP); no pixel is decoded, and `read` touches no file.
"""
import csv
import re
from collections import Counter
from collections.abc import Iterator
from fnmatch import fnmatchcase
from io import BytesIO, StringIO
from typing import BinaryIO, NamedTuple
from zipfile import BadZipFile, ZipFile, ZipInfo

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "csv-image-class-jpeg-bmp-nested-zips-canvas-i1312"
BY_PATH = "jpeg-nested-zips-colour-canvas-glob-i1109"       # orders its planes by nested path, names as strings
BY_NUMBER = "bmp-png-tiff-zip-canvas-mixed-samples-i944"    # orders them by base name, digit runs as numbers
SOI, BMP = b"\xff\xd8", b"BM"
# the frame headers SOF0 to SOF15, which hold the size; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC) are other segments
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})    # markers with no length field: TEM, RSTn, SOI
BMP_HEAD = 54               # a BMP's file header (14 bytes) and its BITMAPINFOHEADER (40)
HEAD = 4096                 # bytes of a member read for its header; a JPEG that has its frame header later is read whole
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
GAP = 1 << 20               # members closer together than io's 1 MiB blocks are read in one request ...
RUN = 64 << 20              # ... of at most this many bytes
PIECE = 4 << 20             # a nested zip is inflated into memory in pieces of this many bytes
LISTED = 12                 # patterns or files an error lists
OFFER_MAX = 40              # columns or values an error lists
SHOWN = 12                  # a column with at most this many distinct values is listed with all of them
EXAMPLES = 10               # repeated cells named in an error
MAX_CLASSES = 255           # ids are uint8, and 0 is the fill
MAX_TABLE = 1 << 28         # bytes of a table this snippet reads whole
SEP = "::"
NOT_A_ZIP = "; every level of a pattern but the last chooses zips"

Size = tuple[int, int]      # (height, width)
Path = tuple[str, ...]      # a url, then one member name per zip level below it


# ---- the zips: the url's, and the zips nested in it ----

def _sidecar(name: str) -> bool:
    """A file macOS's Archive Utility adds to a zip: the `__MACOSX/` tree, a `.DS_Store`, an AppleDouble `._*`."""
    *folders, file = name.split("/")
    return "__MACOSX" in folders or file == ".DS_Store" or file.startswith("._")


def _nested(url: str) -> int:
    """The number of `::` in a url's path (not in an IPv6 host)."""
    return url.count(SEP, max(url.find("/", url.find("://") + 3), 0))


class _Held:
    """A zip's file with one run of its bytes held in memory, for zipfile to read through. `io` serves every read
    of a file it reads by range from 1 MiB blocks, so the many small reads that zipfile makes of a member are
    answered from one read of the run they lie in; a read outside the run goes to the file. A file on disk (a
    staged zip, one in the raw cache) is read as it is and holds nothing."""

    def __init__(self, f: BinaryIO) -> None:
        self._f, self._start, self._run = f, 0, b""
        try:
            f.fileno()
            self._on_disk = True
        except OSError:         # io's range file has no descriptor
            self._on_disk = False

    def hold(self, start: int, end: int) -> None:
        if not self._on_disk:
            self._f.seek(start)
            self._start, self._run = start, self._f.read(end - start)      # short at the end of the zip

    def drop(self) -> None:
        self._run = b""

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._f.tell()

    def seek(self, pos: int, whence: int = 0) -> int:
        return self._f.seek(pos, whence)

    def read(self, n: int = -1) -> bytes:
        k = self._f.tell() - self._start
        if 0 <= k and 0 <= n and k + n <= len(self._run):
            self._f.seek(n, 1)
            return self._run[k:k + n]
        return self._f.read(n)


class _Zip:
    """One zip of a nested path: read through `io` (`file` is then what zipfile reads it through), or held in
    memory, inflated from the zip around it (`file` None)."""

    def __init__(self, name: str, zf: ZipFile, file: _Held | None) -> None:
        self.name, self.zip, self.file = name, zf, file
        # a name the directory lists twice is read as zipfile reads it, from its last entry
        self.members = {i.filename: i for i in zf.infolist() if not i.is_dir() and not _sidecar(i.filename)}

    def span(self, info: ZipInfo, data: int) -> tuple[int, int]:
        """The bytes of the zip that hold `info`'s local header and the first `data` bytes of its data."""
        return info.header_offset, info.header_offset + 30 + len(info.filename.encode()) + SLACK + data

    def hold(self, start: int, end: int) -> None:
        if self.file is not None:
            self.file.hold(start, end)

    def drop(self) -> None:
        if self.file is not None:
            self.file.drop()

    def inflate(self, member: str) -> BytesIO:
        """A member whole, as a file in memory, inflated piece by piece; zipfile checks its CRC at the end."""
        info, out = self.members[member], BytesIO()
        if info.compress_size <= RUN:
            self.hold(*self.span(info, info.compress_size))
        try:
            with self.zip.open(info) as f:
                while piece := f.read(PIECE):
                    out.write(piece)
        finally:
            self.drop()
        return out


class _Zips:
    """The zips below one url. One that `io` can address (the url's zip, and a zip that is a member of a plain
    url's zip) is read through `io`, by range when it can be and staged whole when it cannot (a deflated member, a
    server without Range): the address the raw's snippet reads it at, so the two share one staged file. A zip
    nested deeper is inflated in memory from the zip around it and let go when the walk leaves it."""

    def __init__(self, io: IO) -> None:
        self._io = io
        self._through_io: dict[Path, _Zip] = {}

    def zip(self, path: Path, above: _Zip | None = None) -> _Zip:
        if len(path) == 1 or (len(path) == 2 and not _nested(path[0])):
            if path not in self._through_io:
                self._through_io[path] = self._open(path)
            return self._through_io[path]
        above = above or self.zip(path[:-1])
        try:
            return _Zip(SEP.join(path), ZipFile(above.inflate(path[-1])), None)
        except BadZipFile as e:
            raise ValueError(f"{SEP.join(path)} is not a zip ({e}){NOT_A_ZIP}") from None

    def _open(self, path: Path) -> _Zip:
        url = SEP.join(path)
        try:
            try:                # a server that ignores Range says so at the first read, of the zip's directory
                file = _Held(self._io.open(url))
                zf = ZipFile(file)
            except NeedsFetch:
                file = _Held(open(self._io.fetch(url), "rb"))
                zf = ZipFile(file)
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}){NOT_A_ZIP * (len(path) > 1)}") from None
        return _Zip(url, zf, file)

    def walk(self, path: Path, levels: list[str], z: _Zip | None = None) -> Iterator[tuple[_Zip, Path, list[str]]]:
        """Each zip below `path` that the patterns `levels` lead to, with the members the last pattern chooses in
        it, sorted: every pattern but the last chooses zips among the members of the zip above. In order of the
        nested path, names compared as strings level by level."""
        z = z or self.zip(path)
        names = sorted(n for n in z.members if fnmatchcase(n, levels[0]))
        if len(levels) == 1:
            if names:
                yield z, path, names
            return
        for n in names:
            yield from self.walk((*path, n), levels[1:], self.zip((*path, n), z))

    def files(self, url: str) -> list[Path]:
        """Every file below the url's zip by its nested path (without the url): the members, and those of the
        zips nested in it (members named `.zip`, to any depth); macOS sidecars left out."""
        found: list[Path] = []

        def descend(path: Path, z: _Zip) -> None:
            for n in sorted(z.members):
                if n.lower().endswith(".zip"):
                    try:
                        descend((*path, n), self.zip((*path, n), z))
                        continue
                    except ValueError:      # named .zip, but not one: a file like any other
                        pass
                found.append((*path[1:], n))

        descend((url,), self.zip((url,)))
        return found


def _offers(files: list[Path]) -> str:
    """What a url's zip offers a glob, for an error message: its files as patterns that can be given as
    params.glob, each with its number of files and a first file. The patterns name each file's folders, its
    extension and the zips it lies in; where that makes more than LISTED patterns, the zips' names are written
    `*`, and then the folders' too."""
    def pattern(file: Path, wild: int) -> str:
        levels = []
        for depth, name in enumerate(file):
            *folders, base = name.split("/")
            ext = "." + base.rpartition(".")[2] if "." in base.strip(".") else ""
            if depth == len(file) - 1 or wild >= 1:
                base = "*" + ext
            if wild >= 2:
                folders = ["*"] * len(folders)
            levels.append("/".join([*folders, base]))
        return SEP.join(levels)

    if not files:
        return "no file (macOS sidecars left out)"
    found: dict[str, list[Path]] = {}
    for wild in (0, 1, 2):
        found = {}
        for file in files:
            found.setdefault(pattern(file, wild), []).append(file)
        if len(found) <= LISTED:
            break
    lines = [f"'{glob}' ({len(matched)} file{'s' * (len(matched) > 1)}; e.g. {SEP.join(matched[0])})"
             for glob, matched in sorted(found.items(), key=lambda kv: (kv[0].count(SEP), kv[0]))]
    return (_more(lines, LISTED, "; ") + f" ('{SEP}' goes into a nested zip; macOS sidecars left out)")


def _more(items: list[str], limit: int, sep: str = ", ") -> str:
    """`items` joined, cut at `limit` with the number left out."""
    rest = f" and {len(items) - limit} more" if len(items) > limit else ""
    return f"{sep.join(items[:limit]) or 'none'}{rest}"


# ---- the images: their order and their sizes, as the raw's snippet has them ----

class Image(NamedTuple):
    """One z plane: a file by its nested path, and the height and width its header states."""
    path: Path
    h: int
    w: int

    @property
    def member(self) -> str:
        """The nested path without the url of the outermost zip, which is long and the same for every image."""
        return SEP.join((*self.path[0].split(SEP)[1:], *self.path[1:]))


def _jpeg_size(head: bytes, name: str) -> Size | None:
    """(height, width) from a JPEG's frame header (SOFn), walking the segments before it; None when `head`, the
    start of the file, ends before the header does. Nothing is decoded."""
    pos = 2
    while pos + 4 <= len(head):
        if head[pos] != 0xFF:
            raise ValueError(f"{name}: no JPEG marker at byte {pos} (found {head[pos:pos + 2]!r})")
        marker = head[pos + 1]
        if marker == 0xFF:              # a fill byte before a marker
            pos += 1
        elif marker in BARE:
            pos += 2
        elif marker in SOF:             # FF Cn, length (2), precision (1), height (2), width (2), components (1)
            if pos + 10 > len(head):
                return None
            bits, n = head[pos + 4], head[pos + 9]
            h, w = int.from_bytes(head[pos + 5:pos + 7], "big"), int.from_bytes(head[pos + 7:pos + 9], "big")
            if h == 0 or w == 0 or bits != 8 or n not in (1, 3):
                raise ValueError(f"{name}: a JPEG of {h}x{w} (height x width), {bits} bits and {n} components by "
                                 f"its frame header; {BY_PATH} reads 8 bit JPEGs of one or three components "
                                 "whose header gives their size, so this is no plane of its array")
            return h, w
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{name}: the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(head[pos + 2:pos + 4], "big")
    return None


def _bmp_size(head: bytes, name: str) -> Size:
    """(height, width) from a BMP's headers: uncompressed, 24 bits a pixel, as the raw's snippet reads it."""
    if len(head) < BMP_HEAD:
        raise ValueError(f"{name}: a BMP of {len(head)} bytes has no complete header")
    size = int.from_bytes(head[14:18], "little")
    width, height = (int.from_bytes(head[at:at + 4], "little", signed=True) for at in (18, 22))
    planes, bits = int.from_bytes(head[26:28], "little"), int.from_bytes(head[28:30], "little")
    compression = int.from_bytes(head[30:34], "little")
    if size < 40 or planes != 1 or bits != 24 or compression != 0 or width <= 0 or height == 0:
        raise ValueError(f"{name}: a BMP with a header of {size} bytes, {width}x{height} (width x height), {bits} "
                         f"bits a pixel, compression {compression}; {BY_NUMBER} reads an uncompressed BMP of 24 "
                         "bits a pixel, so this is no plane of its array")
    return abs(height), width       # a negative height says the rows are stored top first


def _sizes(z: _Zip, path: Path, names: list[str]) -> list[Image]:
    """Each of the members `names` of the zip at `path` with the (height, width) of its header: a JPEG's from the
    first HEAD bytes of its data (the whole member where the frame header lies later, behind an EXIF block or a
    colour profile), a BMP's from its first 54. In a zip read by range, members that lie close together are read
    in one piece: a request for a long run is cheaper than one per member."""
    infos = [z.members[n] for n in names]
    spans = {i.filename: z.span(i, HEAD) for i in infos}
    sizes: dict[str, Size] = {}
    order = sorted(infos, key=lambda i: i.header_offset)
    k = 0
    while k < len(order):
        start, end = spans[order[k].filename]
        j = k + 1
        while j < len(order) and order[j].header_offset - end < GAP and order[j].header_offset - start < RUN:
            end, j = max(end, spans[order[j].filename][1]), j + 1
        z.hold(start, end)
        try:
            for info in order[k:j]:
                name = f"{z.name}{SEP}{info.filename}"
                with z.zip.open(info) as member:    # zipfile reads the local header and inflates the member
                    head = member.read(HEAD)
                if head[:2] == BMP:
                    size: Size | None = _bmp_size(head, name)
                elif head[:2] == SOI:
                    size = _jpeg_size(head, name)
                    if size is None and info.file_size > HEAD:
                        size = _jpeg_size(z.zip.read(info), name)
                    if size is None:
                        raise ValueError(f"{name}: the JPEG ends after {info.file_size} bytes, before a frame "
                                         "header (SOF)")
                else:
                    raise ValueError(f"{name} is not a JPEG or a BMP: its first bytes are {head[:8]!r}; "
                                     "params.glob must match the images only, as the paired raw's glob does")
                sizes[info.filename] = size
        finally:
            z.drop()
        k = j
    return [Image((*path, n), *sizes[n]) for n in names]


def _by_number(images: list[Image]) -> list[Image] | str:
    """The images as bmp-png-tiff-zip-canvas-mixed-samples-i944 orders them without a `key`: by base name without
    its extension, digit runs comparing as numbers and before any other text. Two images of one such name are
    refused there, so there is no such order: the names are returned as text."""
    def number(image: Image) -> list[tuple[int, int | str]]:
        return [(0, int(t)) if t.isdigit() else (1, t) for t in re.split(r"(\d+)", _stem(image)) if t]

    first: dict[str, Image] = {}
    for image in images:
        if _stem(image) in first:
            return f"{first[_stem(image)].member} and {image.member} have one base name without extension"
        first[_stem(image)] = image
    return sorted(images, key=number)       # stable: names that compare equal (a1, a01) stay in path order


def _stem(image: Image) -> str:
    base = image.path[-1].rpartition("/")[2]
    return base.rpartition(".")[0] or base


def _spread(images: list[Image]) -> str:
    """What the images offer a canvas: the range of their sizes, and the smallest canvas that holds them all."""
    tall, wide = max(images, key=lambda i: i.h), max(images, key=lambda i: i.w)
    sizes = Counter((i.h, i.w) for i in images)
    common = ", ".join(f"{h}x{w} (x{n})" for (h, w), n in sizes.most_common(5))
    return (f"the {len(images)} images are {min(i.h for i in images)} to {tall.h} pixels high and "
            f"{min(i.w for i in images)} to {wide.w} wide (height x width; {len(sizes)} sizes, the most frequent "
            f"{common}); the tallest is {tall.member} ({tall.h}x{tall.w}), the widest {wide.member} "
            f"({wide.h}x{wide.w}). The smallest canvas that holds them all is canvas: [{tall.h}, {wide.w}]")


# ---- the table: its columns, the row of each image and the class of each row ----

class _Table:
    """A CSV table as text: the header's names, and each data row with the line it ends on."""

    def __init__(self, name: str, header: list[str], rows: list[list[str]], lines: list[int]) -> None:
        self.name, self.header, self.rows, self.lines = name, header, rows, lines


def _read_table(data: bytes, name: str) -> _Table:
    """A CSV (comma separated, UTF-8, a BOM accepted): a header line, then one row per image. Names and cells
    lose the blanks around them. Empty lines are passed over; a row with another number of fields than the header
    raises."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{name} is not UTF-8 text ({e}), so it is not a CSV table this snippet reads") from e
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
                raise ValueError(f"{name} line {reader.line_num}: {len(cells)} fields, but the header names "
                                 f"{len(header)} columns ({_more([repr(h) for h in header], OFFER_MAX)}); this "
                                 "snippet reads a comma separated table with a header line")
            else:
                rows.append(cells)
                lines.append(reader.line_num)
    except csv.Error as e:
        raise ValueError(f"{name} line {reader.line_num}: not CSV ({e})") from e
    if header is None or not rows:
        raise ValueError(f"{name} has no rows under a header line: not a table with one row per image")
    return _Table(name, header, rows, lines)


def _counts(values: list[str]) -> str:
    """The distinct values with the rows that have each, as an error names them."""
    counts = Counter(values)
    return _more([f"{v!r} (x{counts[v]})" for v in sorted(counts)], OFFER_MAX)


def _columns(table: _Table, rows: list[int] | None = None) -> str:
    """What the table offers: each column with its values and their rows when they are few, else examples. Over
    all its rows, or over `rows`, those of the images the glob matches."""
    chosen = table.rows if rows is None else [table.rows[r] for r in rows]
    out: list[str] = []
    for i, name in enumerate(table.header):
        values = [row[i] for row in chosen]
        distinct = len(set(values))
        if distinct <= SHOWN:
            out.append(f"{name!r} ({distinct} distinct: {_counts(values)})")
        else:
            examples = list(dict.fromkeys(values))[:3]
            out.append(f"{name!r} ({distinct} distinct, e.g. {', '.join(repr(v) for v in examples)})")
    over = (f"the table has {len(table.rows)} rows and" if rows is None else
            f"of the table's {len(table.rows)} rows, the {len(rows)} of the images params.glob matches hold")
    return (f"{over} the columns {_more(out, OFFER_MAX)} ('' is an empty cell). params.image_column is the one "
            "that holds each image's path or file name, params.class_column the one that holds its class")


def _column(table: _Table, name: object, param: str, what: str, rows: list[int] | None = None) -> int:
    """The index of the column `name`, which must be one of the header's, once."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"params.{param} is needed, the name of the column that holds {what} (got {name!r}); "
                         f"{_columns(table, rows)}")
    found = [i for i, h in enumerate(table.header) if h == name.strip()]
    if len(found) != 1:
        problem = "is not a column of" if not found else f"names {len(found)} columns of"
        raise KeyError(f"params.{param}: {name!r} {problem} {table.name}; {_columns(table, rows)}")
    return found[0]


def _pair(table: _Table, column: int, images: list[Image]) -> list[int]:
    """For each image, in plane order, the index of its row: the one whose cell in the image column is the end of
    the image's member name, from a folder boundary on (the whole name, `folder/file.jpg`, or `file.jpg`; a
    leading `./` or `/` and backslashes in the cell are read as a path). Refused: a cell that two rows have, an
    image without a row and an image that the cells of two rows fit."""
    name = table.header[column]
    row_of: dict[str, int] = {}
    again: dict[str, list[int]] = {}            # a cell that several rows have: the lines of all of them
    for k, row in enumerate(table.rows):
        cell = row[column].replace("\\", "/").removeprefix("./").lstrip("/")
        if cell in row_of:
            again.setdefault(cell, [table.lines[row_of[cell]]]).append(table.lines[k])
        row_of.setdefault(cell, k)
    if again:
        twice = [f"{cell!r} (x{len(at)}: lines {_more([str(n) for n in at], 3)})" for cell, at in again.items()]
        raise ValueError(f"column {name!r} of {table.name} holds {len(again)} values more than once: "
                         f"{_more(twice, EXAMPLES)}. An image has one row, so this is not the column of the "
                         f"images' names; {_columns(table)}")
    rows: list[int] = []
    no_row: list[str] = []
    for image in images:
        parts = image.path[-1].split("/")
        fit = [row_of[end] for end in ("/".join(parts[i:]) for i in range(len(parts))) if end in row_of]
        if len(fit) > 1:
            cells = [repr(table.rows[r][column]) + f" (line {table.lines[r]})" for r in fit]
            raise ValueError(f"{image.member} fits {len(fit)} rows of column {name!r}: {', '.join(cells)}; the "
                             "table does not say which is the image's")
        if fit:
            rows.append(fit[0])
        else:
            no_row.append(image.path[-1])
    if no_row:
        raise ValueError(f"{len(no_row)} of the {len(images)} images params.glob matches have no row in "
                         f"{table.name}: the members {_more([repr(n) for n in no_row], 5)}. A row is the image's "
                         f"when its cell in column {name!r} is the end of the image's member name from a folder "
                         f"boundary on, extension included; {_columns(table)}")
    return rows


def _names(given: object, empty: bool) -> list[str] | None:
    """A list of distinct values of the class column as text (whole numbers as their digits); None when `given`
    is no such list. `empty` allows '', the empty cell."""
    if not isinstance(given, (list, tuple)):
        return None
    if not all(isinstance(c, (str, int)) and not isinstance(c, bool) for c in given):
        return None
    names = [str(c).strip() for c in given]
    if len(set(names)) != len(names) or ("" in names and not empty):
        return None
    return names


def _class_ids(table: _Table, column: int, rows: list[int], classes: object, unlabelled: object) -> list[int]:
    """Each image's class id: the 1-based position in `classes` of the value its row has in the class column, and
    0 for a value named in `unlabelled`. Refused: lists that are no lists of distinct values, a value that both
    name, a value of an image that neither names, and a set of images none of which has a class."""
    name = table.header[column]
    values = [table.rows[r][column] for r in rows]
    holds = (f"on the {len(rows)} rows of the images params.glob matches, column {name!r} holds "
             f"{len(set(values))} distinct values, each with its rows: {_counts(values)} ('' is an empty cell)")
    named = _names(classes, False)
    if not named or len(named) > MAX_CLASSES:
        raise ValueError(f"params.classes is needed, the values of column {name!r} that are classes, in class id "
                         f"order (id = position, from 1; each once, none empty, at most {MAX_CLASSES}; got "
                         f"{classes!r}); {holds}. Name every one of these in classes, in the order the record "
                         "lists its classes, or in params.unlabelled where it states that nothing was recorded")
    without = _names([] if unlabelled is None else unlabelled, True)
    if without is None or set(without) & set(named):
        raise ValueError("params.unlabelled must be a list of the class column's values that state no class "
                         f"('' is the empty cell), each once and none of them in params.classes; got "
                         f"{unlabelled!r} beside classes {named}; {holds}")
    position = {c: k + 1 for k, c in enumerate(named)} | {u: 0 for u in without}
    counts = Counter(values)
    unnamed = [f"{v!r} (x{counts[v]}, first on line {table.lines[rows[values.index(v)]]})"
               for v in sorted(counts) if v not in position]
    if unnamed:
        raise ValueError(f"params.classes {named} and params.unlabelled {without} leave out {len(unnamed)} of the "
                         f"values of the class column: {_more(unnamed, OFFER_MAX)}; {holds}. A value that is a "
                         "class goes into params.classes. One that states that nothing was recorded (an empty "
                         "cell, '') goes into params.unlabelled: such an image has no class and its plane is 0 "
                         "throughout")
    ids = [position[v] for v in values]
    if not any(ids):
        raise ValueError(f"none of the {len(rows)} images has a class: every value is in params.unlabelled "
                         f"{without}; {holds}")
    return ids


# ---- the label ----

class _ClassCanvas:
    """zyx uint8, one plane per image: the class id of image k on the pixels image k occupies in the centre of
    its plane, 0 on the rest. Every size is known from open, so a read touches no file."""
    axes = "zyx"                # z is there for one image too
    dtype = np.dtype("uint8")
    access = "chunk"            # a read costs nothing but the box it fills
    voxel_size_nm = None        # a class table has none, and the raw's snippets state none

    def __init__(self, images: list[Image], ids: list[int], classes: list[str], canvas: Size) -> None:
        self._images, self._ids, self._canvas = images, np.array(ids, dtype=np.uint8), canvas
        self.shape = (len(images), *canvas)
        self.classes = classes                          # the class names in id order: id = position, from 1
        self.members = [i.member for i in images]       # the image of each plane, by its nested path

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise KeyError(f"the region names {sorted(set(region) - set(self.axes))}; the axes are {self.axes}")
        z, y, x = (region.get(axis, slice(None)) for axis in self.axes)
        if not isinstance(z, slice):
            return self._plane(range(len(self._images))[z], y, x)   # IndexError when out of range, like numpy
        planes = [self._plane(k, y, x) for k in range(len(self._images))[z]]
        if not planes:          # an empty z range, as numpy
            empty = np.logical_and.outer(np.zeros(self._canvas[0], bool)[y], np.zeros(self._canvas[1], bool)[x])
            return np.zeros((0, *empty.shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """The region (y, x) of plane k: image k's class id where the region meets the image, 0 elsewhere."""
        (H, W), image = self._canvas, self._images[k]
        rows, cols = np.zeros(H, bool), np.zeros(W, bool)
        rows[(H - image.h) // 2:(H - image.h) // 2 + image.h] = True    # where the raw's snippet puts the image
        cols[(W - image.w) // 2:(W - image.w) // 2 + image.w] = True
        inside = np.logical_and.outer(rows[y], cols[x])     # IndexError for a row or column that is not there
        return np.asarray(inside, dtype=self.dtype) * self._ids[k]


def _levels(value: object) -> list[str] | None:
    """A nested pattern as its levels; None when it is none."""
    return value.split(SEP) if isinstance(value, str) and all(value.split(SEP)) else None


def _table(zips: _Zips, url: str, pattern: object) -> _Table:
    """The table `pattern` names below the url's zip: one fnmatch pattern per zip level, matching one file."""
    levels = _levels(pattern)
    found: list[tuple[_Zip, Path, str]] = []
    if levels is not None:
        found = [(z, path, n) for z, path, names in zips.walk((url,), levels) for n in names][:LISTED]
    if len(found) != 1:
        files = zips.files(url)
        tables = [f"'{SEP.join(f)}'" for f in files if f[-1].lower().endswith(".csv")]
        offer = (f"its .csv files are {_more(tables, LISTED)}" if tables else
                 f"it holds no .csv file, but {_offers(files)}")
        matched = [repr(SEP.join((*path[1:], n))) for _, path, n in found]
        problem = ("is needed" if pattern is None else "is no pattern" if levels is None else
                   "matches no file" if not found else f"matches several files ({_more(matched, 3)})")
        raise ValueError(f"params.table {problem} (got {pattern!r}): the CSV table with one row per image, by its "
                         f"path below the zip the url names, one fnmatch pattern per zip level, the levels "
                         f"separated by '{SEP}', matching one file. {url}: {offer}")
    z, path, member = found[0]
    name = SEP.join((*path, member))
    if z.members[member].file_size > MAX_TABLE:
        raise ValueError(f"{name} is {z.members[member].file_size} bytes, more than the {MAX_TABLE} of a class "
                         "table this snippet reads whole")
    return _read_table(z.inflate(member).getvalue(), name)


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, canvas, order, count = p.get("glob"), p.get("canvas"), p.get("order"), p.get("count")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "without it the snippet measures the largest height and width itself")
    if order not in (None, "path", "number"):
        raise ValueError(f"params.order is 'path' (planes in order of the nested path, names compared as "
                         f"strings: {BY_PATH}) or 'number' (in order of the base name without its extension, "
                         f"digit runs comparing as numbers: {BY_NUMBER} without a key), got {order!r}")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    for url in src.urls:
        if _nested(url) > 1:
            raise ValueError(f"{url}: a url names a zip that io can address, a plain zip url or <outer zip url>"
                             f"{SEP}<inner zip member> (at most one '{SEP}'); the zip levels below it go in "
                             "params.glob and params.table")
    urls = [u for url in src.urls for u in io.expand(url)]
    if len(urls) != 1:
        raise ValueError(f"{NAME} takes one url, the zip that holds the images and the table (a plain zip url, or "
                         f"<outer zip url>{SEP}<inner zip member>), as the paired raw is bound with; got "
                         f"{len(urls)}: {_more(list(urls), 5)}")
    url, zips = urls[0], _Zips(io)

    # the images, as the raw's snippet chooses them
    levels = _levels(glob)
    images: list[Image] = []
    if levels is not None:
        images = [image for z, path, names in zips.walk((url,), levels) for image in _sizes(z, path, names)]
    if not images:
        problem = "is needed" if glob is None else "matches no file" if levels is not None else "is no pattern"
        raise ValueError(f"params.glob {problem} (got {glob!r}): the glob the paired raw is bound with, the images "
                         f"below the zip the url names as one fnmatch pattern per zip level, the levels separated "
                         f"by '{SEP}', such as '*.zip{SEP}set/*.jpg', or 'set/*.jpg' for images in the url's zip "
                         f"itself. {url} has {_offers(zips.files(url))}")
    if count is not None and count != len(images):
        raise ValueError(f"params.count is {count}, but params.glob {glob!r} matches {len(images)} images")
    numbered = _by_number(images)
    if order == "number" or (order is None and not isinstance(numbered, str)):
        if isinstance(numbered, str):
            raise ValueError(f"params.order 'number' is the order of {BY_NUMBER}, by base name without extension, "
                             f"which refuses two files of one such name: {numbered}")
        if order is None and numbered != images:
            k = next(k for k, (a, b) in enumerate(zip(images, numbered)) if a != b)
            raise ValueError(f"params.order is needed: the two snippets that read these images order them "
                             f"differently, first at plane {k}, which is {images[k].member} by nested path with "
                             f"names compared as strings (order: path, {BY_PATH}) and {numbered[k].member} by "
                             f"base name with digit runs compared as numbers (order: number, {BY_NUMBER}). Give "
                             "the order of the snippet the paired raw is bound with")
        images = numbered

    # the canvas, as the raw's snippet has it
    H, W = canvas or (max(i.h for i in images), max(i.w for i in images))
    larger = [i for i in images if i.h > H or i.w > W]
    if larger:
        raise ValueError(f"{len(larger)} of the images are larger than params.canvas {H}x{W}, e.g. "
                         f"{larger[0].member} ({larger[0].h}x{larger[0].w}); {_spread(images)}. Nothing is "
                         "cropped: give the canvas the paired raw is bound with, or none where it has none")

    # the table: the row of each image, then its class
    table = _table(zips, url, p.get("table"))
    image_column = _column(table, p.get("image_column"), "image_column", "each image's path or file name")
    rows = _pair(table, image_column, images)
    class_column = _column(table, p.get("class_column"), "class_column", "each image's class", rows)
    ids = _class_ids(table, class_column, rows, p.get("classes"), p.get("unlabelled"))
    return _ClassCanvas(images, ids, _names(p["classes"], False) or [], (H, W))
