"""The class of each picture of a zip whose pictures each lie in a folder beside a small CSV that names the
picture's class, as a label: one z plane per picture file (JPEG or PNG), filled with the id that the binding
gives the class name in the CSV of the picture's folder (`zyx`, uint8).

It is the label of a raw that `jpeg-png-zip-rgb-glob` reads from the same zip with the same glob: the planes are
chosen and ordered exactly as that snippet does it (the members `params.glob` matches, folder entries left out,
sorted by name as strings within a zip, the zips in binding order), so plane k of the label is the class of
picture k of the raw. The class of a picture is in the table named `params.sidecar` that lies in the picture's
own folder (`.../GMAS_LOTE/1/0/center_component.csv` for `.../GMAS_LOTE/1/0/ppl-0.png`): a header line and one
row, of which the column `params.class_column` holds the class name, which `params.classes` maps to an id from 1
to 255. A plane holds that id at every pixel: the class is of the whole picture.

Each url names one zip (`<zip url>`, or `<outer zip url>::<inner zip member>` for a zip nested in another). An
array has one shape, so every picture must have the first one's height and width. `open_array` reads each zip's
directory, checks that every picture has its table, and reads the header of the first picture and the first
picture's table. `read` reads, for each plane it is asked for, the header of its picture (a PNG's IHDR, a JPEG's
frame header: its first bytes, nothing is decoded) and its table, once.
"""
import csv
from collections import Counter
from fnmatch import fnmatchcase
from io import StringIO
from typing import BinaryIO, NamedTuple
from zipfile import ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
# the frame headers SOF0 to SOF15, which hold a JPEG's height and width; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC)
# are other segments in the same range
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})        # markers with no length field: TEM, RSTn, SOI
HEAD = 24           # a PNG's signature (8), the IHDR chunk's length and type (8), its width and height (8)
CHUNK = 4096        # what a JPEG is read in while its frame header is looked for
NAMED = 6           # names an error gives
LISTED = 40         # folders, columns or class names an error lists
SHOWN = 40          # characters of a table's value an error shows
SAMPLED = 16        # tables read to say which class names there are, when params.classes is not given
TABLE_MAX = 1 << 20     # a table longer than this (inflated) is no one-row table of a picture and is not read


class _File(NamedTuple):
    zip: ZipFile    # the open zip that holds it
    url: str        # that zip's url
    name: str       # the picture's member name
    table: str      # the member name of the table in the picture's folder


def _some(names: list[str]) -> str:
    return ", ".join(repr(n) for n in names[:NAMED]) + (", ..." if len(names) > NAMED else "")


def _counted(counts: Counter, unit: str = "file") -> str:
    """Names with the number of each, sorted by name, at most LISTED of them."""
    items = sorted(counts.items())
    return (", ".join(f"{name!r} ({n} {unit}{'s' if n != 1 else ''})" for name, n in items[:LISTED])
            + (f", ... ({len(items)} in all)" if len(items) > LISTED else ""))


def _cut(value: str) -> str:
    return repr(value if len(value) <= SHOWN else value[:SHOWN] + "...")


def _apple(name: str) -> bool:
    """A file that macOS adds to a zip beside the real ones: the `__MACOSX/` copies and `._name` files that hold
    Finder attributes, and `.DS_Store`. None is a picture or a table, whatever its name ends in."""
    base = name.rpartition("/")[2]
    return name.startswith("__MACOSX/") or "/__MACOSX/" in name or base.startswith("._") or base == ".DS_Store"


def _offer(url: str, members: list[str]) -> str:
    """What a zip offers a glob: its files by folder path and by name ending, the macOS files counted apart."""
    real = [n for n in members if not _apple(n)]
    folders = Counter(n.rpartition("/")[0] + "/" if "/" in n else "(the zip's root)" for n in real)
    endings = Counter(n.rpartition(".")[2].lower() if "." in n.rpartition("/")[2] else "(none)" for n in real)
    side = len(members) - len(real)
    return (f"{url} holds {len(real)} files"
            + (f" (and {side} macOS files, __MACOSX/... , ._* and .DS_Store, which are no pictures)" if side else "")
            + f", in the folders {_counted(folders)}; name endings: "
            + ", ".join(f"{e} x{n}" for e, n in sorted(endings.items()))
            + f"; e.g. {_some(sorted(real))}. Write params.glob as an fnmatch pattern over these member names, "
              "anchored at the pictures' top folder ('*' also crosses '/'), the same as the paired raw's")


