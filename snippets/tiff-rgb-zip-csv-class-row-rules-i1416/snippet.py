"""Single-page 8-bit RGB TIFFs that are members of a zip, one image per z plane on a canvas the binding gives
(zcyx uint8), and the class a CSV table gives each image as a label on the same planes (zyx uint8), where the table
names an image by another name than its file's: the binding gives the rules that build a row's name from a
member's name.

Such a dataset is a zip of pictures and, beside it, a table with one row per image whose first column is an alias
the raters saw, not a file name (Zenodo 24694835: `EXP stage.zip` with 111 deflated
`EXP stage/<folder>/EXP_path<P>_passage4_<D><NN>.tif`, and `IR<k>_checklist.csv` with `image_name` =
`Culture<A|B>_day<D>_<NN>` and ten columns of graded answers). One snippet reads both arrays, so that they have
the same planes by the same rule:

- the planes are the members the urls choose (`<zip url>::<glob>`), sorted by member name;
- with a table, `params.row_rules` is an ordered list of `{member: <regex>, row: <template>}`: a member's row is
  the one named by the template of the first rule whose regex matches the member's whole name. A row that members
  reach by different rules is the member's of the earliest rule; the others, like a member that no rule matches
  or whose name the table does not hold, have no row, and are left out or kept unlabelled as `params.no_row` says;
- every plane is `params.canvas` [height, width], the image unchanged in its centre and 0 around it;
- with `params.class_column` the array is the label: the 1-based position in `params.classes` of the image's
  class on the pixels the image occupies, 0 on the fill around it. An entry of `classes` is one value of the
  column or a list of values that are one class (`[Partial, partial]`).

A member's height and width are in its own TIFF header, and a deflated member cannot be read from the middle, so
no open reads them all. Open reads the zip's directory, the table and the first image; plane k costs member k,
one request, when it is read.
"""
import csv
import re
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

NAME = "tiff-rgb-zip-csv-class-row-rules-i1416"
GLOB_CHARS = "*?["
OFFER_MAX = 40              # folders, columns or values listed in an error
SHOWN = 12                  # a column with at most this many distinct values is listed with all of them
EXAMPLES = 8                # member names or rows named in an error
MAX_CLASSES = 255           # ids are uint8, and 0 is the fill
MAX_RULES = 64
MAX_TABLE = 1 << 28         # bytes of a table this snippet reads whole
CANVASES = ([64, 64], [128, 128], [256, 256], [512, 512], [1024, 1024], [2048, 2048])   # offered without a canvas
UNIT_NM = {2: 25_400_000.0, 3: 10_000_000.0}    # TIFF ResolutionUnit: inch, centimetre
NO_ROW = ("leave_out", "zero")
LARGER = ("error", "empty")
RULES_ARE = ("params.row_rules is an ordered list of {member: <regex>, row: <template>}: a member's row is the one "
             "whose cell in image_column equals the template of the first rule whose regex matches the member's "
             "whole name in the zip, folders included (re.fullmatch, so a file in any folder is '.*/<file name "
             "regex>'), with {1}, {2} or {name} in the template standing for the regex's groups, e.g. {member: "
             "'.*/EXP_path1_passage4_(\\d)(\\d\\d)\\.tif', row: 'CultureA_day{1}_{2}'}; the rule that takes a row "
             "by the file's own name is {member: '(?:.*/)?([^/]+)', row: '{1}'}")

Size = tuple[int, int]      # (height, width)


def _more(items: list[str], limit: int) -> str:
    """`items` joined, cut at `limit` with the number left out."""
    rest = f" and {len(items) - limit} more" if len(items) > limit else ""
    return f"{', '.join(items[:limit]) or 'none'}{rest}"


# ---- the images: the members the urls choose ----

class _File:
    """One image: its member url, its name in the zip (what a rule reads) and its size in bytes."""

    def __init__(self, zip_url: str, info: ZipInfo) -> None:
        self.url = f"{zip_url}::{info.filename}"
        self.member = info.filename
        self.bytes = info.file_size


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


