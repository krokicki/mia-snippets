"""Single-page 8-bit RGB TIFFs of differing height and width that are members of one or several zips, one image
per z plane on a canvas the binding gives (zcyx uint8), and the class a CSV table gives each image as a label on
the same planes (zyx uint8), where the table names an image by its file name WITHOUT the extension.

Such a dataset is a set of zips of pictures and a CSV beside them with one row per labelled image: a column with
the image's name and a column with its class (Zenodo 20052262: `prostate_development_cohort_part_001..010.zip`
with 3,993 deflated `PRD_P025_D1_351.tiff`, 33 depth levels of each of 121 biopsies, and
`prostate_development_cohort.csv` with `case_id`, `slide_id`, `label`, whose 121 rows name the central level of
each biopsy as `PRD_P025_D1_395`). One snippet reads both arrays, so that they have the same planes by the same
rule:

- the planes are the members the urls choose (`<zip url>::<glob>`, any number of zips), sorted by member name
  within their zip; with a table, a member without a row is left out or kept unlabelled as `params.no_row` says,
  and with `params.duplicates: first` a member whose bytes a zip's directory states to be those of an earlier one
  (CRC-32 and size) is left out;
- a row belongs to the member whose file name without folders and without its extension equals the row's cell in
  `params.image_column`; rows of images the urls do not choose are ignored;
- every plane is `params.canvas` [height, width], the image unchanged in its centre and 0 around it; an image
  larger than the canvas raises or leaves its plane 0, as `params.larger` says;
- with `params.class_column` the array is the label: the 1-based position in `params.classes` of the image's
  class on the pixels the image occupies, 0 on the fill around it.

A member's height and width are in its own TIFF directory, which may lie at the end of the file, and a deflated
member cannot be read from the middle, so no open with a canvas reads them all. Open reads the zips'
directories, the table and the first image; plane k costs member k, one request, when it is read, and of a page
kept in strips only the strips under the rows asked for are decoded. Without a canvas, open measures the images
(up to MEASURE_MAX bytes of members) and raises with their heights and widths.
"""
import csv
import operator
from collections import Counter
from fnmatch import fnmatchcase
from io import StringIO
from pathlib import Path
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile, ZipInfo

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-rgb-zip-csv-stem-class-canvas-i1483"
GLOB_CHARS = "*?["
OFFER_MAX = 40              # folders, columns, values or image sizes listed in an error
SHOWN = 12                  # a column with at most this many distinct values is listed with all of them
EXAMPLES = 8                # file names or rows named in an error
MAX_CLASSES = 255           # ids are uint8, and 0 is the fill
MAX_TABLE = 1 << 28         # bytes of a table this snippet reads whole
MEASURE_MAX = 1 << 29       # bytes of members an open without a canvas takes to measure the images
UNIT_NM = {2: 25_400_000.0, 3: 10_000_000.0}    # TIFF ResolutionUnit: inch, centimetre
NO_ROW = ("leave_out", "zero")
DUPLICATES = ("keep", "first")
LARGER = ("error", "empty")

Size = tuple[int, int]      # (height, width)


def _more(items: list[str], limit: int) -> str:
    """`items` joined, cut at `limit` with the number left out."""
    rest = f" and {len(items) - limit} more" if len(items) > limit else ""
    return f"{', '.join(items[:limit]) or 'none'}{rest}"


# ---- the images: the members the urls choose ----

class _File:
    """One image: its member url, its file name, the name a row has for it (the file name without its extension)
    and what the zip's directory says of its bytes."""

    def __init__(self, zip_url: str, info: ZipInfo) -> None:
        self.url = f"{zip_url}::{info.filename}"
        self.base = info.filename.rpartition("/")[2]
        self.stem = self.base.rpartition(".")[0] or self.base       # 'a.b.tiff' is 'a.b'; 'a' and '.a' stay
        self.bytes, self.stored, self.crc = info.file_size, info.compress_size, info.CRC


def _directory(zip_url: str, io: IO) -> list[ZipInfo]:
    """The zip's files (no folders) from its directory, read by range, or from the staged zip where the server
    takes no ranges."""
    handle: BinaryIO
    try:
        handle = io.open(zip_url)
    except NeedsFetch:
        handle = open(io.fetch(zip_url), "rb")
    try:
        with ZipFile(handle) as zf:
            return [i for i in zf.infolist() if not i.is_dir()]
    except BadZipFile as e:
        raise ValueError(f"{zip_url} is not a zip ({e}); the urls are the images as '<zip url>::<member pattern>' "
                         "and, for a label or to choose the images that have a row, the table (a url ending "
                         ".csv)") from e
    finally:
        handle.close()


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
                             f"`/`), e.g. '<zip url>::*.tiff', or one member's name{holds}")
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


