"""Single-page 8-bit RGB TIFFs of differing height and width that are members of a zip, one image per z plane on
a canvas the binding gives (zcyx uint8), and the class a CSV table gives each image as a label on the same planes
(zyx uint8).

Such a dataset is a zip of small pictures, one object each and no two of them surely of one size, and a CSV beside
it with one row per image: a column with the image's file name and columns with its class (Zenodo 19119233:
`PlanktoShare.zip` with 53,325 deflated `PlanktoShare/<name>.tif`, and `PlanktoShare_labels.csv` with `imageID`,
`group`, `customName` and others). One snippet reads both arrays, so that they have the same planes by the same
rule:

- the planes are the members the urls choose (`<zip url>::<glob>`), sorted by member name; with a table, a member
  without a row is left out or kept unlabelled as `params.no_row` says, and with `params.duplicates: first` a
  member whose bytes the zip's directory states to be those of an earlier one (CRC-32 and size) is left out;
- every plane is `params.canvas` [height, width], the image unchanged in its centre and 0 around it; an image
  larger than the canvas raises or leaves its plane 0, as `params.larger` says;
- with `params.class_column` the array is the label: the 1-based position in `params.classes` of the image's
  class on the pixels the image occupies, 0 on the fill around it.

A member's height and width are in its own TIFF header, and a deflated member cannot be read from the middle, so
no open reads them all. Open reads the zip's directory, the table and the first image; plane k costs member k,
one request, when it is read.

The pixel size is what `params.pixel_size` says. `tags` (default): what the first image's resolution tags state,
and an image that states another raises when its plane is read. `unstated`: the array states none
(`voxel_size_nm` None) and no image's resolution tags are read or compared, for files whose tags are what the
software that wrote them puts there (72, 96 or 300 per inch, or none at all, mixed within one zip: BioStudies
S-BIAD1478) and not a calibration.

A member that begins as a TIFF and holds no whole image (its first image directory or its image data lie beyond
the member's end: a file cut short) is what `params.damaged` says: `error` (default) raises when its plane is
read, `empty` leaves its plane 0 in the pictures and in the label.

An RGB image with further samples per pixel behind its three colours (RGBA: an alpha sample) is what
`params.extra_samples` says: `error` (default) raises when its plane is read, `drop` reads its red, green and
blue as stored and leaves the further samples out.

A step that still fails in transit after the harness's own attempts (a proxy's 502 for the tunnel, a dropped
connection, a timeout, a 5xx) is made again here, a few times (`_again`): a zip's directory, the table, a member.
Nothing else is: a 4xx, the byte cap, a host that is not allowed and whatever a file says are raised at once.

It is tiff-rgb-zip-csv-image-class-canvas-i1143 with `pixel_size`, `damaged` and `extra_samples` added; without
those params the two read alike, but for the wording of the errors they are about.
"""
import csv
import struct
import time
from collections import Counter
from fnmatch import fnmatchcase
from io import StringIO
from pathlib import Path
from typing import BinaryIO, Callable, TypeVar
from zipfile import BadZipFile, ZipFile, ZipInfo

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-rgb-zip-csv-image-class-canvas-i1272"
GLOB_CHARS = "*?["
OFFER_MAX = 40              # folders, columns or values listed in an error
SHOWN = 12                  # a column with at most this many distinct values is listed with all of them
EXAMPLES = 8                # file names or rows named in an error
MAX_CLASSES = 255           # ids are uint8, and 0 is the fill
MAX_TABLE = 1 << 28         # bytes of a table this snippet reads whole
CANVASES = ([64, 64], [128, 128], [256, 256], [512, 512], [1024, 1024], [2048, 2048])   # offered without a canvas
UNIT_NM = {2: 25_400_000.0, 3: 10_000_000.0}    # TIFF ResolutionUnit: inch, centimetre
NO_ROW = ("leave_out", "zero")
DUPLICATES = ("keep", "first")
LARGER = ("error", "empty")
PIXEL_SIZE = ("tags", "unstated")
DAMAGED = ("error", "empty")
EXTRA_SAMPLES = ("error", "drop")
FIRST_TRIES = 8             # damaged members passed over at open on the way to the first whole image
WAITS = (2.0, 10.0, 30.0, 60.0)     # seconds before each further try of a step that failed in transit

Size = tuple[int, int]      # (height, width)
T = TypeVar("T")


