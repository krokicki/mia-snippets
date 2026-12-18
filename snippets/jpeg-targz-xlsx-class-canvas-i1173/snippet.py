"""Colour 8 bit JPEG images of differing height and width, members of a gzip-compressed tar archive chosen by a
glob over their names, one image per z plane with red, green and blue as the c axis (`zcyx`, uint8); and the class
that a table gives each image, an .xlsx member of a second tar.gz, as a label on the same planes (`zyx`, uint8).

An array has one shape, so every plane is `params.canvas` (height, width): an image's pixels sit unchanged at the
top left of its plane, rows 0 to h-1 and columns 0 to w-1, and the rest of the plane is 0. Nothing is resampled.
`caption_rows` leaves the last rows of every image out (a caption block printed under each picture); an image of
exactly that many rows, a caption with no picture, is no plane.

A tar.gz has no index and cannot be read by range, so the image archive is inflated from its first byte once, at
open: the compressed bytes come through `io.open` (range requests, cached in blocks, counted against the job's
cap) up to the last member wanted (`count`) or the archive's end. That pass reads the JPEG frame header (SOF) of
every member the glob matches, so the heights and widths are known before any pixel is decoded. The pass keeps no
pixels. It keeps, for each image, a copy of the inflater's state at the 1 MiB step of the archive the member starts
in; `read` re-enters the stream there, so a plane costs its own member and at most 1 MiB of compressed bytes before
it, from the block cache, not the archive again.

The table is one sheet of an Excel workbook (.xlsx: a zip of XML parts, read with the standard library). The row
that holds the two column names `id_column` and `class_column` is its header, wherever it lies; every row below
it gives one image's id and class name. `image_name` says how a member's base name is made of the id
('{id}_edf.jpg'). With `classes` (class name -> id) the array is the label: plane k holds the id of image k's class
over the image's own height x width and 0 beyond. `leave_out` names classes whose images are no planes at all, in
the image array and in the label alike (a class that stands for 'no class given')."""
import tarfile
import weakref
import zipfile
import zlib
from collections import Counter
from fnmatch import fnmatchcase
from io import BytesIO
from typing import Any, BinaryIO, Callable, Iterator, NamedTuple, TypeVar
from xml.etree import ElementTree

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "jpeg-targz-xlsx-class-canvas-i1173"
STEP = 1 << 20          # compressed bytes inflated at a time; the stream can be re-entered at each: io's cache block
SCAN_READ = 32 << 20    # the most compressed bytes asked of io at a time during the scan: four 8 MiB range requests
                        # side by side. The scan asks for 1 MiB first and doubles, so an early member stays cheap
TAR_READ = 16 << 10     # tarfile's stream buffer: it copies what is left of it at every read, and an archive of
                        # small members is read some five times a member, so a large one costs the scan its time
GLOB_CHARS = "*?["
GZIP = b"\x1f\x8b"
SOI = b"\xff\xd8"
APPLEDOUBLE = b"\x00\x05\x16\x07"       # the magic number of an AppleDouble file (a macOS ._* sidecar)
# the frame headers SOF0 to SOF15, which hold the size; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC) are other segments
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})    # markers with no length field: TEM, RSTn, SOI
HEAD = 8192             # bytes of a member read for its frame header (these files carry a 3 KB colour profile before
                        # it); one that has it later is read whole
LADDER = (64, 128, 256, 512, 768, 1024, 1536, 2048, 4096, 8192, 16384, 32768, 65536)    # a JPEG is at most 65535 a side
FOLDERS_SHOWN = 100
LISTED = 1000           # files a pass without params.members lists before it stops
NAMES_SHOWN = 100
PART_MAX = 1 << 30      # the largest XML part of a workbook that is inflated
MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
T = TypeVar("T")

Size = tuple[int, int]  # (height, width)


class _Point(NamedTuple):
    """Where the gzip stream can be re-entered: `state` is the inflater before compressed byte `at`, with `out`
    bytes of the tar produced so far."""
    at: int
    out: int
    state: Any          # a zlib decompressobj; never fed, only copied


class _Member(NamedTuple):
    name: str
    offset: int         # of the member's data in the tar (the inflated stream)
    size: int
    point: _Point       # the last re-entry point at or before `offset`
    h: int              # of the JPEG, from its frame header
    w: int
    components: int     # 3 (colour) or 1 (grey), from the frame header