def _header(io: IO, file: _File, within: Size | None) -> tuple[Size, float | None, np.ndarray | None]:
    """(height, width), the pixel size in nm that the resolution tags state (or None) and, where the image is no
    larger than `within`, the samples as (3, Y, X), of the single-page 8-bit RGB TIFF that the member is. The
    member is staged whole: it is one plane, and a deflated member is not read from the middle."""
    path = io.fetch(file.url)
    try:
        with tifffile.TiffFile(path) as tif:
            page = tif.pages[0]
            pages = len(tif.pages)
            if (pages != 1 or page.axes not in ("YXS", "SYX") or page.samplesperpixel != 3
                    or page.dtype != np.uint8 or page.photometric != tifffile.PHOTOMETRIC.RGB):
                raise ValueError(f"{file.url}: a TIFF of {pages} page{'s' if pages != 1 else ''}, the first "
                                 f"{page.dtype} {page.axes} {tuple(page.shape)}, photometric "
                                 f"{page.photometric.name}; this snippet reads single-page 8-bit RGB TIFFs (three "
                                 "samples per pixel) only")
            size = (int(page.imagelength), int(page.imagewidth))
            nm = _pixel_nm(page)
            pixels = within is not None and size[0] <= within[0] and size[1] <= within[1]
            a = page.asarray() if pixels else None      # an image larger than the canvas is not decoded
            planar = page.axes == "SYX"
    except tifffile.TiffFileError as e:
        raise ValueError(f"{file.url}: not a TIFF file ({e}); the urls must choose TIFF images only, so end the "
                         "pattern in the files' extension") from None
    if a is None:
        return size, nm, None
    a = np.asarray(a)
    if a.shape != ((3, *size) if planar else (*size, 3)):
        raise ValueError(f"{file.url}: the page decodes as {a.shape} where its header states {size[0]}x{size[1]} "
                         "(height x width) of three samples")
    return size, nm, np.ascontiguousarray(a if planar else np.moveaxis(a, 2, 0))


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
            "the one that holds each image's name, as params.row_rules build it from the member's; "
            "params.class_column the one that holds its class")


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
    """The index of each image's row, by the name in the image column. Two rows for one image raise."""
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
    """Each row's class id, the 1-based position in `classes` of the entry that holds the row's value in the class
    column (0 for a row whose value is not named and whose image is no plane), and the class names in id order,
    an entry's first value. An entry is one value or a list of values that are one class. Refused: a list that is
    no such list of distinct values, and one that leaves out a value a plane's row (`used`) holds."""
    name = table.header[column]
    values = table.column(column)
    held = [values[r] for r in used]
    holds = (f"column {name!r} holds {len(set(held))} distinct values on the {len(held)} rows of this array's "
             f"images, each with its rows: {_counts(held)}")

    def text(c: object) -> str | None:
        return str(c).strip() if isinstance(c, (str, int)) and not isinstance(c, bool) else None

    entries = [[text(v) for v in c] if isinstance(c, (list, tuple)) else [text(c)]
               for c in (classes if isinstance(classes, (list, tuple)) else [None])]
    flat = [v for entry in entries for v in entry]
    if (not entries or [] in entries or None in flat or "" in flat or len(set(flat)) != len(flat)
            or len(entries) > MAX_CLASSES):
        raise ValueError(f"params.classes is needed, the values of column {name!r} in class id order (id = "
                         f"position, from 1; at most {MAX_CLASSES} entries, each a value as the column writes it "
                         "or a list of values that are one class, e.g. [No, Mild, [Partial, partial], Yes]; no "
                         f"value twice; got {classes!r}); {holds}. Name every one of these, in the order the "
                         "record lists its classes; values are compared as written, capitals included")
    position = {v: k + 1 for k, entry in enumerate(entries) for v in entry}
    counts = Counter(held)
    unnamed = [f"{v!r} (x{counts[v]})" for v in sorted(counts) if v not in position]
    if unnamed:
        raise ValueError(f"params.classes {classes!r} leaves out {len(unnamed)} of the values of the class "
                         f"column: {_more(unnamed, OFFER_MAX)}. A row whose value is not a class has no id, and "
                         f"nothing is left 0 for it; {holds}. Name every one of these (values are compared as "
                         "written, capitals included; two spellings of one class are one entry, a list)")
    return [position.get(v, 0) for v in values], [str(entry[0]) for entry in entries]


# ---- the rules: the row a member's name stands for ----

class _Rule:
    """One of params.row_rules: the regex a member's whole name must match, and the template of its row's name as
    literal pieces and the regex's groups between them."""

    def __init__(self, number: int, regex: re.Pattern, template: str, pieces: list[str | int]) -> None:
        self.number, self.regex, self.template, self._pieces = number, regex, template, pieces

    def row(self, member: str) -> str | None:
        """The name of `member`'s row by this rule, or None where the regex does not match the whole name."""
        m = self.regex.fullmatch(member)
        if m is None:
            return None
        out: list[str] = []
        for k, piece in enumerate(self._pieces):
            if k % 2 == 0:
                out.append(str(piece))
            elif m.group(piece) is None:
                raise ValueError(f"params.row_rules: rule {self.number} ({self.regex.pattern!r} -> "
                                 f"{self.template!r}) matches {member!r} without its group {piece!r}, which the "
                                 "template needs; a group of the template must take part in every match")
            else:
                out.append(m.group(piece))
        return "".join(out)


