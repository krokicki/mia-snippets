"""One point table for a whole set of pictures in a zip: a delimited text file (semicolons, commas or tabs) with one
point per row, the picture the point is on named by the key of that picture's file name, drawn as a label with one
picture per z plane.

The url is the table. `params.images` names the zip(s) that hold the pictures, `params.glob` picks the pictures
inside and `params.key` takes a key from each picture's base name: the three are what the picture array's binding
gives `tiff-png-rgb-zip-canvas-glob-i418` (colour) or `tiff-png-zip-canvas-glob-i393` (grey) as urls, glob and key,
and the planes are ordered and sized exactly as those readers order and size theirs, so plane k of this label lies
on plane k of that array. A row belongs to the picture whose key (or file name) its image column holds.

A point marks one pixel: its value is the row's whole number in `params.value_column` (a cell number, a class), or,
without it, the point's 1-based number among its picture's rows. Every other pixel is 0. Only a picture's header is
read (its height and width), never its pixels: 29 bytes of a PNG, a TIFF member whole. `open_array` reads the table,
the zip's directory and those headers; `read` draws the points of the region it is asked for.
"""
import csv
import math
import re
import struct
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile, ZipInfo

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")     # classic and BigTIFF, either byte order
PNG_HEAD = 29               # a PNG's signature (8 bytes) and its IHDR chunk up to the interlace byte
DTYPE = np.dtype("uint32")  # of every array: a point's number or its value
SNIFFED = ("\t", ";", ",")  # the separators a header line is searched for, in this order of preference
SHOWN = 40                  # how many names, columns or folders an error lists of a longer set
REACH = 1                   # pixels: how far past an edge `outside: clip` moves a point back from
Key = tuple[str, ...]
Rows = list[tuple[int, list[str]]]      # (line number in the file, fields) per row


def _some(items: list, limit: int = SHOWN) -> str:
    """A list as an error shows it: whole, or its first `limit` entries and how many there are."""
    return f"{items}" if len(items) <= limit else f"{items[:limit]} and {len(items) - limit} more"


def _bytes(io: IO, url: str) -> bytes:
    try:
        fh: BinaryIO = io.open(url)
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        fh = io.fetch(url).open("rb")
    with fh:
        return fh.read()


# ---------------------------------------------------------------------------------------------------------------
# the table

def _table(io: IO, url: str, delimiter: str | None) -> tuple[list[str], Rows, str]:
    """The table's columns, its rows and its separator. The first line that is not blank names the columns. The
    separator is `delimiter`, or else the one of tab, `;` and `,` that this line holds most often."""
    data = _bytes(io, url)
    if b"\0" in data[:4096] or data[:4] in (PNG[:4], b"PK\x03\x04", b"\xd0\xcf\x11\xe0") + TIFF:
        raise ValueError(f"{url}: binary data (first bytes {data[:8]!r}), not a text table; the url of this label is "
                         "the delimited text file with one point per row, the zip of the pictures goes in "
                         "params.images, and a workbook is not read")
    lines = data.decode("utf-8-sig", errors="replace").splitlines()
    head = next((n for n, line in enumerate(lines) if line.strip()), None)
    if head is None:
        raise ValueError(f"{url}: the table is empty, without the header line that names its columns")
    if delimiter is None:
        counts = [lines[head].count(s) for s in SNIFFED]
        if not max(counts):
            raise ValueError(f"{url}: the header line holds no tab, ';' or ',', so its separator cannot be told: "
                             f"{lines[head][:300]!r}. params.delimiter names the separator (one character, or 'tab')")
        delimiter = SNIFFED[counts.index(max(counts))]
    reader = csv.reader(lines[head:], delimiter=delimiter)
    columns = [c.strip() for c in next(reader)]
    rows = [(n, [f.strip() for f in fields]) for n, fields in enumerate(reader, head + 2)
            if any(f.strip() for f in fields)]
    return columns, rows, delimiter


def _cell(fields: list[str], i: int) -> str:
    return fields[i] if i < len(fields) else ""


def _number(text: str, sep: str) -> float:
    """A cell as a number, nan when it is none. A decimal comma is read where the comma is not the separator."""
    try:
        return float(text)
    except ValueError:
        try:
            return float(text.replace(",", ".")) if sep != "," and text.count(",") == 1 else math.nan
        except ValueError:
            return math.nan