class _Scan(NamedTuple):
    """What one pass over the image archive found."""
    members: list[_Member]              # the images whose names match the glob, in archive order
    folders: dict[str, Counter]         # every folder the pass saw, in archive order: its files by extension
    hidden: int                         # regular files whose names start with '.', which `folders` does not count
    sidecars: int                       # of those, the AppleDouble ._* members that the glob matched
    whole: bool                         # the pass reached the archive's end


class _Image(NamedTuple):
    """One z plane."""
    member: _Member
    h: int              # the rows given: the JPEG's height less params.caption_rows
    w: int
    kind: str | None    # the class name the table gives the image; None for an array bound without a table


class _Gunzip:
    """The inflated stream of a gzip file, read forward from its start or from a re-entry point. It inflates one
    STEP only when everything inflated so far has been handed out, so `point`, the state before the last step,
    never lies behind a byte the reader has not been given yet."""

    def __init__(self, raw: BinaryIO, url: str, point: _Point | None = None, most: int = STEP):
        self._raw, self._url, self._ask, self._most = raw, url, STEP, most  # compressed bytes asked of io next, at most
        self._d = point.state.copy() if point else zlib.decompressobj(31)
        self._at = point.at if point else 0             # compressed bytes inflated
        self._out = point.out if point else 0           # tar bytes produced
        self._block, self._used = b"", 0                # compressed bytes read from io, and how many are inflated
        self._buf = bytearray()                         # produced, not handed out yet
        self.point = point or _Point(0, 0, self._d.copy())
        raw.seek(self._at)

    def _step(self) -> bool:
        """Inflate the next STEP of compressed bytes into the buffer; False at the end of the file."""
        if self._used >= len(self._block):
            self._block, self._used = self._raw.read(self._ask), 0
            self._ask = min(2 * self._ask, self._most)
            if not self._block:
                return False
            if self._at == 0 and self._block[:2] != GZIP:
                raise ValueError(f"{self._url} is not a gzip stream (it starts {self._block[:8]!r}); {NAME} reads "
                                 "gzip-compressed tars (.tar.gz, .tgz, or a .tar name on a gzip stream), not a "
                                 "plain tar, a zip or another compression")
        self.point = _Point(self._at, self._out, self._d.copy())
        data = memoryview(self._block)[self._used:self._used + STEP]
        self._used, self._at = self._used + len(data), self._at + len(data)
        got = self._d.decompress(data)
        while self._d.eof and self._d.unused_data.strip(b"\0"):     # a gzip file may be several streams, one after
            rest = self._d.unused_data                              # another; zero bytes behind the last are padding
            self._d = zlib.decompressobj(31)
            got += self._d.decompress(rest)
        self._out += len(got)
        self._buf += got
        return True

    def read(self, n: int) -> bytes:
        """Up to n bytes; fewer when the buffer holds fewer (the caller asks again), b"" at the end."""
        while not self._buf:
            if not self._step():
                return b""
        data = bytes(self._buf[:n])
        del self._buf[:n]
        return data

    def take(self, skip: int, n: int) -> bytes:
        """The n bytes that follow the next `skip` bytes."""
        out = bytearray()
        while len(out) < n:
            data = self.read(min(skip, STEP) if skip else n - len(out))
            if not data:
                raise ValueError(f"{self._url}: the archive ends {skip + n - len(out)} bytes before the member does")
            if skip:
                skip -= len(data)
            else:
                out += data
        return bytes(out)


def _archive(io: IO, url: str, work: Callable[[BinaryIO], T]) -> T:
    """`work` on the archive opened by range; on the whole file, staged once, when the server has no Range or
    Content-Length (NeedsFetch, which a server that ignores Range raises at the first read)."""
    try:
        with io.open(url) as raw:
            return work(raw)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as raw:
            return work(raw)


def _frame(head: bytes, name: str) -> tuple[int, int, int] | None:
    """(height, width, components) from a JPEG's frame header (SOFn), walking the segments before it; None when
    `head`, the start of the file, ends before the header does. Nothing is decoded."""
    if head[:2] != SOI:
        raise ValueError(f"{name} is not a JPEG (it starts {head[:8]!r}); params.members must match JPEG images only")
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
            if h == 0 or w == 0:        # height 0 means a DNL segment after the first scan gives it
                raise ValueError(f"{name}: the JPEG's frame header gives {h}x{w} (height x width); a height that "
                                 "is defined after the scan (DNL) is not read")
            if bits != 8 or n not in (1, 3):
                raise ValueError(f"{name}: a {bits} bit JPEG with {n} components; {NAME} reads 8 bit JPEGs with "
                                 "three components (colour) or one (grey, given as R = G = B)")
            return h, w, n
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{name}: the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(head[pos + 2:pos + 4], "big")
    return None