def _jpeg_size(f: BinaryIO, start: bytes, name: str) -> tuple[int, int]:
    """(height, width) from a JPEG's frame header (SOFn), found by walking the segments before it; the file is
    read up to that header and nothing is decoded."""
    data = bytearray(start)

    def have(n: int) -> bool:
        while len(data) < n:
            more = f.read(max(n - len(data), CHUNK))
            if not more:
                return False
            data.extend(more)
        return True

    pos = 2
    while True:
        if not have(pos + 4):
            raise ValueError(f"{name}: the JPEG ends after {len(data)} bytes, before a frame header")
        if data[pos] != 0xFF:
            raise ValueError(f"{name}: no JPEG marker at byte {pos} (found {bytes(data[pos:pos + 2])!r})")
        marker = data[pos + 1]
        if marker == 0xFF:              # a fill byte before a marker
            pos += 1
        elif marker in BARE:
            pos += 2
        elif marker in SOF:             # FF Cn, length (2), precision (1), height (2), width (2)
            if not have(pos + 9):
                raise ValueError(f"{name}: the JPEG ends after {len(data)} bytes, inside its frame header")
            h, w = int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big")
            if h == 0 or w == 0:        # height 0 means a DNL segment after the first scan gives it
                raise ValueError(f"{name}: the JPEG's frame header gives {h}x{w} (height x width); a height that "
                                 "is defined after the scan (DNL) is not read")
            return h, w
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{name}: the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")


def _size(f: BinaryIO, name: str) -> tuple[int, int]:
    """(height, width) of the picture `f` starts, told to be a PNG or a JPEG by its first bytes, not its name."""
    start = f.read(HEAD)
    if start[:8] == PNG:
        if len(start) < HEAD or start[12:16] != b"IHDR":
            raise ValueError(f"{name}: a PNG signature and no IHDR chunk after it (starts {start!r})")
        w, h = int.from_bytes(start[16:20], "big"), int.from_bytes(start[20:24], "big")
        if h == 0 or w == 0:
            raise ValueError(f"{name}: a PNG whose header states {h}x{w} (height x width), no image")
        return h, w
    if start[:3] == JPEG:
        return _jpeg_size(f, start, name)
    raise ValueError(f"{name} is neither a JPEG nor a PNG: "
                     + (f"it starts {start[:8]!r}" if start else "it is empty (0 bytes)")
                     + "; it is no picture, so leave it out with a narrower params.glob (on the paired raw too)")


def _table(z: ZipFile, url: str, member: str) -> tuple[list[str], list[list[str]]]:
    """The header and the rows of the comma-separated table `member` of the zip at `url`: cells as text without
    the spaces around them, lines without any text left out."""
    name = f"{url}::{member}"
    if (length := z.getinfo(member).file_size) > TABLE_MAX:
        raise ValueError(f"{name} is {length} bytes long: no table of one picture (this snippet reads tables of up "
                         f"to {TABLE_MAX} bytes, a header line and one row). A table of many pictures needs "
                         "another snippet")
    data = z.read(member)       # zipfile inflates the member and checks its CRC
    try:
        rows = [[cell.strip() for cell in row] for row in csv.reader(StringIO(data.decode("utf-8-sig"), newline=""))]
    except (UnicodeDecodeError, csv.Error) as e:
        raise ValueError(f"{name} is not read as a comma-separated UTF-8 table ({e}); it starts {data[:80]!r}") from e
    rows = [row for row in rows if any(row)]
    if not rows:
        raise ValueError(f"{name} holds no line of text ({len(data)} bytes), so no header and no class")
    return rows[0], rows[1:]