def _holds(rows: Rows, i: int, sep: str) -> str:
    """What a column holds, as an error says it: whole numbers or numbers with their range, or text values."""
    cells = [_cell(f, i) for _, f in rows]
    numbers = [_number(c, sep) for c in cells]
    distinct = len(set(cells))
    if cells and all(math.isfinite(v) for v in numbers):
        kind = "whole numbers" if all(v == math.floor(v) for v in numbers) else "numbers"
        return f"{kind} {min(numbers):g}..{max(numbers):g} ({distinct} different)"
    first = list(dict.fromkeys(cells))[:3]
    return f"text, {distinct} different, e.g. {', '.join(repr(c[:60]) for c in first)}" if cells else "no rows"


def _offer(columns: list[str], rows: Rows, sep: str) -> str:
    """The table's columns and what each holds: the choices for the column params."""
    shown = [f"{c!r}: {_holds(rows, i, sep)}" for i, c in enumerate(columns[:SHOWN])]
    more = f"; and {len(columns) - SHOWN} more columns" if len(columns) > SHOWN else ""
    return (f"the table has {len(rows)} rows, separated by {sep!r}, and {len(columns)} columns: "
            + "; ".join(shown) + more)


def _column(columns: list[str], want: str | None, param: str, role: str, url: str, offer: str) -> int:
    """The index of the column named `want`: as written, or else the one column that differs only in case."""
    if want is None:
        raise ValueError(f"{url}: params.{param} is needed, the name of the column that holds {role}; {offer}")
    hits = [i for i, c in enumerate(columns) if c == want] or [i for i, c in enumerate(columns)
                                                              if c.lower() == want.lower()]
    if len(hits) != 1:
        raise ValueError(f"{url}: the table has {len(hits)} columns named {want!r} (params.{param}, the column "
                         f"that holds {role}); {offer}")
    return hits[0]


# ---------------------------------------------------------------------------------------------------------------
# the pictures

class _Picture:
    """One picture of the set: its member, its key and, once measured, its height and width."""

    def __init__(self, zf: ZipFile, info: ZipInfo, url: str, key: Key):
        self.zf, self.info, self.url, self.key = zf, info, url, key
        self.name = f"{url}::{info.filename}"
        self.base = info.filename.rpartition("/")[2]
        self.stem = self.base.rpartition(".")[0] or self.base
        self.size = (0, 0)

    def measure(self) -> None:
        """(height, width) from the file's header. A PNG's is its first 29 bytes; a TIFF's tags may follow its
        pixels, so a TIFF member is read whole. No pixel is decoded."""
        with self.zf.open(self.info) as member:         # raises for an encrypted member
            head = member.read(PNG_HEAD)
        if head[:8] == PNG:
            if len(head) < PNG_HEAD or head[12:16] != b"IHDR":
                raise ValueError(f"{self.name}: a PNG without an IHDR chunk")
            self.size = (int.from_bytes(head[20:24], "big"), int.from_bytes(head[16:20], "big"))
        elif head[:4] in TIFF:
            try:
                with tifffile.TiffFile(BytesIO(self.zf.read(self.info))) as tif:
                    series = tif.series[0] if len(tif.series) else None
                    sizes = dict(zip(series.axes, series.shape)) if series is not None else {}
                    plain = all(n == 1 or a in "YXS" for a, n in sizes.items())
                    if len(tif.series) != 1 or "Y" not in sizes or "X" not in sizes or not plain:
                        found = [f"{s.axes!r} {tuple(s.shape)}" for s in tif.series[:8]]
                        raise ValueError(f"{self.name}: a TIFF of {len(tif.series)} series {found}; a picture is "
                                         "one series of one plane, with axes YX or YXS (SYX)")
                    self.size = (int(sizes["Y"]), int(sizes["X"]))
            except (tifffile.TiffFileError, struct.error) as e:
                raise ValueError(f"{self.name} starts like a TIFF but cannot be read as one: {e}") from e
        else:
            raise ValueError(f"{self.name} is neither a PNG nor a TIFF: its first bytes are {head[:8]!r}; "
                             "params.glob picks the pictures the points are on")