def _scan_archive(io: IO, url: str, pattern: str | None, count: int | None) -> _Scan:
    """One pass over the image archive: the regular members whose names match `pattern`, AppleDouble sidecars left
    out, with the size their JPEG frame header states; the first `count` of them or, when it is None, all (which
    reads the archive to its end). Without a pattern nothing matches, and the pass ends after `count` files, LISTED
    when it is None: it is made for the error that lists the archive's folders."""
    def scan(raw: BinaryIO) -> _Scan:
        members: list[_Member] = []
        folders: dict[str, Counter] = {}
        hidden = sidecars = listed = 0
        whole = True
        gz = _Gunzip(raw, url, most=SCAN_READ)
        with tarfile.open(fileobj=gz, mode="r|", bufsize=TAR_READ) as tar:
            for info in tar:
                if not info.isreg():
                    continue
                folder, _, base = info.name.rpartition("/")
                if base.startswith("."):
                    hidden += 1
                else:
                    ext = "." + base.rpartition(".")[2].lower() if "." in base else "(no extension)"
                    folders.setdefault(folder + "/" if folder else "(top level)", Counter())[ext] += 1
                if pattern is None:     # no glob to match: the pass lists what the archive's start holds
                    listed += 1
                    if listed == (count or LISTED):
                        whole = False
                        break
                    continue
                if not fnmatchcase(info.name, pattern):
                    continue
                point = gz.point        # before the member's first bytes are read, which may inflate a step more
                if point.out > info.offset_data:
                    raise RuntimeError(f"{info.name}: the stream was inflated past the member's start")
                data = tar.extractfile(info)
                head = data.read(HEAD) if info.size else b""
                if base.startswith("._") and head[:4] == APPLEDOUBLE:
                    sidecars += 1       # macOS metadata under the image's name, not an image
                    continue
                name = f"{url}: {info.name}"
                frame = _frame(head, name)
                if frame is None and info.size > HEAD:      # behind a long EXIF block or colour profile
                    frame = _frame(head + data.read(), name)
                if frame is None:
                    raise ValueError(f"{name}: the JPEG ends after {info.size} bytes, before a frame header (SOF)")
                members.append(_Member(info.name, info.offset_data, info.size, point, *frame))
                if len(members) == count:
                    whole = False       # what lies behind the count-th match was not read
                    break
        return _Scan(members, folders, hidden, sidecars, whole)

    return _archive(io, url, scan)


_SCANS: "weakref.WeakKeyDictionary[Any, dict[tuple, _Scan]]" = weakref.WeakKeyDictionary()
_TABLES: "weakref.WeakKeyDictionary[Any, dict[tuple, dict[str, str]]]" = weakref.WeakKeyDictionary()


def _once(store: "weakref.WeakKeyDictionary[Any, dict[tuple, T]]", io: IO, key: tuple, make: Callable[[], T]) -> T:
    """`make()`, made once for the arrays of one job (one `io`) that share `key`: an image array and its label name
    the same archive, members, count and table. An `io` that cannot be a weak key gets it made for each array."""
    try:
        known = store.setdefault(io, {})
    except TypeError:
        return make()
    if key not in known:
        known[key] = make()
    return known[key]


def _folders(scan: _Scan) -> str:
    """What the archive offers a glob and a count: its folders, in archive order, with the files directly in each
    by extension and, behind `/`, how many files of that extension the archive holds up to the folder's end."""
    so_far: Counter = Counter()
    shown = []
    for folder, exts in scan.folders.items():
        so_far.update(exts)
        shown.append(f"{folder} ({', '.join(f'{n}/{so_far[ext]} {ext}' for ext, n in exts.most_common(4))})")
    return ("the archive's folders, in archive order, each with its files by extension as "
            "'<files in the folder>/<files of that extension in the archive up to this folder's end> .ext': "
            + ("; ".join(shown[:FOLDERS_SHOWN]) or "no regular files")
            + (f"; ... ({len(shown)} folders)" if len(shown) > FOLDERS_SHOWN else "")
            + (f". Not counted: {scan.hidden} files whose names start with '.' (macOS ._* AppleDouble sidecars, "
               ".DS_Store), which are not images" if scan.hidden else "")
            + ("" if scan.whole else ". The pass stopped before the archive's end (at the count-th match, or "
                                     f"without params.members after params.count files, {LISTED} unless given): "
                                     "what lies behind is not listed"))