def _page(tif: tifffile.TiffFile, file: _File) -> tifffile.TiffPage:
    """The one page of the single-page 8-bit RGB TIFF that the member is; any other file raises with what it
    holds."""
    page = tif.pages[0]
    pages = len(tif.pages)
    if (pages != 1 or page.axes not in ("YXS", "SYX") or page.samplesperpixel != 3
            or page.dtype != np.uint8 or page.photometric != tifffile.PHOTOMETRIC.RGB):
        raise ValueError(f"{file.url}: a TIFF of {pages} page{'s' if pages != 1 else ''}, the first "
                         f"{page.dtype} {page.axes} {tuple(page.shape)}, photometric {page.photometric.name}; "
                         "this snippet reads single-page 8-bit RGB TIFFs (three samples per pixel) only")
    return page


def _not_tiff(file: _File, e: Exception) -> ValueError:
    return ValueError(f"{file.url}: not a TIFF file ({e}); the urls must choose TIFF images only, so end the "
                      "pattern in the files' extension")


def _header(io: IO, file: _File) -> tuple[Size, float | None]:
    """(height, width) and the pixel size in nm that the resolution tags state (or None) of the member. It is
    staged whole: a deflated member is not read from the middle, and its TIFF directory may lie at its end."""
    path = io.fetch(file.url)
    try:
        with tifffile.TiffFile(path) as tif:
            page = _page(tif, file)
            return (int(page.imagelength), int(page.imagewidth)), _pixel_nm(page)
    except tifffile.TiffFileError as e:
        raise _not_tiff(file, e) from None