def _natural(key: Key) -> list[list[tuple[int, int | str]]]:
    """Sort key under which digit runs compare as numbers (image 9 before image 10), and before any other text."""
    return [[(0, int(t)) if t.isdigit() else (1, t) for t in re.split(r"(\d+)", part) if t] for part in key]


def _folders(infos: list[ZipInfo]) -> str:
    """What a zip holds, as file counts by folder and extension: an error's reader chooses a glob from it."""
    counts: dict[str, dict[str, int]] = {}
    for info in infos:
        folder, _, base = info.filename.rpartition("/")
        ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
        by_ext = counts.setdefault(folder + "/" if folder else "(top level)", {})
        by_ext[ext] = by_ext.get(ext, 0) + 1
    lines = [f"{folder!r}: " + ", ".join(f"{n} {ext}" for ext, n in sorted(by_ext.items()))
             for folder, by_ext in sorted(counts.items())]
    more = [f"... ({len(lines)} folders in all)"] if len(lines) > SHOWN else []
    return f"it holds {len(infos)} files: " + "; ".join(lines[:SHOWN] + more)


def _pictures(io: IO, images: list[str], glob: str | None, key: str | None) -> list[_Picture]:
    """The pictures the binding names, in plane order: by key, digit runs as numbers, as
    tiff-png-rgb-zip-canvas-glob-i418 and tiff-png-zip-canvas-glob-i393 order theirs."""
    rx = None
    if key is not None:
        try:
            rx = re.compile(key)
        except re.error as e:
            raise ValueError(f"params.key {key!r} is not a regular expression: {e}") from None
        if not rx.groups:
            raise ValueError(f"params.key {key!r} has no capture group; a picture's key is what its groups capture")
    for url in images:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: an entry of params.images names the zip that holds the pictures (at most one "
                             "'::'); the pattern for the pictures inside it goes in params.glob")
    urls = [u for url in images for u in io.expand(url)]    # an outer `<zip>::<glob>` over several inner zips
    if not urls:
        raise ValueError(f"params.images {images} name no zip")
    if len(set(urls)) != len(urls):
        raise ValueError("params.images (after glob expansion) name the same zip twice")
    by_key: dict[Key, _Picture] = {}
    for url in urls:
        try:
            try:
                zf = ZipFile(io.open(url))      # a plain URL or a stored member of an outer zip: read by range
            except NeedsFetch:                  # a deflated member of an outer zip, a server without Range
                zf = ZipFile(open(io.fetch(url), "rb"))
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}); an entry of params.images names the zip that holds the "
                             "pictures, and params.glob the pictures inside it") from e
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if glob is None:
            raise ValueError("params.glob is needed: a member name pattern such as 'set/Images/*.png' that picks "
                             f"the pictures of {url} the points are on, as the picture array's binding has it; "
                             f"{_folders(infos)}")
        matched = sorted((i for i in infos if fnmatchcase(i.filename, glob)), key=lambda i: i.filename)
        if not matched:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; {_folders(infos)}")
        for info in matched:
            base = info.filename.rpartition("/")[2]
            if rx is None:
                k: Key = (base.rpartition(".")[0] or base,)
            else:
                m = rx.fullmatch(base)
                if m is None:
                    bases = sorted({i.filename.rpartition("/")[2] for i in matched})
                    raise ValueError(f"params.key {key!r} does not match the base name {base!r} of {url}::"
                                     f"{info.filename}; it is matched against the whole base name of every "
                                     f"picture, extension included. The base names params.glob matches: "
                                     f"{_some(bases)}")
                k = tuple(g or "" for g in m.groups())
            picture = _Picture(zf, info, url, k)
            if k in by_key:
                raise ValueError(f"{by_key[k].name} and {picture.name} have the same key {k}; "
                                 + ("params.key must tell the pictures of one array apart" if rx is not None else
                                    "without params.key the key is the base name without its extension"))
            by_key[k] = picture
    pictures = [by_key[k] for k in sorted(by_key, key=_natural)]
    # every header, in the order the pictures lie in their zip: a range-read zip is then read front to back
    for picture in sorted(pictures, key=lambda p: (urls.index(p.url), p.info.header_offset)):
        picture.measure()
    return pictures