def _sizes(images: list[_Image]) -> str:
    """What the images offer a canvas: the range of their heights and widths, how many fit each square, the
    tallest and the widest, and the smallest canvas that holds them all with its share of 0."""
    tall, wide = max(images, key=lambda m: m.h), max(images, key=lambda m: m.w)
    hs, ws = sorted(m.h for m in images), sorted(m.w for m in images)
    fits = []
    for s in LADDER:
        n = sum(m.h <= s and m.w <= s for m in images)
        if n:
            fits.append(f"{n} fit {s}x{s}")
        if n == len(images):
            break
    empty = 1 - sum(m.h * m.w for m in images) / (len(images) * tall.h * wide.w)
    return (f"the {len(images)} images are {hs[0]} to {hs[-1]} pixels high (median {hs[len(hs) // 2]}) and "
            f"{ws[0]} to {ws[-1]} wide (median {ws[len(ws) // 2]}), as height x width; {', '.join(fits)}; the "
            f"tallest is {tall.member.name} ({tall.h}x{tall.w}), the widest {wide.member.name} ({wide.h}x{wide.w}). "
            f"The smallest canvas that holds them all is canvas: [{tall.h}, {wide.w}], of which {empty:.0%} would "
            "be 0 beyond the images")


# ---- the table: one sheet of an .xlsx workbook that is a member of a tar.gz ----

def _tar_member(io: IO, url: str, member: str | None) -> bytes:
    """The bytes of the regular member `member` of the tar.gz at `url`. The archive of tables is small, so it is
    inflated up to the member; a name it does not hold (or None) raises with the names it does."""
    def find(raw: BinaryIO) -> bytes | list[str]:
        names = []
        with tarfile.open(fileobj=_Gunzip(raw, url), mode="r|", bufsize=TAR_READ) as tar:
            for info in tar:
                if not info.isreg():
                    continue
                if info.name == member:
                    return tar.extractfile(info).read()
                if not info.name.rpartition("/")[2].startswith("."):
                    names.append(info.name)
        return names

    found = _archive(io, url, find)
    if isinstance(found, bytes):
        return found
    more = f", ... ({len(found)} files)" if len(found) > NAMES_SHOWN else ""
    what = "params.table is needed" if member is None else f"{url} holds no member {member!r}"
    raise ValueError(f"{what}: the full member name of the .xlsx table in the second url's tar.gz. Its files are: "
                     f"{', '.join(found[:NAMES_SHOWN]) or 'none'}{more}")


def _part(book: zipfile.ZipFile, name: str, where: str) -> BinaryIO:
    """The XML part `name` of the workbook, opened for reading."""
    try:
        info = book.getinfo(name)
    except KeyError:
        raise ValueError(f"{where}: the workbook has no part {name!r}; its parts are {book.namelist()[:40]}") from None
    if info.file_size > PART_MAX:
        raise ValueError(f"{where}: the part {name} inflates to {info.file_size} bytes, more than {NAME} reads")
    return book.open(info)


def _target(base: str, target: str) -> str:
    """A relationship's target as a part name: relative to the folder of the part it belongs to, or from the
    package's root when it starts with '/'."""
    if target.startswith("/"):
        return target[1:]
    parts = base.split("/")[:-1]
    for step in target.split("/"):
        if step == "..":
            parts = parts[:-1]
        elif step != ".":
            parts.append(step)
    return "/".join(parts)


def _column(ref: str | None, after: int) -> int:
    """The column of a cell from its reference ('B4' -> 1), or the one after the last cell when it has none."""
    letters = "".join(ch for ch in ref or "" if ch.isalpha())
    if not letters:
        return after + 1
    n = 0
    for ch in letters.upper():
        n = n * 26 + ord(ch) - 64
    return n - 1