def _shown(header: list[str], row: list[str]) -> str:
    """A row as `column='value'` pairs, long values cut."""
    cells = [f"{c}={_cut(row[i]) if i < len(row) else '(no cell)'}" for i, c in enumerate(header[:LISTED])]
    return ", ".join(cells) + (", ..." if len(header) > LISTED else "")


def _class(z: ZipFile, url: str, member: str, column: str | None) -> tuple[str, str]:
    """The class name the table `member` of the zip at `url` gives its picture, the value of `column` in its row,
    and that row as text for an error. A table with several rows gives a class only where they agree on it."""
    name = f"{url}::{member}"
    header, rows = _table(z, url, member)
    columns = f"the columns of {name} are " + (
        ", ".join(f"{c!r} ({_cut(rows[0][i]) if rows and i < len(rows[0]) else 'no value'})"
                  for i, c in enumerate(header[:LISTED])) + (", ..." if len(header) > LISTED else "")
    ) + (f", with their value in its {'first of ' + str(len(rows)) + ' rows' if len(rows) != 1 else 'one row'}"
         if rows else "; it has no row under them")
    if column is None:
        raise ValueError("params.class_column is needed: the name of the column of the tables that holds the class "
                         f"name of a table's picture; {columns}")
    if header.count(column) != 1:
        raise ValueError(f"params.class_column {column!r} is "
                         + ("the name of several columns" if column in header else "no column")
                         + f" of {name}; {columns}. Column names are taken as written, upper and lower case told "
                           "apart")
    if not rows:
        raise ValueError(f"{name} has a header line and no row under it, so it names no class for its picture; "
                         f"{columns}. Narrow params.glob (on the paired raw too) to the pictures that have a class")
    at = header.index(column)
    values = sorted({row[at] if at < len(row) else "" for row in rows})
    if len(values) > 1:
        raise ValueError(f"{name} has {len(rows)} rows whose {column!r} differ ({_some(values)}): this snippet "
                         "reads one class per picture, a table whose rows all name the same class. Rows that are "
                         "objects of several classes in one picture need another snippet")
    if not values[0]:
        raise ValueError(f"{name}: the column {column!r} is empty in its row ({_shown(header, rows[0])}), so the "
                         "table names no class for its picture")
    return values[0], _shown(header, rows[0])