def _owners(names: list[str], pictures: list[_Picture], url: str, column: str) -> dict[str, int]:
    """Which plane each image name of the table is: the picture with that key (a key of one capture group, or the
    default key), or else the one with that file name, or else the one with that file name without its extension.
    A name of no picture maps to nothing (a binding may bind a part of the set)."""
    by_key: dict[str, list[int]] = {}
    by_base: dict[str, list[int]] = {}
    by_stem: dict[str, list[int]] = {}
    for k, p in enumerate(pictures):
        if len(p.key) == 1:
            by_key.setdefault(p.key[0], []).append(k)
        by_base.setdefault(p.base, []).append(k)
        by_stem.setdefault(p.stem, []).append(k)
    out: dict[str, int] = {}
    for name in names:
        hits = by_key.get(name) or by_base.get(name) or by_stem.get(name) or []
        if len(hits) > 1:
            raise ValueError(f"{url}: the column {column!r} names {name!r}, and {len(hits)} of the pictures have "
                             f"that file name: {[pictures[k].name for k in hits[:4]]}; give params.key a pattern "
                             "whose one capture group is the name the table uses")
        if hits:
            out[name] = hits[0]
    return out


# ---------------------------------------------------------------------------------------------------------------
# the label

class _Points:
    """One picture per z plane (zyx): each point of the table marks one pixel of its picture's plane."""

    axes = "zyx"                # z is the picture, also when there is only one
    access = "plane"            # one picture per plane; a region is drawn from the table held in memory
    voxel_size_nm = None        # the table states no pixel size
    dtype = DTYPE

    def __init__(self, io: IO, table: str, p: dict):
        columns, rows, sep = _table(io, table, p["delimiter"])
        offer = _offer(columns, rows, sep)
        i_name = _column(columns, p["image_column"], "image_column", "the name of the picture a point is on",
                         table, offer)
        i_x = _column(columns, p["x_column"], "x_column", "a point's x, in pixels from the picture's left edge",
                      table, offer)
        i_y = _column(columns, p["y_column"], "y_column", "a point's y, in pixels down from the picture's top "
                      "edge", table, offer)
        i_value = None if p["value_column"] is None else _column(
            columns, p["value_column"], "value_column", "the whole number a point is drawn as", table, offer)
        pictures = _pictures(io, p["images"], p["glob"], p["key"])
        height, width = max(q.size[0] for q in pictures), max(q.size[1] for q in pictures)
        if p["canvas"] is not None:
            if p["canvas"][0] < height or p["canvas"][1] < width:
                large = next(q for q in pictures if q.size[0] > p["canvas"][0] or q.size[1] > p["canvas"][1])
                raise ValueError(f"params.canvas {p['canvas']} (height, width) does not hold the largest picture: "
                                 f"the pictures measure up to {height}x{width}, e.g. {large.name} is "
                                 f"{large.size[0]}x{large.size[1]}. Leave canvas out and the largest height and "
                                 "width are taken, as the picture readers do without it")
            height, width = p["canvas"]
        self.shape = (len(pictures), height, width)

        names = list(dict.fromkeys(_cell(f, i_name) for _, f in rows))
        owner = _owners(names, pictures, table, columns[i_name])
        if not owner:
            keyed = "the key params.key captures" if p["key"] is not None else "its base name without the extension"
            raise ValueError(
                f"{table}: none of the {len(names)} values of the column {columns[i_name]!r} names a picture: the "
                f"table has {_some(names, 3)} and the pictures have the keys "
                f"{_some([''.join(q.key) for q in pictures], 3)} and the file names "
                f"{_some([q.base for q in pictures], 3)}. A row is its picture's when the column holds the "
                f"picture's key ({keyed}), its file name, or its file name without the extension: give params.key "
                "a pattern whose one capture group is the part of the file name the table uses, e.g. "
                "'(.+)_CELLMASK\\.\\w+' for a table that says 'a_s01' of the file 'a_s01_CELLMASK.png' (and give "
                "the picture array the same key, so that both are in one order)")
        per: list[Rows] = [[] for _ in pictures]
        for n, f in rows:
            k = owner.get(_cell(f, i_name))
            if k is not None:
                per[k].append((n, f))
        bare = [q.name for q, rs in zip(pictures, per) if not rs]
        if bare and p["no_rows"] != "empty":
            raise ValueError(f"{len(bare)} of the {len(pictures)} pictures have no row in {table}: {_some(bare, 8)}; "
                             f"the column {columns[i_name]!r} has {len(names)} names, e.g. {_some(names, 6)}. "
                             "Narrow params.glob to the pictures that have rows (and bind the same ones as the "
                             "picture array), or set params.no_rows to 'empty' when a picture without rows is a "
                             "picture without points (its plane is then all 0)")

        origin, nearest, clip = p["origin"], p["rounding"] == "round", p["outside"] == "clip"
        self._points: list[tuple[np.ndarray, np.ndarray]] = []      # per plane: pixels (n, 2) as (row, column), values
        outside: list[str] = []
        n_outside = n_far = n_points = 0
        x_all: list[float] = []
        y_all: list[float] = []
        for q, rs in zip(pictures, per):
            xy = np.array([[_number(_cell(f, i_x), sep), _number(_cell(f, i_y), sep)] for _, f in rs]).reshape(-1, 2)
            bad = np.flatnonzero(~np.isfinite(xy).all(axis=1))
            if len(bad):
                n, f = rs[int(bad[0])]
                raise ValueError(f"{table}: line {n} is {f[:12]}, without numbers in the columns {columns[i_x]!r} "
                                 f"and {columns[i_y]!r}; {offer}")
            values = np.arange(1, len(rs) + 1, dtype=np.int64)
            if i_value is not None:
                numbers = np.array([_number(_cell(f, i_value), sep) for _, f in rs])
                whole = np.isfinite(numbers) & (numbers == np.floor(numbers)) & (numbers >= 1) \
                    & (numbers <= np.iinfo(DTYPE).max)
                if not whole.all():
                    n, f = rs[int(np.flatnonzero(~whole)[0])]
                    raise ValueError(f"{table}: line {n} has {_cell(f, i_value)!r} in the column "
                                     f"{columns[i_value]!r} (params.value_column); a point is drawn as a whole "
                                     "number from 1 (0 is 'no point here'), so the column must hold one in every "
                                     f"row; {offer}")
                values = numbers.astype(np.int64)
            x_all += xy[:, 0].tolist()
            y_all += xy[:, 1].tolist()
            at = xy[:, ::-1] - origin                                   # (y, x) from the first pixel
            rc = np.floor(at + 0.5 if nearest else at).astype(np.int64)
            h, w = q.size
            last = np.array([h - 1, w - 1])
            beyond = np.maximum(np.maximum(-rc, rc - last), 0).max(axis=1) if len(rc) else np.zeros(0, np.int64)
            out = np.flatnonzero(beyond > 0)
            n_outside, n_points = n_outside + len(out), n_points + len(rs)
            n_far += int((beyond > REACH).sum())
            if len(out) and len(outside) < 3:
                j = int(out[np.argmax(beyond[out])])
                outside.append(f"line {rs[j][0]} at x {xy[j, 0]:g}, y {xy[j, 1]:g} on {q.base} of {w} x {h}")
            if clip:
                rc = np.clip(rc, 0, last)
            rc = rc + np.array([(height - h) // 2, (width - w) // 2])   # the picture sits in the centre of its plane
            # two points in one pixel: the later row stays, whatever order an assignment would take them in
            _, first = np.unique((rc[:, 0] * width + rc[:, 1])[::-1], return_index=True)
            keep = np.sort(len(rc) - 1 - first)
            self._points.append((rc[keep], values[keep].astype(DTYPE)))
        if n_outside and (not clip or n_far):
            spans = (f"In the rows of these pictures x runs {min(x_all):g}..{max(x_all):g} and y "
                     f"{min(y_all):g}..{max(y_all):g}, and a point is at pixel (row, column) = "
                     f"({p['rounding']}(y - {origin}), {p['rounding']}(x - {origin}))")
            if clip:
                raise ValueError(f"{table}: {n_far} of the {n_points} points lie more than {REACH} pixel past an "
                                 f"edge of their picture (x by y), e.g. {'; '.join(outside)}. params.outside: clip "
                                 f"moves a point back by at most {REACH} pixel; a table farther out is not in the "
                                 f"pictures' pixels. {spans}")
            raise ValueError(f"{table}: {n_outside} of the {n_points} points lie outside their picture (x by y), "
                             f"{n_far} of them by more than {REACH} pixel, e.g. {'; '.join(outside)}. {spans}. "
                             "params.origin: 1 is for a table that counts pixels from 1 (its smallest x and y are "
                             "then 1 and its largest the width and the height); params.outside: clip draws a "
                             f"point that lies at most {REACH} pixel past an edge on the edge pixel beside it, for "
                             "a table whose objects may be centred just off the picture; x_column and y_column "
                             "exchanged, or a table measured on another grid, show as many points far outside")

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"region names axes {unknown}; this array's axes are {self.axes!r}")
        # each axis as the indices it takes: an int gives a 0-d array (IndexError when out of range, like numpy)
        z, y, x = (np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape))
        planes, rows, cols = z.ravel(), y.ravel(), x.ravel()
        out = np.zeros((planes.size, rows.size, cols.size), DTYPE)
        if rows.size and cols.size:
            r0, r1, c0, c1 = int(rows.min()), int(rows.max()), int(cols.min()), int(cols.max())
            for i, k in enumerate(planes.tolist()):
                rc, values = self._points[k]
                inside = (rc[:, 0] >= r0) & (rc[:, 0] <= r1) & (rc[:, 1] >= c0) & (rc[:, 1] <= c1)
                if inside.any():        # only the box the region spans is drawn
                    box = np.zeros((r1 - r0 + 1, c1 - c0 + 1), DTYPE)
                    box[rc[inside, 0] - r0, rc[inside, 1] - c0] = values[inside]
                    out[i] = box[np.ix_(rows - r0, cols - c0)]
        return out.reshape(z.shape + y.shape + x.shape)