def _rows(book: zipfile.ZipFile, sheet: str, strings: list[str], where: str) -> Iterator[tuple[int, dict[int, str]]]:
    """The rows of a worksheet part in file order as (row number from 1, {column from 0: the cell's text}), cells
    without a value left out. A number is its text as the file writes it."""
    number = 0
    with _part(book, sheet, where) as part:
        for _, row in ElementTree.iterparse(part):
            if row.tag != MAIN + "row":
                continue
            number = int(row.get("r") or number + 1)
            cells: dict[int, str] = {}
            at = -1
            for cell in row.iter(MAIN + "c"):
                at = _column(cell.get("r"), at)
                kind, value = cell.get("t"), cell.find(MAIN + "v")
                if kind == "inlineStr":
                    text = "".join(t.text or "" for t in cell.iter(MAIN + "t"))
                elif value is None or value.text is None:
                    continue
                elif kind == "s":
                    text = strings[int(value.text)]
                else:
                    text = value.text
                if text.strip():
                    cells[at] = text.strip()
            yield number, cells
            row.clear()


def _read_table(io: IO, url: str, member: str | None, sheet: str | None, id_column: str | None,
                class_column: str | None) -> dict[str, str]:
    """{image id: class name} from the sheet: the first row that holds both column names is the header, and every
    row below it with a cell in the id column is one image."""
    data = _tar_member(io, url, member)
    where = f"{url}: {member}"
    try:
        book = zipfile.ZipFile(BytesIO(data))
    except zipfile.BadZipFile:
        raise ValueError(f"{where} is not an .xlsx workbook (a zip of XML parts; it starts {data[:8]!r}); {NAME} "
                         "reads the table from .xlsx only, not .xls or .csv") from None
    with book:
        with _part(book, "xl/workbook.xml", where) as part:
            sheets = [(s.get("name") or "", s.get(REL + "id")) for s in ElementTree.parse(part).iter(MAIN + "sheet")]
        with _part(book, "xl/_rels/workbook.xml.rels", where) as part:
            rels = {r.get("Id"): (r.get("Type") or "", _target("xl/workbook.xml", r.get("Target") or ""))
                    for r in ElementTree.parse(part).iter(PKG_REL + "Relationship")}
        names = [name for name, _ in sheets]
        if not sheets or (sheet is not None and sheet not in names):
            raise ValueError(f"{where} has no sheet {sheet!r} (params.sheet); its sheets are {names}")
        rid = dict(sheets)[sheet] if sheet is not None else sheets[0][1]
        if rid not in rels:
            raise ValueError(f"{where}: the sheet {sheet or names[0]!r} names no worksheet part")
        strings: list[str] = []
        shared = [target for kind, target in rels.values() if kind.endswith("/sharedStrings")]
        if shared:
            with _part(book, shared[0], where) as part:
                for _, item in ElementTree.iterparse(part):
                    if item.tag == MAIN + "si":     # the text runs of one string; phonetic runs (rPh) are no text
                        strings.append("".join(t.text or "" for t in item.iter(MAIN + "t")
                                               if not any(t in list(r) for r in item.iter(MAIN + "rPh"))))
                        item.clear()
        table: dict[str, str] = {}
        first: list[str] = []           # the first rows, for an error that offers the column names
        columns: tuple[int, int] | None = None
        for number, cells in _rows(book, rels[rid][1], strings, where):
            if columns is None:
                if cells and len(first) < 8:
                    first.append(f"row {number}: {[text[:60] for _, text in sorted(cells.items())][:16]}")
                texts = list(cells.values())
                if id_column in texts and class_column in texts and id_column != class_column:
                    if texts.count(id_column) > 1 or texts.count(class_column) > 1:
                        raise ValueError(f"{where}: row {number} holds a column name twice: {texts}")
                    at = {text: col for col, text in cells.items()}
                    columns = at[id_column], at[class_column]
                continue
            key = cells.get(columns[0])
            if key is None:
                continue
            if key in table:
                raise ValueError(f"{where}: row {number} gives the id {key!r} a second time")
            table[key] = cells.get(columns[1], "")
    sheet_name = sheet or names[0]
    if columns is None:
        raise ValueError(f"params.id_column ({id_column!r}) and params.class_column ({class_column!r}) must be two "
                         f"column names that one row of the sheet {sheet_name!r} holds (its header row), written as "
                         f"the cells are; {where}: the sheets are {names} and the first rows of {sheet_name!r} are "
                         + "; ".join(first or ["(no cells)"]))
    if not table:
        raise ValueError(f"{where}: no row below the header of the sheet {sheet_name!r} has a cell in the column "
                         f"{id_column!r}")
    return table


def _kinds(kinds: list[str]) -> str:
    """Class names with the number of images of each, the most frequent first."""
    return ", ".join(f"{name!r} {n}" for name, n in Counter(kinds).most_common()) or "none"