def _transient(e: BaseException) -> bool:
    """A failure of the transfer and not of the file: the HTTP client's transport errors (a proxy that answers
    502 for the tunnel, a connection refused, dropped or cut inside a body, a timeout), a 5xx answer, and the
    plain OSError `io` raises for a body of another length than the server stated. Told by class name, since a
    snippet may not import the client. A 4xx (a 404, a 429 the harness has waited on), the byte cap, a host that
    is not allowed, a file that is missing and everything a file says are not."""
    names = {c.__name__ for c in type(e).__mro__}
    if "TransportError" in names:
        return True
    if "HTTPStatusError" in names:
        status = getattr(getattr(e, "response", None), "status_code", None)
        return isinstance(status, int) and status >= 500
    return type(e) is OSError and e.errno is None


def _again(step: Callable[[], T]) -> T:
    """`step()`, made again after each of WAITS while it fails in transit; the failure of the last try is
    raised, and any other error at once. The harness has by then asked four times within 21 s for the request
    that failed; what it cached of the step is not asked for again."""
    for wait in WAITS:
        try:
            return step()
        except Exception as e:
            if not _transient(e):
                raise
            time.sleep(wait)
    return step()


def _more(items: list[str], limit: int) -> str:
    """`items` joined, cut at `limit` with the number left out."""
    rest = f" and {len(items) - limit} more" if len(items) > limit else ""
    return f"{', '.join(items[:limit]) or 'none'}{rest}"


# ---- the images: the members the urls choose ----

class _File:
    """One image: its member url, its file name (what a row names it by) and what the zip's directory says."""

    def __init__(self, zip_url: str, info: ZipInfo) -> None:
        self.url = f"{zip_url}::{info.filename}"
        self.base = info.filename.rpartition("/")[2]
        self.bytes, self.crc = info.file_size, info.CRC


def _directory(zip_url: str, io: IO) -> list[ZipInfo]:
    """The zip's files (no folders) from its directory, read by range, or from the staged zip where the server
    takes no ranges. The whole step, its opening and its range reads, is made again when it fails in transit."""
    def step() -> list[ZipInfo]:
        handle: BinaryIO
        try:
            handle = io.open(zip_url)
        except NeedsFetch:
            handle = open(io.fetch(zip_url), "rb")
        try:
            with ZipFile(handle) as zf:
                return [i for i in zf.infolist() if not i.is_dir()]
        except BadZipFile as e:     # zipfile calls a read of the end record that raised an OSError "not a zip"
            if isinstance(e.__context__, OSError):
                raise e.__context__ from None       # the read's own failure: the file was not looked at
            raise
        finally:
            handle.close()

    try:
        return _again(step)
    except BadZipFile as e:
        raise ValueError(f"{zip_url} is not a zip ({e}); the urls are the images as '<zip url>::<member pattern>' "
                         "and, for a label or to choose the images that have a row, the table (a url ending "
                         ".csv)") from e


def _offer(infos: list[ZipInfo]) -> str:
    """What a zip holds, as file counts by folder and extension: an error's reader writes a pattern from it."""
    counts: dict[str, Counter] = {}
    for info in infos:
        folder, _, base = info.filename.rpartition("/")
        ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
        counts.setdefault(folder + "/" if folder else "(top level)", Counter())[ext] += 1
    lines = [f"{folder!r}: " + ", ".join(f"{n} {ext}" for ext, n in sorted(by_ext.items()))
             for folder, by_ext in sorted(counts.items())]
    first = f" (the first is {infos[0].filename!r})" if infos else ""
    return f"it holds {len(infos)} files{first}: {_more(lines, OFFER_MAX)}"