def _text(p: dict, key: str, what: str) -> str | None:
    value = p.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"params.{key} must be {what}, got {value!r}")
    return value.strip()


def _choice(p: dict, key: str, choices: tuple, meaning: str) -> object:
    value = p.get(key)
    if value is None:
        return choices[0]
    if isinstance(value, bool) or value not in choices:
        raise ValueError(f"params.{key} must be one of {list(choices)} (default {choices[0]!r}), got {value!r}: "
                         f"{meaning}")
    return value


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    images, canvas, delimiter = p.get("images"), p.get("canvas"), p.get("delimiter")
    if not isinstance(images, list) or not images or not all(isinstance(u, str) and u for u in images):
        raise ValueError("params.images is needed: the list of the url(s) of the zip(s) that hold the pictures the "
                         "table's points are on, as the picture array's binding has them under urls (the url of "
                         f"this label is the table), got {images!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(
            isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "without it the largest height and the largest width among the pictures are taken")
    if delimiter is not None:
        if not isinstance(delimiter, str) or (delimiter != "tab" and len(delimiter) != 1):
            raise ValueError(f"params.delimiter must be the one character that separates the fields, or 'tab', got "
                             f"{delimiter!r}; without it the header line's most frequent of tab, ';' and ',' is "
                             "taken")
        delimiter = "\t" if delimiter == "tab" else delimiter
    params = {
        "images": images, "canvas": canvas, "delimiter": delimiter,
        "glob": _text(p, "glob", "a member name pattern such as 'set/Images/*.png'"),
        "key": _text(p, "key", "a regular expression with a capture group"),
        "image_column": _text(p, "image_column", "the name of a column"),
        "x_column": _text(p, "x_column", "the name of a column"),
        "y_column": _text(p, "y_column", "the name of a column"),
        "value_column": _text(p, "value_column", "the name of a column"),
        "origin": _choice(p, "origin", (0, 1), "the x and the y the table gives the picture's first (upper left) "
                          "pixel, 1 for a table that counts pixels from 1"),
        "rounding": _choice(p, "rounding", ("floor", "round"), "floor when pixel j covers the coordinates j to "
                            "j + 1, round when a whole coordinate is the centre of a pixel"),
        "outside": _choice(p, "outside", ("error", "clip"), f"a point outside its picture raises, or, with clip, "
                           f"one at most {REACH} pixel past an edge is drawn on the edge pixel"),
        "no_rows": _choice(p, "no_rows", ("error", "empty"), "a picture without a row raises, or is a plane "
                           "without points"),
    }
    tables = [u for url in src.urls for u in io.expand(url)]
    if len(tables) != 1:
        raise ValueError(f"the urls of this label must be the one point table of the picture set, got {len(tables)}: "
                         f"{_some(tables, 4)}; the zip of the pictures goes in params.images, and a second table "
                         "is a second label")
    return _Points(io, tables[0], params)