# ---- the arrays ----

class _Stack:
    """One image per z plane. A plane is read when a region meets it."""
    axes: str
    shape: tuple[int, ...]
    dtype = np.dtype("uint8")
    access = "plane"            # one member per z plane: a y/x region that meets the image costs decoding it whole
    voxel_size_nm = None        # a JPEG's JFIF density is a print size, not a pixel size

    def _plane(self, k: int, *rest: int | slice) -> np.ndarray:
        raise NotImplementedError

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise KeyError(f"the region names {sorted(set(region) - set(self.axes))}; the axes are {self.axes}")
        z, *rest = (region.get(axis, slice(None)) for axis in self.axes)
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[z], *rest)      # IndexError when out of range, like numpy
        planes = [self._plane(k, *rest) for k in range(self.shape[0])[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.uint8(0), self.shape[1:])[tuple(rest)].shape), self.dtype)
        return np.stack(planes)


class _Pixels(_Stack):
    """The images: each at the top left of a canvas of 0, red, green and blue along c. A member is inflated and
    decoded when a region that meets it is read; the last one decoded is kept, so the channels and the patches of
    one image cost one decoding."""
    axes = "zcyx"

    def __init__(self, io: IO, url: str, images: list[_Image], canvas: Size):
        self._io, self._url, self._images, self._canvas = io, url, images, canvas
        self.shape = (len(images), 3, *canvas)
        self._last: tuple[int, np.ndarray] | None = None

    def _plane(self, k: int, *rest: int | slice) -> np.ndarray:
        """The region (c, y, x) of plane k: image k's pixels where the region meets them, 0 elsewhere."""
        c, y, x = rest
        (H, W), image = self._canvas, self._images[k]
        cs, ys, xs = np.arange(3)[c], np.arange(H)[y], np.arange(W)[x]     # the channels, rows, columns asked for
        chans, rows, cols = np.atleast_1d(cs), np.atleast_1d(ys), np.atleast_1d(xs)
        on_y, on_x = rows < image.h, cols < image.w
        out = np.zeros((len(chans), len(rows), len(cols)), self.dtype)
        if len(chans) and on_y.any() and on_x.any():
            pixels = self._decoded(k)[np.ix_(rows[on_y], cols[on_x], chans)]       # (y, x, c)
            out[np.ix_(np.arange(len(chans)), np.flatnonzero(on_y), np.flatnonzero(on_x))] = np.moveaxis(pixels, 2, 0)
        return out[tuple(0 if np.ndim(asked) == 0 else slice(None) for asked in (cs, ys, xs))]

    def _decoded(self, k: int) -> np.ndarray:
        """Member k decoded, (h, w, 3) RGB: a three-component JPEG's samples, or a grey JPEG's as R = G = B."""
        if self._last is None or self._last[0] != k:
            self._last = None                   # the image kept is let go before the next is decoded
            m = self._images[k].member
            name = f"{self._url}: {m.name}"
            data = _archive(self._io, self._url,
                            lambda raw: _Gunzip(raw, self._url, m.point).take(m.offset - m.point.out, m.size))
            if data[:2] != SOI:
                raise ValueError(f"{name} is not a JPEG (it starts {data[:8]!r})")
            a = np.asarray(imagecodecs.jpeg_decode(data))
            stated = (m.h, m.w) if m.components == 1 else (m.h, m.w, 3)
            if a.dtype != self.dtype or a.shape != stated:
                raise ValueError(f"{name}: decoded as {a.dtype} {a.shape}, but its frame header gives {m.h}x{m.w} "
                                 f"(height x width) with {m.components} components of 8 bits")
            if a.ndim == 2:                     # grey: the same value in R, G and B
                a = np.broadcast_to(a[:, :, None], (*a.shape, 3))
            self._last = (k, a)
        return self._last[1]


class _Painted(_Stack):
    """The label: plane k holds image k's class id over the image's height x width, 0 beyond. Nothing is read."""
    axes = "zyx"

    def __init__(self, images: list[_Image], ids: list[int], canvas: Size):
        self._images, self._ids, self._canvas = images, ids, canvas
        self.shape = (len(images), *canvas)

    def _plane(self, k: int, *rest: int | slice) -> np.ndarray:
        y, x = rest
        (H, W), image = self._canvas, self._images[k]
        ys, xs = np.arange(H)[y], np.arange(W)[x]
        rows, cols = np.atleast_1d(ys), np.atleast_1d(xs)
        out = np.zeros((len(rows), len(cols)), self.dtype)
        out[np.ix_(rows < image.h, cols < image.w)] = self._ids[k]
        return out[tuple(0 if np.ndim(asked) == 0 else slice(None) for asked in (ys, xs))]