class _ClassPlanes:
    """One picture file per z plane, each plane filled with the id of the class that the table in the picture's
    folder names. A plane is returned once its picture's header was read and states the first picture's height
    and width, and once its table was read and names a class that has an id."""
    access = "plane"            # one file per z plane; any region of a plane costs its picture's header and its table
    voxel_size_nm = None        # a JPEG's JFIF density and a PNG's pHYs are print sizes, not pixel sizes
    axes = "zyx"
    dtype = np.dtype(np.uint8)

    def __init__(self, files: list[_File], column: str, classes: dict[str, int]):
        self._files, self._column, self._classes = files, column, classes
        self._ids: dict[int, int] = {}                  # plane -> class id, for the planes that were read
        self._plane_shape = self._header(0)             # (Y, X); every picture must match it
        self.shape = (len(files), *self._plane_shape)
        self._id(0)                                     # the first table: the column is one, the class has an id

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "yx")       # within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z], idx)     # IndexError when out of range, like numpy
        planes = [self._plane(k, idx) for k in range(len(self._files))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(self.dtype.type(0), self._plane_shape)[idx].shape), self.dtype)
        return np.stack(planes)

    def _name(self, k: int) -> str:
        return f"{self._files[k].url}::{self._files[k].name}"

    def _header(self, k: int) -> tuple[int, int]:
        """(height, width) of picture k, from its first bytes: a deflated member is inflated that far only."""
        with self._files[k].zip.open(self._files[k].name) as f:
            return _size(f, self._name(k))

    def _id(self, k: int) -> int:
        """The id of plane k: what params.classes gives the class name in the table of picture k's folder. The
        table is read once."""
        if k not in self._ids:
            f = self._files[k]
            name = f"{f.url}::{f.table}"
            value, row = _class(f.zip, f.url, f.table, self._column)
            if value not in self._classes:
                raise ValueError(f"{name}: its {self._column!r} is {value!r}, to which params.classes gives no id "
                                 f"(it names {sorted(self._classes)}); the row is {row}. This is the class of "
                                 f"{self._name(k)}, plane {k}. Give the name an id from 1 to 255 in params.classes "
                                 "(a table is read when its plane is, so a name that is missing shows here and "
                                 "not at open)")
            self._ids[k] = self._classes[value]
        return self._ids[k]

    def _plane(self, k: int, idx: tuple[int | slice, ...]) -> np.ndarray:
        """The region `idx` of plane k: the class id of picture k, wherever picture k is a picture of the array's
        height and width."""
        if k not in self._ids:
            size = self._header(k)
            if size != self._plane_shape:
                raise ValueError(f"{self._name(k)}: a picture of {size[0]}x{size[1]} (height x width), but the "
                                 f"first file {self._name(0)} is {self._plane_shape[0]}x{self._plane_shape[1]}; "
                                 "all files of one array must agree, as they must for the paired raw "
                                 "(jpeg-png-zip-rgb-glob), so bind each size as its own array with a glob that "
                                 "matches its files only")
        # only the region asked for is made, not the plane
        return np.array(np.broadcast_to(self.dtype.type(self._id(k)), self._plane_shape)[idx])


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip, a server without Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _beside(chosen: list[tuple[ZipFile, str, str]], members: dict[str, list[str]]) -> str:
    """What lies in the folders of the chosen pictures beside them: each file name with the number of pictures
    that have a file of that name in their folder."""
    pictures = {(url, name) for _, url, name in chosen}
    folders: dict[tuple[str, str], list[str]] = {}      # (zip url, folder) -> the names of the files it holds
    for url, names in members.items():
        for name in names:
            folders.setdefault((url, name.rpartition("/")[0]), []).append(name)
    beside: Counter = Counter()
    for _, url, name in chosen:
        beside.update(n.rpartition("/")[2] for n in folders[url, name.rpartition("/")[0]]
                      if (url, n) not in pictures and not _apple(n))
    if not beside:
        return (f"no other file lies in the folders of the {len(chosen)} pictures the glob matches (e.g. "
                f"{chosen[0][2]!r}), so no table there names their class; a table kept elsewhere in the zip needs "
                "another snippet")
    return (f"beside the {len(chosen)} pictures the glob matches (e.g. {chosen[0][2]!r}), their folders hold files "
            f"named {_counted(beside, 'picture')}: the number is of pictures with such a file in their folder")