def _rules(value: object, files: list[_File], names: list[str]) -> list[_Rule]:
    """params.row_rules as rules, in their order. Refused, with what members and rows look like: anything but a
    list of {member, row} with a regex that compiles and a template that names only the regex's groups."""
    step = max(1, (len(files) - 1) // 2)
    offer = (f"{RULES_ARE}. The {len(files)} chosen members are e.g. "
             f"{', '.join(repr(f.member) for f in files[::step][:3])}; the image column holds e.g. "
             f"{', '.join(repr(n) for n in names[::max(1, (len(names) - 1) // 2)][:3])}")
    if not isinstance(value, list) or not value or len(value) > MAX_RULES:
        raise ValueError(f"params.row_rules is needed with a table, a list of 1 to {MAX_RULES} rules (got "
                         f"{value!r}): {offer}")
    rules: list[_Rule] = []
    for number, rule in enumerate(value, 1):
        if (not isinstance(rule, dict) or set(rule) != {"member", "row"}
                or not all(isinstance(rule[k], str) and rule[k] for k in ("member", "row"))):
            raise ValueError(f"params.row_rules: rule {number} must be {{member: <regex>, row: <template>}}, two "
                             f"texts, got {rule!r}: {offer}")
        try:
            regex = re.compile(rule["member"])
        except re.error as e:
            raise ValueError(f"params.row_rules: rule {number}'s member {rule['member']!r} is not a regular "
                             f"expression ({e}): {offer}") from None
        pieces: list[str | int] = re.split(r"\{([^{}]*)\}", rule["row"])
        for k, piece in enumerate(pieces):
            if k % 2 == 0 and ("{" in piece or "}" in piece):
                raise ValueError(f"params.row_rules: rule {number}'s row {rule['row']!r} has a brace that is not "
                                 f"part of a {{group}}: {offer}")
            if k % 2 == 1:
                group = int(piece) if piece.isascii() and piece.isdigit() else piece
                known = 1 <= group <= regex.groups if isinstance(group, int) else group in regex.groupindex
                if not known:
                    raise ValueError(f"params.row_rules: rule {number}'s row {rule['row']!r} names the group "
                                     f"{{{piece}}}, and its member {rule['member']!r} has {regex.groups} groups"
                                     f"{' (' + ', '.join(regex.groupindex) + ')' if regex.groupindex else ''}, "
                                     f"numbered from 1: {offer}")
                pieces[k] = group
        rules.append(_Rule(number, regex, rule["row"], pieces))
    return rules


NO_RULE = "no rule matches their name"
NOT_HELD = "their rule names a row that the image column does not hold"
TAKEN = "their row is another member's by an earlier rule"


def _assign(files: list[_File], rules: list[_Rule],
            row_of: dict[str, int]) -> tuple[dict[int, int], dict[int, tuple[str, str]]]:
    """The row of each file that has one (file index -> row index) and, for each of the others, why it has none
    (one of the three reasons above, and the rule and row it is about). A file's rule is the first that matches
    its member name; a row that files reach by different rules is the file's of the earliest rule, and one that
    two files reach by the same rule raises."""
    rows: dict[int, int] = {}
    why: dict[int, tuple[str, str]] = {}
    reach: dict[str, list[tuple[int, int]]] = {}        # row name -> (rule number, file index) of those that reach it
    for k, file in enumerate(files):
        for rule in rules:
            name = rule.row(file.member)
            if name is None:
                continue
            if name in row_of:
                reach.setdefault(name, []).append((rule.number, k))
            else:
                why[k] = (NOT_HELD, f" (rule {rule.number}: {name!r})")
            break
        else:
            why[k] = (NO_RULE, "")
    for name, reached in reach.items():
        reached.sort()
        (number, k), rest = reached[0], reached[1:]
        if rest and rest[0][0] == number:
            same = [files[j].member for n, j in reached if n == number]
            raise ValueError(f"params.row_rules: rule {number} ({rules[number - 1].regex.pattern!r} -> "
                             f"{rules[number - 1].template!r}) gives the row {name!r} to {len(same)} chosen "
                             f"members: {_more([repr(m) for m in same], EXAMPLES)}. A row is one image's: put a "
                             "rule that matches only the member that is meant before this one (a row goes to the "
                             "member of the earliest rule), or narrow the regex or the urls so that the others "
                             "are not reached")
        rows[k] = row_of[name]
        for n, j in rest:
            why[j] = (TAKEN, f" (rule {n}: {name!r}, the row of {files[k].member!r} by rule {number})")
    return rows, why


def _reasons(files: list[_File], why: dict[int, tuple[str, str]]) -> str:
    """The members without a row, by what kept them from one, with examples of each."""
    kinds: dict[str, list[int]] = {}
    for k in sorted(why):
        kinds.setdefault(why[k][0], []).append(k)
    return "; ".join(f"{len(ks)} because {kind}: {_more([repr(files[k].member) + why[k][1] for k in ks], EXAMPLES)}"
                     for kind, ks in kinds.items())


# ---- the arrays ----

class _Planes:
    """One plane per image, the image in the centre of the canvas. Without `ids` the pictures, zcyx uint8; with
    them the class of each image on the pixels it occupies, zyx uint8."""

    def __init__(self, io: IO, files: list[_File], canvas: Size, larger: str, ids: np.ndarray | None,
                 classes: list[str] | None, rows: list[str | None] | None, nm: float | None) -> None:
        self._io, self._files, self._canvas, self._larger, self._ids = io, files, canvas, larger, ids
        self._nm = nm                                       # what the first image states, and every other must
        self.classes = classes                              # the class names in id order: id = position, from 1
        self.members: list[str] = [f.member for f in files]     # plane k is this member of its zip
        self.rows = rows                                    # plane k's name in the table (None: it has no row)
        self.axes: str = "zcyx" if ids is None else "zyx"
        self._plane_shape = (3, *canvas) if ids is None else canvas
        self.shape: tuple[int, ...] = (len(files), *self._plane_shape)
        self.dtype: np.dtype = np.dtype(np.uint8)
        self.voxel_size_nm: dict[str, float] | None = None if nm is None else {"y": nm, "x": nm}
        self.access: str = "plane"      # one file per z plane: any region of it costs the file
        self._sizes: dict[int, Size] = {}                   # the images met so far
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
        if pixels or k not in self._sizes:
            self._sizes[k], nm, img = _header(self._io, file, self._canvas if pixels else None)
            if nm != self._nm:
                raise ValueError(f"{file.url}: its resolution tags state a pixel size of {nm} nm where the "
                                 f"array's first image ({self._files[0].url}) states {self._nm} nm; an array has "
                                 "one voxel size, so bind the files of another pixel size in an array of their own")
        (h, w), (H, W) = self._sizes[k], self._canvas
        plane = np.zeros(self._plane_shape, self.dtype)
        if h > H or w > W:
            if self._larger == "error":
                raise ValueError(_too_large(file, (h, w), self._canvas, k))
        else:       # larger: empty leaves the plane 0, in the pictures and in the label alike
            y, x = (H - h) // 2, (W - w) // 2
            plane[..., y:y + h, x:x + w] = img if pixels else self._ids[k]
        self._last = (k, plane)
        return plane


def _too_large(file: _File, size: Size, canvas: Size, k: int) -> str:
    return (f"{file.url} (plane {k}): the image is {size[0]}x{size[1]} (height x width), larger than params.canvas "
            f"{canvas[0]}x{canvas[1]}. Nothing is cropped: give a canvas that holds it, or params.larger: empty, "
            "which leaves the plane of every such image 0 in the pictures and in the label (the same value on "
            "both)")


def _sizes_offered(files: list[_File], first: Size) -> str:
    """What the images offer a canvas, without reading them: the zip's directory states each member's size in
    bytes, and for files laid out as the first (if that one is uncompressed: three bytes a pixel and the bytes of
    its header and tags) that is a number of pixels."""
    sizes = np.array([f.bytes for f in files], dtype=np.int64)
    largest = files[int(sizes.argmax())]
    stated = (f"the first image ({files[0].member}) is {first[0]}x{first[1]} (height x width) in {files[0].bytes} "
              f"bytes; the {len(files)} images are {int(sizes.min())} to {int(sizes.max())} bytes (median "
              f"{int(np.median(sizes))}; the largest is {largest.member})")
    overhead = files[0].bytes - 3 * first[0] * first[1]
    if not 0 <= overhead <= 65536:      # the first file is compressed, or carries more than tags beside its pixels
        return stated + ". The first is not an uncompressed image with a short header, so bytes say little of pixels"
    if int(sizes.max()) - int(sizes.min()) < 3 * min(first):    # less than a row or a column of the first image
        return (f"{stated}. The first is uncompressed (3 bytes a pixel and {overhead} bytes of header and tags), "
                "and the images differ in bytes by less than one row or column of it, so they hold its number of "
                f"pixels if they are laid out alike, and [{first[0]}, {first[1]}] holds each that has its shape; "
                "heights and widths are in each file's own header, read when its plane is read")
    pixels = np.maximum(sizes - overhead, 0) // 3
    over = [f"{int((pixels > c[0] * c[1]).sum())} hold more than {c}" for c in CANVASES]
    points = ", ".join(f"{name} {int(v)} (a square of {int(v ** 0.5)})" for name, v in
                       zip(("median", "90%", "99%", "largest"), [*np.percentile(pixels, [50, 90, 99]), pixels.max()]))
    return (f"{stated}. If every file is laid out as the first (uncompressed, 3 bytes a pixel and about {overhead} "
            f"bytes of header and tags), their pixel counts are: {points}; and of the canvases {CANVASES} an image "
            f"with more pixels than the canvas cannot fit: {', '.join(over)}. A long narrow image of fewer pixels "
            "may not fit either: heights and widths are in each file's own header, read when its plane is read")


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
    larger = p.get("larger", LARGER[0])
    if larger not in LARGER:
        raise ValueError(f"params.larger must be one of {list(LARGER)} (default {LARGER[0]!r}), got {larger!r}")
    canvas = p.get("canvas")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(
            isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    label = p.get("class_column") is not None or p.get("classes") is not None
    if not tables and (label or any(p.get(k) is not None for k in ("image_column", "row_rules", "no_row"))):
        raise ValueError("params.image_column, row_rules, class_column, classes and no_row are about the table, "
                         f"and the urls name none (a url ending .csv), got {list(src.urls)}")
    if p.get("no_row") is not None and p["no_row"] not in NO_ROW:
        raise ValueError(f"params.no_row must be one of {list(NO_ROW)}, got {p['no_row']!r}")
    files = _files(images, io)

    ids: list[int] | None = None
    classes: list[str] | None = None
    names: list[str | None] | None = None
    if tables:
        table = _read_table(io.fetch(tables[0]), tables[0])
        image_column = _column(table, p.get("image_column"), "image_column", "each image's name")
        row_of = _rows(table, image_column)
        rows, why = _assign(files, _rules(p.get("row_rules"), files, list(row_of)), row_of)
        if not rows:
            raise ValueError(f"none of the {len(files)} chosen members has a row: {_reasons(files, why)}. "
                             f"{RULES_ARE}; {_columns(table)}")
        if why and p.get("no_row") is None:
            raise ValueError(f"{len(why)} of the {len(files)} chosen members have no row in the table: "
                             f"{_reasons(files, why)}. params.no_row says what becomes of them (got "
                             f"{p.get('no_row')!r}): 'leave_out' leaves them out of the array, 'zero' keeps their "
                             "planes, which a label leaves 0 (an image without a class). Give the pictures and "
                             "their label the same image_column, row_rules and no_row, and tables that name the "
                             "same images")
        if p.get("no_row") == "leave_out":
            kept = [k for k in range(len(files)) if k in rows]
            files, rows = [files[k] for k in kept], {i: rows[k] for i, k in enumerate(kept)}
        names = [table.rows[rows[k]][image_column] if k in rows else None for k in range(len(files))]
        if label:
            class_column = _column(table, p.get("class_column"), "class_column", "each image's class")
            row_ids, classes = _class_ids(table, class_column, p.get("classes"), sorted(rows.values()))
            ids = [row_ids[rows[k]] if k in rows else 0 for k in range(len(files))]

    first, nm, _ = _header(io, files[0], None)      # one member: the kind of file, and its pixel size
    if canvas is None:
        raise ValueError(f"params.canvas is needed, [height, width] of every plane: images may differ in size and "
                         f"an array has one shape. {_sizes_offered(files, first)}. An image sits unchanged in the "
                         "centre of its plane with 0 around it; params.larger says what becomes of one larger than "
                         "the canvas ('error' raises when its plane is read, 'empty' leaves its plane 0)")
    if larger == "error" and (first[0] > canvas[0] or first[1] > canvas[1]):
        raise ValueError(_too_large(files[0], first, (canvas[0], canvas[1]), 0))
    array = _Planes(io, files, (canvas[0], canvas[1]), larger, None if ids is None else np.array(ids, np.uint8),
                    classes, names, nm)
    array._sizes[0] = first
    return array