def _files(urls: list[str], io: IO) -> list[_File]:
    """The images in plane order: the members each url chooses, sorted by member name within their zip, the zips
    in the order the urls first name them."""
    chosen: dict[str, dict[str, ZipInfo]] = {}      # zip url -> member name -> its directory entry
    listed: dict[str, list[ZipInfo]] = {}
    for url in urls:
        zip_url, sep, pattern = url.rpartition("::")
        if not sep or "::" in zip_url:
            infos = _directory(url, io) if not sep else []
            holds = f"; {url}: {_offer(infos)}" if infos else ""
            raise ValueError(f"{url}: an image url is '<zip url>::<member pattern>' (fnmatch, `*` also crosses "
                             f"`/`), e.g. '<zip url>::images/*.tif', or one member's name{holds}")
        if zip_url not in listed:
            listed[zip_url] = _directory(zip_url, io)
        infos = listed[zip_url]
        if any(ch in pattern for ch in GLOB_CHARS):
            matched = [i for i in infos if fnmatchcase(i.filename, pattern)]
        else:
            matched = [i for i in infos if i.filename == pattern]
        if not matched:
            raise ValueError(f"no member of {zip_url} matches {pattern!r}; {_offer(infos)}")
        members = chosen.setdefault(zip_url, {})
        for info in matched:
            if info.filename in members:
                raise ValueError(f"the urls name {zip_url}::{info.filename} twice; every image is one plane")
            if info.flag_bits & 1:
                raise ValueError(f"{zip_url}::{info.filename} is encrypted, which this snippet does not read")
            members[info.filename] = info
    return [_File(zip_url, members[name]) for zip_url, members in chosen.items() for name in sorted(members)]


class _Damaged(ValueError):
    """A member that begins as a TIFF and holds no whole image. The message says what is missing."""


def _first_ifd(path: Path) -> int | None:
    """Where a TIFF's header places its first image directory; None for a file that does not begin as a TIFF."""
    with open(path, "rb") as f:
        head = f.read(16)
    order = {b"II": "<", b"MM": ">"}.get(head[:2])
    if order is None or len(head) < 8:
        return None
    version = struct.unpack(order + "H", head[2:4])[0]
    if version == 42:
        return int(struct.unpack(order + "I", head[4:8])[0])
    if version == 43 and len(head) == 16:
        return int(struct.unpack(order + "Q", head[8:16])[0])
    return None


def _header(io: IO, file: _File, within: Size | None, tags: bool,
            drop: bool) -> tuple[Size, float | None, np.ndarray | None]:
    """(height, width), the pixel size in nm that the resolution tags state (None where they state none, and
    where `tags` is false: they are then not looked at) and, where the image is no larger than `within`, the
    samples as (3, Y, X), of the single-page 8-bit RGB TIFF that the member is. The member is staged whole: it is
    one plane, and a deflated member is not read from the middle. A member cut short raises `_Damaged`, from its
    header and tags alone, so the pictures and the label find it alike. With `drop`, an image of more than three
    samples per pixel is its first three, the colours; without, it raises like any file of another kind."""
    path = _again(lambda: io.fetch(file.url))
    held = path.stat().st_size
    ifd = _first_ifd(path)
    try:
        with tifffile.TiffFile(path) as tif:
            pages = len(tif.pages)
            if pages == 0:
                raise _Damaged(f"{file.url}: a TIFF of {held} bytes that holds no image: its header places the "
                               f"first image directory at byte {ifd}, which the file does not hold whole")
            page = tif.pages[0]
            samples = int(page.samplesperpixel)
            rgb = (pages == 1 and page.axes in ("YXS", "SYX") and samples >= 3 and page.dtype == np.uint8
                   and page.photometric == tifffile.PHOTOMETRIC.RGB)
            if not rgb or (samples > 3 and not drop):
                more = ""
                if rgb:     # three colours and more: what the further samples are, and the param that reads it
                    kinds = [getattr(e, "name", str(e)) for e in page.extrasamples]
                    more = (f". This one is RGB with {samples - 3} further sample{'s' if samples > 4 else ''} per "
                            f"pixel (its ExtraSamples tag: {', '.join(kinds) or 'absent'}; ASSOCALPHA and "
                            "UNASSALPHA are an alpha sample): params.extra_samples: drop, on the pictures and "
                            "their label, reads the red, green and blue samples of such an image as stored and "
                            "leaves the further ones out")
                raise ValueError(f"{file.url}: a TIFF of {pages} page{'s' if pages != 1 else ''}, the first "
                                 f"{page.dtype} {page.axes} {tuple(page.shape)}, photometric "
                                 f"{page.photometric.name}; this snippet reads single-page 8-bit RGB TIFFs (three "
                                 f"samples per pixel) only{more}")
            size = (int(page.imagelength), int(page.imagewidth))
            end = max((int(o) + int(n) for o, n in zip(page.dataoffsets, page.databytecounts)), default=0)
            if end > held:
                raise _Damaged(f"{file.url}: a TIFF of {held} bytes whose image ({size[0]}x{size[1]}, height x "
                               f"width) is not whole: its tags place image data up to byte {end}")
            nm = _pixel_nm(page) if tags else None
            pixels = within is not None and size[0] <= within[0] and size[1] <= within[1]
            a = page.asarray() if pixels else None      # an image larger than the canvas is not decoded
            planar = page.axes == "SYX"
    except tifffile.TiffFileError as e:
        if ifd is not None:     # it begins as a TIFF, and what follows is not one
            raise _Damaged(f"{file.url}: a TIFF of {held} bytes that cannot be read ({e})") from None
        raise ValueError(f"{file.url}: not a TIFF file ({e}); the urls must choose TIFF images only, so end the "
                         "pattern in the files' extension") from None
    if a is None:
        return size, nm, None
    a = np.asarray(a)
    if a.shape != ((samples, *size) if planar else (*size, samples)):
        raise ValueError(f"{file.url}: the page decodes as {a.shape} where its header states {size[0]}x{size[1]} "
                         f"(height x width) of {samples} samples")
    return size, nm, np.ascontiguousarray((a if planar else np.moveaxis(a, 2, 0))[:3])   # the colours come first