def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def _whole(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    pattern, count, canvas = p.get("members"), p.get("count"), p.get("canvas")
    skip_larger, caption = p.get("skip_larger", False), p.get("caption_rows", 0)
    classes, leave_out = p.get("classes"), p.get("leave_out")
    tabled = classes is not None or leave_out is not None
    table_params = {key: p.get(key) for key in ("table", "sheet", "id_column", "class_column", "image_name")}
    urls = list(src.urls)
    if len(urls) != (2 if tabled else 1):
        raise ValueError(f"{NAME} takes one url, the tar.gz of the images, and with params.classes or "
                         "params.leave_out a second one, the tar.gz that holds the .xlsx table (the images' archive "
                         f"first); got {len(urls)} urls with params {sorted(p)}")
    if not tabled and any(value is not None for value in table_params.values()):
        raise ValueError(f"params {sorted(k for k, v in table_params.items() if v is not None)} describe the table, "
                         "which only params.classes (a label) or params.leave_out read; give one of them, with the "
                         "table's archive as the second url, or leave the table's params out")
    url = urls[0]
    if pattern is not None and (not isinstance(pattern, str) or not pattern):
        raise ValueError("params.members must be a member name or a glob over member names such as "
                         f"'imgs/*.jpg', got {pattern!r}")
    if count is not None and not _whole(count, 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if canvas is not None and not _size(canvas):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if not _whole(caption, 0):
        raise ValueError(f"params.caption_rows must be a whole number of rows, 0 or more, got {caption!r}")
    if not isinstance(skip_larger, bool):
        raise ValueError(f"params.skip_larger must be true or false, got {skip_larger!r}")
    if classes is not None and not (isinstance(classes, dict) and classes and all(
            isinstance(name, str) and _whole(value, 0) and value <= 255 for name, value in classes.items())):
        raise ValueError("params.classes must map class names of the table to ids from 0 to 255, e.g. "
                         f"{{complete: 1, damaged: 2}}, got {classes!r}")
    if leave_out is not None and not (isinstance(leave_out, list) and leave_out
                                      and all(isinstance(name, str) for name in leave_out)):
        raise ValueError(f"params.leave_out must be a list of class names of the table, got {leave_out!r}")
    for key in ("table", "sheet", "id_column", "class_column", "image_name"):
        if table_params[key] is not None and not (isinstance(table_params[key], str) and table_params[key]):
            raise ValueError(f"params.{key} must be text, got {table_params[key]!r}")
    template = table_params["image_name"]
    if tabled and (template is None or template.count("{id}") != 1 or "/" in template):
        raise ValueError("params.image_name is needed with a table: the base name of an image's member with {id} "
                         "where the table's id stands, e.g. '{id}_edf.jpg' for members such as "
                         f"imgs/IP.307625_obj00001_edf.jpg and ids such as IP.307625_obj00001; got {template!r}")
    if pattern is not None and count is None and not any(ch in pattern for ch in GLOB_CHARS):
        count = 1               # a plain name is one member: the scan stops at it

    scan = _once(_SCANS, io, (url, pattern, count), lambda: _scan_archive(io, url, pattern, count))
    if pattern is None:
        raise ValueError("params.members is required: a glob over the member names of the images, such as "
                         f"'imgs/*.jpg'; {url}: {_folders(scan)}")
    found = scan.members
    skipped = (f" ({scan.sidecars} more members match it and are macOS AppleDouble ._* sidecars, never images)"
               if scan.sidecars else "")
    if not found:
        raise ValueError(f"no image of {url} matches params.members {pattern!r}{skipped}; {_folders(scan)}")
    if count is not None and len(found) < count:
        raise ValueError(f"{url}: {len(found)} images match params.members {pattern!r}{skipped}, params.count says "
                         f"{count}; {_folders(scan)}")
    by_name: dict[str, _Member] = {}
    for m in found:
        if m.name in by_name:
            raise ValueError(f"{url} holds the member {m.name!r} twice; the plane order would be arbitrary")
        by_name[m.name] = m
    found = [by_name[name] for name in sorted(by_name)]
    part = "" if scan.whole else (f"; these are the first {len(found)} matches in archive order (params.count), "
                                  f"up to {scan.members[-1].name}, not the whole archive")

    kinds: list[str | None] = [None] * len(found)
    if tabled:
        key = (urls[1], *(table_params[k] for k in ("table", "sheet", "id_column", "class_column")))
        table = _once(_TABLES, io, key, lambda: _read_table(io, *key))
        before, _, behind = template.partition("{id}")
        unnamed, missing = [], []
        for i, m in enumerate(found):
            base = m.name.rpartition("/")[2]
            if not (base.startswith(before) and base.endswith(behind) and len(base) >= len(before) + len(behind)):
                unnamed.append(base)
                continue
            ident = base[len(before):len(base) - len(behind)]
            if ident in table:
                kinds[i] = table[ident]
            else:
                missing.append(f"{base} (id {ident!r})")
        if unnamed:
            raise ValueError(f"{len(unnamed)} of the {len(found)} images are not named as params.image_name "
                             f"{template!r} says, e.g. {unnamed[:5]}")
        if missing:
            raise ValueError(f"{len(missing)} of the {len(found)} images have no row in the table {urls[1]}: "
                             f"{table_params['table']}, e.g. {missing[:5]}; the table's {len(table)} ids start "
                             f"{list(table)[:5]}. params.image_name ({template!r}) says how a member's base name is "
                             "made of its id")
        offered = (f"the classes of the {len(found)} images are {_kinds(kinds)}{part}; the table's {len(table)} "
                   f"rows hold {_kinds(list(table.values()))}")
        if leave_out is not None:
            unknown = sorted(set(leave_out) - set(table.values()))
            if unknown:
                raise ValueError(f"params.leave_out names {unknown}, which the table's column "
                                 f"{table_params['class_column']!r} does not hold; {offered}")
    images = [_Image(m, m.h - caption, m.w, kind) for m, kind in zip(found, kinds)
              if leave_out is None or kind not in leave_out]
    if leave_out is not None:
        part += f"; {len(found) - len(images)} of them are of the classes in params.leave_out and are left out"
        if not images:
            raise ValueError(f"no image is left: all {len(found)} are of the classes in params.leave_out {leave_out}")
    short = [im for im in images if im.h < 0]
    if short:
        raise ValueError(f"params.caption_rows is {caption}, but {len(short)} of the images are lower than that, "
                         f"e.g. {short[0].member.name} ({short[0].member.h}x{short[0].w}, height x width): the "
                         "caption is not that high in every image")
    bare = [im for im in images if im.h == 0]       # exactly the caption's rows: a caption with no picture over it
    if bare:
        images = [im for im in images if im.h]
        part += (f"; {len(bare)} more are exactly {caption} rows high, a caption with no picture, and are left out "
                 f"(e.g. {bare[0].member.name})")
        if not images:
            raise ValueError(f"no image is left: all are exactly params.caption_rows {caption} rows high")

    stated = f" (without the last {caption} rows of each, params.caption_rows)" if caption else ""
    if canvas is None:
        raise ValueError(f"params.canvas is required: [height, width] of every plane; {_sizes(images)}{stated}"
                         f"{part}. Images larger than the canvas raise, or are left out with skip_larger: true")
    H, W = canvas
    larger = [im for im in images if im.h > H or im.w > W]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of the images are larger than params.canvas {H}x{W}, e.g. "
                         f"{larger[0].member.name} ({larger[0].h}x{larger[0].w}); {_sizes(images)}{stated}{part}. "
                         "Give a canvas that holds them, or skip_larger: true to leave them out of the array")
    chosen = [im for im in images if im.h <= H and im.w <= W]
    if not chosen:
        raise ValueError(f"no image is left: all {len(larger)} are larger than params.canvas {H}x{W}; "
                         f"{_sizes(images)}{stated}{part}")
    if classes is None:
        return _Pixels(io, url, chosen, (H, W))
    unmapped = sorted({im.kind for im in chosen if im.kind and im.kind not in classes})
    if unmapped:
        raise ValueError(f"params.classes has no id for {unmapped}: every class name of the array's images needs "
                         f"one (0 leaves its images unlabelled), or is named in params.leave_out; {offered}")
    ids = [classes.get(im.kind, 0) if im.kind else 0 for im in chosen]      # an empty class cell is no class: 0
    if not any(ids):
        raise ValueError(f"the label would be 0 everywhere: params.classes gives no image a nonzero id; {offered}")
    return _Painted(chosen, ids, (H, W))