def open_array(src: Source, io: IO) -> Array:
    glob, sidecar, column = src.params.get("glob"), src.params.get("sidecar"), src.params.get("class_column")
    classes, count = src.params.get("classes"), src.params.get("count")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError("params.glob must be a member name pattern such as 'patches/*/*/image.png', the paired "
                         f"raw's, got {glob!r}")
    if sidecar is not None and (not isinstance(sidecar, str) or not sidecar or "/" in sidecar):
        raise ValueError("params.sidecar must be the file name of the table that lies in each picture's folder, "
                         f"without a folder, such as 'center_component.csv', got {sidecar!r}")
    if column is not None and (not isinstance(column, str) or not column.strip()):
        raise ValueError(f"params.class_column must be the name of a column of the tables, got {column!r}")
    if classes is not None and not (isinstance(classes, dict) and classes and all(
            isinstance(k, str) and k.strip() and _whole(v) and v <= 255 for k, v in classes.items())):
        raise ValueError("params.classes must map class names as the tables write them (as text: a class written "
                         "0 is '0', in quotes) to class ids from 1 to 255 (0 is 'no class'), such as {Quartz: 1, "
                         f"Olivine: 25}}, got {classes!r}")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if not src.urls:
        raise ValueError("no url: this snippet takes the url of each zip that holds the pictures and their "
                         "tables, the paired raw's urls")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the pictures (at most one '::'); the pattern "
                             "for the pictures inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")

    chosen: list[tuple[ZipFile, str, str]] = []                 # (open zip, its url, member name) per z plane
    members: dict[str, list[str]] = {}                          # zip url -> its files
    for url in urls:
        z = _open_zip(url, io)
        members[url] = [n for n in z.namelist() if not n.endswith("/")]     # folder entries are never planes
        if glob is None:
            raise ValueError("params.glob is needed: the pattern that chooses the picture files among the zip's "
                             f"members, each one z plane; {_offer(url, members[url])}")
        # the planes of jpeg-png-zip-rgb-glob, in its order: the matches sorted by name as strings, zip by zip
        names = sorted(n for n in members[url] if fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; {_offer(url, members[url])}")
        if side := [n for n in names if _apple(n)]:
            raise ValueError(f"params.glob {glob!r} matches {len(side)} macOS files of {url} (e.g. {_some(side)}): "
                             "__MACOSX/ copies, ._* files and .DS_Store hold Finder attributes and are no "
                             "pictures, though such a file is named as its picture is. They must not become "
                             "planes, here or in the paired raw: anchor the glob at the pictures' top folder; "
                             f"{_offer(url, members[url])}")
        chosen += [(z, url, n) for n in names]
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but the urls and params.glob {glob!r} choose {len(chosen)} "
                         f"files (e.g. {_some([n for _, _, n in chosen])})")

    if sidecar is None:
        raise ValueError("params.sidecar is needed: the file name of the table that lies in each picture's folder "
                         f"and names the picture's class; {_beside(chosen, members)}")
    held = {url: set(names) for url, names in members.items()}
    files = [_File(z, url, n, n[:len(n) - len(n.rpartition("/")[2])] + sidecar) for z, url, n in chosen]
    if own := [f.name for f in files if f.name == f.table]:
        raise ValueError(f"params.sidecar {sidecar!r} is the name of {len(own)} of the pictures params.glob "
                         f"{glob!r} matches (e.g. {_some(own)}): a picture is not its own table; "
                         f"{_beside(chosen, members)}")
    if bare := [f.name for f in files if f.table not in held[f.url]]:
        raise ValueError(f"{len(bare)} of the {len(files)} pictures that params.glob {glob!r} matches have no file "
                         f"named {sidecar!r} (params.sidecar) in their folder, e.g. {_some(bare)}; "
                         f"{_beside(chosen, members)}. Every picture needs its table: name the table that all of "
                         "them have, or narrow params.glob (on the paired raw too) to the pictures that have one")

    if column is None or classes is None:
        # the choices: the first table's columns, then the class names a few tables spread through the planes hold
        _class(files[0].zip, files[0].url, files[0].table, column)  # raises with the columns where it is none
        picks = sorted({round(i * (len(files) - 1) / max(SAMPLED - 1, 1)) for i in range(SAMPLED)})
        seen: dict[str, tuple[int, str]] = {}           # class name -> (tables of the sample with it, one's row)
        for k in picks:
            value, row = _class(files[k].zip, files[k].url, files[k].table, column)
            seen[value] = (seen.get(value, (0, row))[0] + 1, seen.get(value, (0, row))[1])
        raise ValueError("params.classes is needed: a mapping of class name -> class id from 1 to 255 (0 is 'no "
                         f"class'), e.g. {{{', '.join(f'{v!r}: {i}' for i, v in enumerate(sorted(seen)[:3], 1))}}}. "
                         f"A picture's class name is the {column!r} of the table in its folder, read when its "
                         f"plane is, so open cannot list the names of all {len(files)} tables. {len(picks)} of "
                         "them, spread evenly through the planes, hold: "
                         + "; ".join(f"{v!r} in {n} (e.g. the row {row})" for v, (n, row) in sorted(seen.items()))
                         + ". These are the names of a sample: take every name from the deposit's own list of "
                           "classes. Where a column of the row holds the deposit's number of the class, as "
                           "shown, that number can be the name's id if every one is 1 to 255; a deposit that "
                           "numbers a class 0 needs other ids, e.g. each number plus 1. A name that "
                           "params.classes lacks raises when its plane is read, with the file and its row")
    return _ClassPlanes(files, column, classes)