def _pixel_nm(page: tifffile.TiffPage) -> float | None:
    """The pixel size in nm, where the page states one resolution for x and y in pixels per centimetre or inch;
    None where it states none, no unit, or two that differ."""
    tags = page.tags
    unit = tags["ResolutionUnit"].value if "ResolutionUnit" in tags else None
    if "XResolution" not in tags or "YResolution" not in tags or unit is None or int(unit) not in UNIT_NM:
        return None
    per_unit = []
    for name in ("XResolution", "YResolution"):
        value = tags[name].value
        num, den = value if isinstance(value, tuple) else (value, 1)
        if not num or not den:
            return None
        per_unit.append(num / den)
    if per_unit[0] != per_unit[1]:
        return None
    return UNIT_NM[int(unit)] / per_unit[0]


# ---- the table: its columns, the class of each row and the row of each image ----

class _Table:
    """A CSV table as text: the header's names, and each data row with the line it ends on."""

    def __init__(self, url: str, header: list[str], rows: list[list[str]], lines: list[int]) -> None:
        self.url, self.header, self.rows, self.lines = url, header, rows, lines

    def column(self, index: int) -> list[str]:
        return [row[index] for row in self.rows]


def _counts(values: list[str]) -> str:
    """The distinct values with the rows that have each, as an error names them."""
    counts = Counter(values)
    return _more([f"{v!r} (x{counts[v]})" for v in sorted(counts)], 4 * OFFER_MAX)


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


def _rows(table: _Table, column: int) -> dict[str, int]:
    """The index of each image's row, by the file name in the image column. Two rows for one image raise."""
    row_of: dict[str, int] = {}
    again: dict[str, list[int]] = {}            # an image named by several rows: the lines of all of them
    for k, image in enumerate(table.column(column)):
        if image in row_of:
            again.setdefault(image, [table.lines[row_of[image]]]).append(table.lines[k])
        row_of.setdefault(image, k)
    if again:
        twice = [f"{image!r} (lines {_more([str(n) for n in at], 3)})" for image, at in again.items()]
        raise ValueError(f"column {table.header[column]!r} of {table.url} names {len(again)} images more than "
                         f"once: {_more(twice, EXAMPLES)}. An image has one row, and this snippet does not choose "
                         f"between two; {_columns(table)}")
    return row_of


def _class_ids(table: _Table, column: int, classes: object, used: list[int]) -> tuple[list[int], list[str]]:
    """Each row's class id, the 1-based position in `classes` of the row's value in the class column (0 for a row
    whose value is not named and whose image is no plane), and the names in id order. Refused: a list that is no
    list of distinct names, and one that leaves out a value a plane's row (`used`) holds."""
    name = table.header[column]
    values = table.column(column)
    held = [values[r] for r in used]
    holds = (f"column {name!r} holds {len(set(held))} distinct values on the {len(held)} rows of this array's "
             f"images, each with its rows: {_counts(held)}")
    named = [str(c).strip() if isinstance(c, (str, int)) and not isinstance(c, bool) else None
             for c in (classes if isinstance(classes, (list, tuple)) else [None])]
    if not named or None in named or "" in named or len(set(named)) != len(named) or len(named) > MAX_CLASSES:
        raise ValueError(f"params.classes is needed, the values of column {name!r} in class id order (id = "
                         f"position, from 1; each once, at most {MAX_CLASSES}; got {classes!r}); {holds}. Name "
                         "every one of these, in the order the record lists its classes")
    position = {str(c): k + 1 for k, c in enumerate(named)}
    counts = Counter(held)
    unnamed = [f"{v!r} (x{counts[v]})" for v in sorted(counts) if v not in position]
    if unnamed:
        raise ValueError(f"params.classes {list(position)} leaves out {len(unnamed)} of the values of the class "
                         f"column: {_more(unnamed, OFFER_MAX)}. A row whose value is not a class has no id, and "
                         f"nothing is left 0 for it; {holds}. Name every one of these")
    return [position.get(v, 0) for v in values], [str(c) for c in named]