def _rows(io: IO, file: _File, r0: int, r1: int) -> np.ndarray:
    """Rows [r0, r1) of the member's image as (3, r1 - r0, width). Of a chunky page kept in strips only the
    strips that hold those rows are decoded; a tiled or planar page is decoded whole."""
    path = io.fetch(file.url)       # staged at the header already: no request
    try:
        with tifffile.TiffFile(path) as tif:
            page = _page(tif, file)
            h, w = int(page.imagelength), int(page.imagewidth)
            rps = min(int(page.rowsperstrip or h), h)
            strips = -(-h // rps)
            out: np.ndarray | None = None
            if page.axes == "YXS" and not page.is_tiled and len(page.dataoffsets) == strips:
                out = np.empty((r1 - r0, w, 3), np.uint8)
                handle = tif.filehandle
                for s in range(r0 // rps, -(-r1 // rps)):
                    handle.seek(page.dataoffsets[s])
                    seg = page.decode(handle.read(page.databytecounts[s]), s, jpegtables=page.jpegtables)[0]
                    top = s * rps
                    if seg is None or seg.size != min(rps, h - top) * w * 3:
                        out = None      # an empty or odd strip: let tifffile read the page its own way
                        break
                    a, b = max(r0, top), min(r1, top + rps, h)
                    out[a - r0:b - r0] = np.asarray(seg).reshape(-1, w, 3)[a - top:b - top]
            if out is None:
                whole = np.asarray(page.asarray())
                if whole.shape != ((3, h, w) if page.axes == "SYX" else (h, w, 3)):
                    raise ValueError(f"{file.url}: the page decodes as {whole.shape} where its header states "
                                     f"{h}x{w} (height x width) of three samples")
                out = (np.moveaxis(whole, 0, 2) if page.axes == "SYX" else whole)[r0:r1]
    except tifffile.TiffFileError as e:
        raise _not_tiff(file, e) from None
    return np.moveaxis(out, 2, 0)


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
            "the one that holds each image's file name without its extension, params.class_column the one that "
            "holds its class")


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


def _row_of(table: _Table, column: int, chosen: set[str]) -> dict[str, int]:
    """The index of each image's row, by the name in the image column. Two rows for one chosen image raise; rows
    of images the urls do not choose are not looked at."""
    row_of: dict[str, int] = {}
    again: dict[str, list[int]] = {}            # a chosen image named by several rows: the lines of all of them
    for k, image in enumerate(table.column(column)):
        if image in row_of and image in chosen:
            again.setdefault(image, [table.lines[row_of[image]]]).append(table.lines[k])
        row_of.setdefault(image, k)
    if again:
        twice = [f"{image!r} (lines {_more([str(n) for n in at], 3)})" for image, at in again.items()]
        raise ValueError(f"column {table.header[column]!r} of {table.url} names {len(again)} of the chosen images "
                         f"more than once: {_more(twice, EXAMPLES)}. An image has one row, and this snippet does "
                         f"not choose between two; {_columns(table)}")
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
                 classes: list[str] | None, nm: float | None) -> None:
        self._io, self._files, self._canvas, self._larger, self._ids = io, files, canvas, larger, ids
        self._nm = nm                                       # what the first image states, and every other must
        self.classes = classes                              # the class names in id order: id = position, from 1
        self.axes: str = "zcyx" if ids is None else "zyx"
        self.shape: tuple[int, ...] = (len(files), 3, *canvas) if ids is None else (len(files), *canvas)
        self.dtype: np.dtype = np.dtype(np.uint8)
        self.voxel_size_nm: dict[str, float] | None = None if nm is None else {"y": nm, "x": nm}
        self.access: str = "plane"      # one file per z plane: any region of it costs the file
        self._sizes: dict[int, Size] = {}                   # the images met so far
        self._last: tuple[tuple[int, int, int], np.ndarray] | None = None   # the last rows built, for the next c

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        rest = tuple(region.get(a, slice(None)) for a in self.axes[1:])     # within one plane: (c,) y, x
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._part(range(len(self._files))[z], rest)     # IndexError when out of range, like numpy
        parts = [self._part(k, rest) for k in range(len(self._files))[z]]
        if not parts:       # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], bool)[rest].shape), self.dtype)
        return np.stack(parts)

    def _part(self, k: int, rest: tuple[int | slice, ...]) -> np.ndarray:
        """Plane k at `rest`: only the canvas rows that y asks for are built."""
        y = rest[-2]
        rows = range(self._canvas[0])
        if isinstance(y, slice):
            want = rows[y]
            lo, hi = (min(want[0], want[-1]), max(want[0], want[-1]) + 1) if len(want) else (0, 0)
            band = self._band(k, lo, hi)
            band = band[..., np.arange(want.start - lo, want.stop - lo, want.step), :] if want.step != 1 else band
        else:
            lo = rows[operator.index(y)]                # IndexError when out of range, like numpy
            band = self._band(k, lo, lo + 1)[..., 0, :]
        if self._ids is None:
            band = band[rest[0]]
        return np.array(band[..., rest[-1]])            # a copy: the band is kept for the next read

    def _band(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Canvas rows [lo, hi) of plane k: image k (or its class id) in the centre of zeros."""
        if self._last is not None and self._last[0] == (k, lo, hi):
            return self._last[1]
        file = self._files[k]
        pixels = self._ids is None
        if k not in self._sizes:
            self._sizes[k], nm = _header(self._io, file)
            if nm != self._nm:
                raise ValueError(f"{file.url}: its resolution tags state a pixel size of {nm} nm where the "
                                 f"array's first image ({self._files[0].url}) states {self._nm} nm; an array has "
                                 "one voxel size, so bind the files of another pixel size in an array of their own")
        (h, w), (H, W) = self._sizes[k], self._canvas
        band = np.zeros((3, hi - lo, W) if pixels else (hi - lo, W), self.dtype)
        if h > H or w > W:
            if self._larger == "error":
                raise ValueError(_too_large(file, (h, w), self._canvas, k))
        else:       # larger: empty leaves the plane 0, in the pictures and in the label alike
            top, left = (H - h) // 2, (W - w) // 2
            a, b = max(lo, top), min(hi, top + h)       # the canvas rows of the band that the image holds
            if a < b:
                band[..., a - lo:b - lo, left:left + w] = (_rows(self._io, file, a - top, b - top) if pixels
                                                           else self._ids[k])
        self._last = ((k, lo, hi), band)
        return band


def _too_large(file: _File, size: Size, canvas: Size, k: int) -> str:
    return (f"{file.url} (plane {k}): the image is {size[0]}x{size[1]} (height x width), larger than params.canvas "
            f"{canvas[0]}x{canvas[1]}. Nothing is cropped: give a canvas that holds it, or params.larger: empty, "
            "which leaves the plane of every such image 0 in the pictures and in the label (the same value on "
            "both)")


def _sizes_offered(io: IO, files: list[_File], first: Size) -> str:
    """What the images offer a canvas: their heights and widths, read from the members' own TIFF directories.
    That takes each member whole, so where the planes hold more than MEASURE_MAX bytes only the largest members
    by bytes are measured, as many as that holds."""
    order = list(range(len(files)))
    total = sum(f.stored for f in files)
    if total > MEASURE_MAX:
        order.sort(key=lambda k: (-files[k].stored, k))
        taken, room = [0], MEASURE_MAX - files[0].stored        # the first image is staged already
        for k in order:
            if k and files[k].stored <= room:
                taken.append(k)
                room -= files[k].stored
        order = sorted(taken)
    sizes = {k: first if k == 0 else _header(io, files[k])[0] for k in order}
    tallest = max(sizes, key=lambda k: sizes[k][0])
    widest = max(sizes, key=lambda k: sizes[k][1])
    heights, widths = sorted(s[0] for s in sizes.values()), sorted(s[1] for s in sizes.values())
    each = [f"{files[k].base} {sizes[k][0]}x{sizes[k][1]}" for k in order]
    rest = [f.stored for k, f in enumerate(files) if k not in sizes]
    which = (f"all {len(files)} images of the array were measured" if not rest else
             f"{len(sizes)} of the array's {len(files)} images were measured, the first and the largest members by "
             f"bytes ({MEASURE_MAX} bytes of members are taken for this); the {len(rest)} others, members of "
             f"{min(rest)} to {max(rest)} bytes, may be larger images")
    return (f"{which} (height x width; each member is taken whole for it, {sum(files[k].stored for k in order)} "
            f"bytes): heights {heights[0]} to {heights[-1]} (median {heights[len(heights) // 2]}), widths "
            f"{widths[0]} to {widths[-1]} (median {widths[len(widths) // 2]}); the tallest is "
            f"{files[tallest].base} ({sizes[tallest][0]}x{sizes[tallest][1]}), the widest {files[widest].base} "
            f"({sizes[widest][0]}x{sizes[widest][1]}); the smallest canvas that holds every measured image is "
            f"[{heights[-1]}, {widths[-1]}]. In plane order: {_more(each, OFFER_MAX)}")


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
        table = _read_table(io.fetch(tables[0]), tables[0])
        column = _column(table, p.get("image_column"), "image_column", "each image's file name without its extension")
        stems = Counter(f.stem for f in files)
        row_of = _row_of(table, column, set(stems))
        twice = [s for s, n in stems.items() if n > 1 and s in row_of]
        if twice:
            raise ValueError(f"{len(twice)} names are those of several chosen members (in different folders or "
                             "zips, or with different extensions), so a row does not say which it means: "
                             f"{_more(sorted(twice), EXAMPLES)}")
        missing = [f for f in files if f.stem not in row_of]
        if len(missing) == len(files):
            raise ValueError(f"none of the {len(files)} chosen members has a row: a row is found by the member's "
                             f"file name without folders and without its extension (the first is "
                             f"{files[0].stem!r}, of {files[0].base!r}); {_columns(table)}")
        if missing and p.get("no_row") is None:
            raise ValueError(f"{len(missing)} of the {len(files)} chosen members have no row in the table "
                             f"({_more([f.base for f in missing], EXAMPLES)}; {len(files) - len(missing)} have "
                             f"one), and params.no_row says what becomes of them (got {p.get('no_row')!r}): "
                             "'leave_out' leaves them out of the array, 'zero' keeps their planes, which a label "
                             "leaves 0 (an image without a class). Give the pictures and their label the same "
                             "urls, image_column and no_row")
        if p.get("no_row") == "leave_out":
            files = [f for f in files if f.stem in row_of]
        if label:
            class_column = _column(table, p.get("class_column"), "class_column", "each image's class")
            used = [row_of[f.stem] for f in files if f.stem in row_of]
            row_ids, classes = _class_ids(table, class_column, p.get("classes"), used)
            ids = [row_ids[row_of[f.stem]] if f.stem in row_of else 0 for f in files]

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

    first, nm = _header(io, files[0])       # one member: the kind of file, and its pixel size
    if canvas is None:
        raise ValueError(f"params.canvas is needed, [height, width] of every plane: the images differ in size and "
                         f"an array has one shape. {_sizes_offered(io, files, first)}. An image sits unchanged in "
                         "the centre of its plane with 0 around it; params.larger says what becomes of one larger "
                         "than the canvas ('error' raises when its plane is read, 'empty' leaves its plane 0)")
    if larger == "error" and (first[0] > canvas[0] or first[1] > canvas[1]):
        raise ValueError(_too_large(files[0], first, (canvas[0], canvas[1]), 0))
    array = _Planes(io, files, (canvas[0], canvas[1]), larger, None if ids is None else np.array(ids, np.uint8),
                    classes, nm)
    array._sizes[0] = first
    return array