# ---- the arrays ----

class _Planes:
    """One plane per image, the image in the centre of the canvas. Without `ids` the pictures, zcyx uint8; with
    them the class of each image on the pixels it occupies, zyx uint8."""

    def __init__(self, io: IO, files: list[_File], canvas: Size, larger: str, ids: np.ndarray | None,
                 classes: list[str] | None, tags: bool, nm: float | None, damaged: str, first: int,
                 drop: bool) -> None:
        self._io, self._files, self._canvas, self._larger, self._ids = io, files, canvas, larger, ids
        self._damaged = damaged                             # error or empty: what becomes of a member cut short
        self._drop = drop                                   # extra_samples: drop. False: an RGBA image raises
        self._first = first                                 # the first whole image: the one open read
        self._tags = tags                                   # pixel_size: tags. False: no image's tags are compared
        self._nm = nm                                       # with tags: what the first image states, and every
        #                                                     other must; without: None, the array states no size
        self.classes = classes                              # the class names in id order: id = position, from 1
        self.axes: str = "zcyx" if ids is None else "zyx"
        self._plane_shape = (3, *canvas) if ids is None else canvas
        self.shape: tuple[int, ...] = (len(files), *self._plane_shape)
        self.dtype: np.dtype = np.dtype(np.uint8)
        self.voxel_size_nm: dict[str, float] | None = None if nm is None else {"y": nm, "x": nm}
        self.access: str = "plane"      # one file per z plane: any region of it costs the file
        self._sizes: dict[int, Size | None] = {}            # the images met so far; None: a damaged member
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: its c planes share it

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self._plane_shape, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k: image k (or its class id) in the centre of zeros."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        file = self._files[k]
        pixels = self._ids is None
        img = None
        if k not in self._sizes or (pixels and self._sizes[k] is not None):
            try:
                self._sizes[k], nm, img = _header(self._io, file, self._canvas if pixels else None, self._tags,
                                                  self._drop)
            except _Damaged as e:
                if self._damaged == "error":
                    raise ValueError(_no_image(e, k)) from None
                self._sizes[k] = None
            else:
                if self._tags and nm != self._nm:
                    raise ValueError(_other_size(file, nm, self._files[self._first], self._nm, k))
        size, (H, W) = self._sizes[k], self._canvas
        plane = np.zeros(self._plane_shape, self.dtype)
        if size is None:        # damaged: empty leaves the plane 0, in the pictures and in the label alike
            pass
        elif size[0] > H or size[1] > W:
            if self._larger == "error":
                raise ValueError(_too_large(file, size, self._canvas, k))
        else:       # larger: empty leaves the plane 0, in the pictures and in the label alike
            (h, w), y, x = size, (H - size[0]) // 2, (W - size[1]) // 2
            plane[..., y:y + h, x:x + w] = img if pixels else self._ids[k]
        self._last = (k, plane)
        return plane


def _stated(nm: float | None) -> str:
    """A pixel size as an error names it: in nm and, since such tags are mostly per inch, in pixels per inch."""
    return "none" if nm is None else f"{nm:.6g} nm ({UNIT_NM[2] / nm:.6g} pixels per inch)"


def _other_size(file: _File, nm: float | None, first: _File, first_nm: float | None, k: int) -> str:
    return (f"{file.url} (plane {k}): its resolution tags state a pixel size of {_stated(nm)} where the array's "
            f"first image ({first.url}) states {_stated(first_nm)}. With params.pixel_size: tags (the default) "
            "the array has the pixel size of its first image's tags and every image must state the same. Where "
            "the tags are a calibration, bind the files of another pixel size in an array of their own. Where "
            "they are not (what the writing software puts there, such as 72, 96 or 300 pixels per inch, or tags "
            "that some files lack, and a record that states no pixel size), give params.pixel_size: unstated on "
            "the pictures and their label: every image is then read whatever its tags, and the array states no "
            "pixel size (voxel_size_nm None)")


def _no_image(e: _Damaged, k: int) -> str:
    return (f"{e} (plane {k}). A file cut short has no picture to read: with params.damaged: error (the default) "
            "its plane raises; params.damaged: empty, on the pictures and their label, leaves the plane of every "
            "such member 0 in both (the same value on both)")


def _too_large(file: _File, size: Size, canvas: Size, k: int) -> str:
    return (f"{file.url} (plane {k}): the image is {size[0]}x{size[1]} (height x width), larger than params.canvas "
            f"{canvas[0]}x{canvas[1]}. Nothing is cropped: give a canvas that holds it, or params.larger: empty, "
            "which leaves the plane of every such image 0 in the pictures and in the label (the same value on "
            "both)")


def _sizes_offered(files: list[_File], first: Size) -> str:   # files[0]: the image `first` is the size of
    """What the images offer a canvas, without reading them: the zip's directory states each member's size in
    bytes, and for files laid out as the first (if that one is uncompressed: three bytes a pixel and the bytes of
    its header and tags) that is a number of pixels."""
    sizes = np.array([f.bytes for f in files], dtype=np.int64)
    largest = files[int(sizes.argmax())]
    stated = (f"the first image ({files[0].base}) is {first[0]}x{first[1]} (height x width) in {files[0].bytes} "
              f"bytes; the {len(files)} images are {int(sizes.min())} to {int(sizes.max())} bytes (median "
              f"{int(np.median(sizes))}; the largest is {largest.base})")
    overhead = files[0].bytes - 3 * first[0] * first[1]
    if not 0 <= overhead <= 65536:      # the first file is compressed, or carries more than tags beside its pixels
        return stated + ". The first is not an uncompressed image with a short header, so bytes say little of pixels"
    pixels = np.maximum(sizes - overhead, 0) // 3
    over = [f"{int((pixels > c[0] * c[1]).sum())} hold more than {c}" for c in CANVASES]
    points = ", ".join(f"{name} {int(v)} (a square of {int(v ** 0.5)})" for name, v in
                       zip(("median", "90%", "99%", "largest"), [*np.percentile(pixels, [50, 90, 99]), pixels.max()]))
    return (f"{stated}. If every file is laid out as the first (uncompressed, 3 bytes a pixel and about {overhead} "
            f"bytes of header and tags), their pixel counts are: {points}; and of the canvases {CANVASES} an image "
            f"with more pixels than the canvas cannot fit: {', '.join(over)}. A long narrow image of fewer pixels "
            "may not fit either: heights and widths are in each file's own header, read when its plane is read")


def _choice(params: dict, key: str, choices: tuple[str, ...]) -> str:
    value = params.get(key, choices[0])
    if value not in choices:
        raise ValueError(f"params.{key} must be one of {list(choices)} (default {choices[0]!r}), got {value!r}")
    return value


def _is_table(url: str) -> bool:
    """Whether the url names the table: its path ends .csv (a query and a trailing /content left out)."""
    path = url.partition("?")[0].partition("#")[0].lower()
    return path.removesuffix("/content").endswith(".csv")


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    tables = [u for u in src.urls if _is_table(u)]
    images = [u for u in src.urls if not _is_table(u)]
    if len(tables) > 1 or not images:
        raise ValueError(f"{NAME} takes the images as '<zip url>::<member pattern>' urls and at most one table (a "
                         f"url ending .csv), got {list(src.urls)}")
    larger, duplicates = _choice(p, "larger", LARGER), _choice(p, "duplicates", DUPLICATES)
    tags, damaged = _choice(p, "pixel_size", PIXEL_SIZE) == "tags", _choice(p, "damaged", DAMAGED)
    drop = _choice(p, "extra_samples", EXTRA_SAMPLES) == "drop"
    canvas = p.get("canvas")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(
            isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    label = p.get("class_column") is not None or p.get("classes") is not None
    if not tables and (label or any(p.get(k) is not None for k in ("image_column", "no_row"))):
        raise ValueError("params.image_column, class_column, classes and no_row are about the table, and the urls "
                         f"name none (a url ending .csv), got {list(src.urls)}")
    if p.get("no_row") is not None and p["no_row"] not in NO_ROW:
        raise ValueError(f"params.no_row must be one of {list(NO_ROW)}, got {p['no_row']!r}")
    files = _files(images, io)

    ids: list[int] | None = None
    classes: list[str] | None = None
    if tables:
        table = _read_table(_again(lambda: io.fetch(tables[0])), tables[0])
        row_of = _rows(table, _column(table, p.get("image_column"), "image_column", "each image's file name"))
        bases = Counter(f.base for f in files)
        twice = [b for b, n in bases.items() if n > 1 and b in row_of]
        if twice:
            raise ValueError(f"{len(twice)} file names are those of several chosen members (in different folders "
                             f"or zips), so a row does not say which it means: {_more(sorted(twice), EXAMPLES)}")
        missing = [f for f in files if f.base not in row_of]
        if len(missing) == len(files):
            raise ValueError(f"none of the {len(files)} chosen members has a row: a row is found by the member's "
                             f"file name without folders, extension included (the first is {files[0].base!r}); "
                             f"{_columns(table)}")
        if missing and p.get("no_row") is None:
            raise ValueError(f"{len(missing)} of the {len(files)} chosen members have no row in the table "
                             f"({_more([f.base for f in missing], EXAMPLES)}), and params.no_row says what "
                             f"becomes of them (got {p.get('no_row')!r}): 'leave_out' leaves them out of the "
                             "array, 'zero' keeps their planes, which a label leaves 0 (an image without a class). "
                             "Give the pictures and their label the same table, image_column and no_row")
        if p.get("no_row") == "leave_out":
            files = [f for f in files if f.base in row_of]
        if label:
            class_column = _column(table, p.get("class_column"), "class_column", "each image's class")
            used = [row_of[f.base] for f in files if f.base in row_of]
            row_ids, classes = _class_ids(table, class_column, p.get("classes"), used)
            ids = [row_ids[row_of[f.base]] if f.base in row_of else 0 for f in files]

    if duplicates == "first":       # after no_row: of two equal images the one that stays is one with a row
        seen: dict[tuple[int, int], int] = {}
        keep: list[int] = []
        for k, f in enumerate(files):
            j = seen.setdefault((f.crc, f.bytes), k)
            if j == k:
                keep.append(k)
            elif ids is not None and ids[j] != ids[k]:
                raise ValueError(f"{files[j].url} and {files[k].base} hold the same bytes (CRC-32 and size in the "
                                 f"zip's directory) and their rows differ in column {p.get('class_column')!r}; "
                                 "params.duplicates: first would choose between two classes of one picture")
        files = [files[k] for k in keep]
        ids = None if ids is None else [ids[k] for k in keep]

    at = 0      # one member: the kind of file, and its pixel size. With damaged: empty, the first whole one
    while True:
        try:
            first, nm, _ = _header(io, files[at], None, tags, drop)
            break
        except _Damaged as e:
            if damaged == "error":
                raise ValueError(_no_image(e, at)) from None
            at += 1
            if at in (len(files), FIRST_TRIES):
                raise ValueError(f"{_no_image(e, at - 1)}. The first {at} of the {len(files)} chosen members are "
                                 "all such files, so open found no image to take the kind of file from") from None
    if canvas is None:
        whole = [files[at], *files[:at], *files[at + 1:]]
        raise ValueError(f"params.canvas is needed, [height, width] of every plane: the images differ in size and "
                         f"an array has one shape. {_sizes_offered(whole, first)}. An image sits unchanged in the "
                         "centre of its plane with 0 around it; params.larger says what becomes of one larger than "
                         "the canvas ('error' raises when its plane is read, 'empty' leaves its plane 0)")
    if larger == "error" and (first[0] > canvas[0] or first[1] > canvas[1]):
        raise ValueError(_too_large(files[at], first, (canvas[0], canvas[1]), at))
    array = _Planes(io, files, (canvas[0], canvas[1]), larger, None if ids is None else np.array(ids, np.uint8),
                    classes, tags, nm, damaged, at, drop)
    array._sizes.update({k: None for k in range(at)})
    array._sizes[at] = first
    return array
