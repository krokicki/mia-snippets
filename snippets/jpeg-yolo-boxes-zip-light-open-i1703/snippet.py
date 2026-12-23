"""A YOLO detection set in one zip on a host that counts requests: 8-bit JPEG images of one shape, one per z
plane, or the YOLO box tables that belong to them, opened without touching the images.

A YOLO box table is a text file with one row per box, `class x_center y_center width height`, the four numbers
as fractions of its image's width and height. It belongs to the image with the same file name stem
(`group0/labels/a.txt` to `group0/images/a.jpg`) and becomes a label plane on that image's grid, every box filled:
by its 1-based row number (`boxes: instance`) or by its class id + 1 (`boxes: semantic`).

The one url names the zip. `params.images` and `params.tables` are patterns over its member names, given to
every array. `open_array` reads the zip's directory, every matched table (small files that lie together: a few
long range reads of the blocks that hold them, never a block that holds none) and ONE image, the first, as one
zip member. That image's header gives the shape and the number of components of every plane. No other image is
touched at open: a host that answers a burst of requests with errors (Kaggle's download endpoint) sees a handful.

Every row of every table is checked at open against that one shape, and what does not fit the params is
reported in one error that says what the files hold and which number to set:

- a row whose width or height is 0 (`zero_area_rows`) and a box that lies wholly outside the image
  (`outside_rows`) cover no pixel: they are left out and the other rows keep their row numbers.
- a box that reaches past the edge of the image is clipped to it; `overhang` is how many pixels the furthest
  reaches.

`read` of an image plane fetches that image as one zip member (one request of the image's size), checks its header
against the shape of the first and decodes it; an image of another shape raises there. `read` of a box plane
paints the rows read at open and fetches nothing.
"""
import math
import re
import zlib
from collections import Counter
from fnmatch import fnmatchcase
from io import RawIOBase
from typing import BinaryIO, NamedTuple
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
BOX_PARAMS = ("classes", "zero_area_rows", "outside_rows", "overhang")     # those of an array of boxes only
SHOWN = 12              # files, folders, rows or ids listed in an error before it is cut
SAID = 80               # characters shown of a member that is not what its name says
ID_MAX = 65535          # the boxes are uint16
STEP = 0.01             # pixels: the most a table's rounding may move an edge onto a pixel boundary is half of it
EDGE = 1e-6             # pixels: what floating point arithmetic may move a number that is written in full
ROUNDED = 12            # decimals: a number with more is a double written in full, not one rounded to so many
BLOCK = 1 << 20         # io.open keeps a remote file in blocks of this size, a request for each run a read lacks
LONG = 32 * BLOCK       # the longest single read of the tables: it is held in memory once
LOCAL = 30              # bytes of a zip member's local header before its name
SLACK = 64              # bytes allowed for a local header's extra field beyond the directory's
NUMBER = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
UNTURNED = (None, 0, 1)         # Exif orientations that turn nothing: no tag, 0 (not a defined value) and 1
OTHERS = ("jpeg-yolo-boxes-zip-not-tables-i1300 reads the header of every image at open, which is the price of "
          "knowing them all")

Row = tuple[int, float, float, float, float]        # class id, x_center, y_center, width, height (fractions)
Table = tuple[list[Row], int | None]                # rows, decimals (None: numbers written in full)


class _Other(Exception):
    """A member is not what its name says; the message is how it starts."""


class _Header(NamedTuple):
    ny: int
    nx: int
    samples: int                # 1 (grey) or 3
    orientation: int | None     # Exif Orientation, None without the tag


def _open_zip(url: str, io: IO) -> tuple[BinaryIO, list[ZipInfo], bool]:
    """(the zip at `url` as a file, its members from its directory, whether the file is read by range). Read by
    range when it can be, else staged whole: a server without Range. Only the directory is read here: the end
    of the file, in the blocks `io` keeps."""
    try:
        try:
            fh = io.open(url)
            with ZipFile(fh) as zf:             # closing a ZipFile leaves a file it was given open
                return fh, zf.infolist(), isinstance(fh, RawIOBase)
        except NeedsFetch:      # raised by the open or by the first read
            fh = open(io.fetch(url), "rb")
            with ZipFile(fh) as zf:
                return fh, zf.infolist(), False
    except BadZipFile:
        raise ValueError(f"{url} is not a zip file; the url names the zip that holds the images and their box "
                         "tables, and params.images and params.tables the members inside it") from None


def _unpack(blob: bytes, info: ZipInfo, name: str) -> bytes | None:
    """A member's bytes from `blob`, which starts at its local header: inflated, its length and CRC checked
    against the directory's. None when `blob` ends before the member's data does."""
    if len(blob) < LOCAL:
        return None
    if blob[:4] != b"PK\x03\x04":
        raise ValueError(f"{name}: no local header where the zip's directory says the member starts")
    start = LOCAL + int.from_bytes(blob[26:28], "little") + int.from_bytes(blob[28:30], "little")
    if start + info.compress_size > len(blob):
        return None
    data = blob[start:start + info.compress_size]
    if info.flag_bits & 1:
        raise ValueError(f"{name}: the member is encrypted")
    if info.compress_type == ZIP_DEFLATED:
        try:
            data = zlib.decompressobj(-15).decompress(data, info.file_size + 1)
        except zlib.error as error:
            raise ValueError(f"{name}: the member does not inflate ({error})") from None
    elif info.compress_type != ZIP_STORED:
        raise ValueError(f"{name}: zip compression method {info.compress_type}; this snippet reads stored and "
                         "deflated members")
    if len(data) != info.file_size or zlib.crc32(data) != info.CRC:
        raise ValueError(f"{name}: the member's bytes do not have the length and CRC of the zip's directory")
    return data


def _guess(info: ZipInfo) -> int:
    """Where a member's data ends at the latest, its local header being as the directory describes it or up to
    SLACK longer."""
    return info.header_offset + LOCAL + len(info.filename.encode()) + len(info.extra) + SLACK + info.compress_size


def _member(fh: BinaryIO, info: ZipInfo, name: str) -> bytes:
    """One member's bytes, by two reads of the zip: its local header, then exactly what that header says."""
    fh.seek(info.header_offset)
    head = fh.read(LOCAL)
    if len(head) < LOCAL or head[:4] != b"PK\x03\x04":
        raise ValueError(f"{name}: no local header where the zip's directory says the member starts")
    more = int.from_bytes(head[26:28], "little") + int.from_bytes(head[28:30], "little") + info.compress_size
    data = _unpack(head + fh.read(more), info, name)
    if data is None:
        raise ValueError(f"{name}: the zip ends before the member does")
    return data


def _members(fh: BinaryIO, infos: list[ZipInfo], url: str) -> list[bytes]:
    """The bytes of each member of `infos`, in their order, for many small members that lie together: the zip is
    read in long reads of runs of adjacent blocks, each run once, and only blocks that hold a part of one of the
    members. `io` answers a long read with a few large requests where member-by-member reads would be one request
    per block, one after the other."""
    size = fh.seek(0, 2)
    spans = [(info.header_offset, min(size, _guess(info))) for info in infos]
    blocks = sorted({b for lo, hi in spans for b in range(lo // BLOCK, max(hi - 1, lo) // BLOCK + 1)})
    runs: list[list[int]] = []
    for block in blocks:
        if runs and block == runs[-1][-1] + 1 and len(runs[-1]) < LONG // BLOCK:
            runs[-1].append(block)
        else:
            runs.append([block])
    out: list[bytes | None] = [None] * len(infos)
    order = sorted(range(len(infos)), key=lambda i: spans[i])
    at = 0
    for run in runs:
        lo, hi = run[0] * BLOCK, min(size, (run[-1] + 1) * BLOCK)
        fh.seek(lo)
        held = fh.read(hi - lo)
        while at < len(order) and spans[order[at]][0] < hi:
            i = order[at]
            if spans[i][1] <= hi:       # else it crosses into the next run: read by itself below
                out[i] = _unpack(held[spans[i][0] - lo:spans[i][1] - lo], infos[i], f"{url}::{infos[i].filename}")
            at += 1
    return [_member(fh, info, f"{url}::{info.filename}") if data is None else data for info, data in zip(infos, out)]


def _stem(name: str) -> str:
    """A member's file name without its folder and extension: what a box table shares with its image."""
    base = name.rpartition("/")[2]
    stem, dot, _ = base.rpartition(".")
    return stem if dot and stem else base


def _cut(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _offers(names: list[str]) -> str:
    """What the zip holds, as patterns a binding can use: one per folder and extension, with its file count."""
    count: Counter[str] = Counter()
    for name in names:
        folder, slash, base = name.rpartition("/")
        ext = base.rpartition(".")[2] if "." in base[1:] else ""
        count[f"{folder}{slash}*" + (f".{ext}" if ext else "")] += 1
    return _cut([f"'{pattern}' ({n})" for pattern, n in sorted(count.items())])


def _match(names: list[str], pattern: object, param: str, what: str, url: str) -> list[str]:
    """The members `pattern` matches, sorted. A missing pattern and one that matches nothing raise, naming what
    the zip holds."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"params.{param} is required: an fnmatch pattern over the zip's member names for {what}. "
                         f"{url} holds: {_offers(names)}")
    found = sorted(n for n in names if fnmatchcase(n, pattern))
    if not found:
        raise ValueError(f"params.{param} {pattern!r} matches no member of {url}, which holds: {_offers(names)}")
    return found


def _pair(images: list[str], members: list[str], params: dict, names: list[str], url: str) -> list[str]:
    """The box table of each image, in the images' order, found by file name stem. Every image must have exactly
    one table and every table an image, so a file that went missing is not passed over."""
    said = (f"params.images {params.get('images')!r} matches {len(images)} member(s) and params.tables "
            f"{params.get('tables')!r} {len(members)}; {url} holds: {_offers(names)}")
    if both := sorted(set(images) & set(members)):
        raise ValueError(f"params.images and params.tables both match {_cut(both)}; an image is not a box table. "
                         f"{said}")
    by_stem: dict[str, str] = {}
    for name in members:
        if by_stem.setdefault(_stem(name), name) != name:
            raise ValueError(f"{name} and {by_stem[_stem(name)]} are two box tables of one file name stem; a "
                             f"table finds its image by that stem, so it must be the only one. {said}")
    stems = Counter(_stem(name) for name in images)
    if twice := [name for name in images if stems[_stem(name)] > 1]:
        raise ValueError(f"several images have one file name stem, so a box table cannot find its image by it: "
                         f"{_cut(twice)}. {said}")
    if bare := [name for name in images if _stem(name) not in by_stem]:
        raise ValueError(f"{len(bare)} image(s) have no box table of their file name stem among params.tables: "
                         f"{_cut(bare)}. Every image needs one (an empty table for an image without boxes). {said}")
    if lone := [name for name in members if _stem(name) not in stems]:
        raise ValueError(f"{len(lone)} box table(s) have no image of their file name stem among params.images: "
                         f"{_cut(lone)}. {said}")
    return [by_stem[_stem(name)] for name in images]


def _said(data: bytes) -> str:
    """How a member that is not what its name says starts: its first line, cut, with nothing unprintable."""
    lines = data[:4 * SAID].decode("utf-8", "replace").split("\n")
    line = next((" ".join(ln.split()) for ln in lines if ln.strip()), "")
    return "".join(c if c.isprintable() else "?" for c in line[:SAID])


def _rows(data: bytes, name: str) -> Table:
    """The rows of a YOLO box table, in file order ([] for a file without boxes), and how its numbers are
    written: d, the most decimals any of them has, when that is up to ROUNDED (they are rounded to d decimals, one
    with fewer having lost its last zeros), None otherwise (written in full, so exact, as one with an exponent
    is). A row of zero width or height is kept: it has a row number.
    Raises _Other for a member that is no table at all (not text, or text none of whose lines is a row of
    numbers) and ValueError for one that has rows of numbers and is still not a YOLO box table."""
    try:
        text = data.removeprefix(b"\xef\xbb\xbf").decode("utf-8")
    except UnicodeDecodeError:
        raise _Other(_said(data)) from None
    lines = [(n, line, line.split()) for n, line in enumerate(text.splitlines(), 1) if line.split()]
    if lines and not any(all(NUMBER.fullmatch(f) for f in fields) for _, _, fields in lines):
        raise _Other(_said(data))
    rows, decimals = [], set()
    for n, line, fields in lines:
        if len(fields) != 5 or not re.fullmatch(r"\d+", fields[0]) or not all(NUMBER.fullmatch(f) for f in fields):
            raise ValueError(f"{name} line {n}: {line[:SAID]!r} is not a YOLO box row 'class x_center y_center "
                             "width height' (a row with more numbers is a polygon, which this snippet does not "
                             "read). Every line of a table must be a box row")
        xc, yc, w, h = (float(f) for f in fields[1:])
        if not all(math.isfinite(v) for v in (xc, yc, w, h)) or w < 0 or h < 0:
            raise ValueError(f"{name} line {n}: {line[:SAID]!r} is not a box: its numbers must be finite and its "
                             "width and height not negative")
        for f in fields[1:]:
            plain = re.fullmatch(r"[+-]?\d*\.?(\d*)", f)
            decimals.add(len(plain.group(1)) if plain and "." in f else 0 if plain else ROUNDED + 1)
        rows.append((int(fields[0]), xc, yc, w, h))
    if len(rows) > ID_MAX:
        raise ValueError(f"{name}: {len(rows)} boxes exceed uint16 ids")
    return rows, (max(decimals) if decimals and 0 < max(decimals) <= ROUNDED else None)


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


def _frame(data: bytes, name: str) -> _Header:
    """The header of a JPEG, from the segments before its scan; nothing is decoded."""
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError(f"{name}: not a JPEG file: its {len(data)} bytes start {_said(data)!r}. This snippet has "
                         f"no rule for an image member that is not an image; {OTHERS} (its `not_images`)")
    pos, orientation = 2, None
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xFF:                              # a fill byte before the marker
            pos += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:    # markers without a length
            pos += 2
            continue
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        if marker == 0xE1 and data[pos + 4:pos + 10] == b"Exif\x00\x00" and orientation is None:
            orientation = _orientation(data[pos + 10:pos + 2 + length])
        if marker in SOF and pos + 10 <= len(data):
            bits, ny, nx, ns = (data[pos + 4], int.from_bytes(data[pos + 5:pos + 7], "big"),
                                int.from_bytes(data[pos + 7:pos + 9], "big"), data[pos + 9])
            if bits != 8 or ns not in (1, 3) or not (ny and nx):
                raise ValueError(f"{name}: a {bits}-bit JPEG of {ny}x{nx} (Y x X) with {ns} components; this "
                                 "snippet reads 8-bit JPEGs of one (grey) or three components only")
            return _Header(ny, nx, ns, orientation)
        if marker == 0xDA:                              # start of scan: no frame header came before it
            break
        pos += 2 + length
    raise ValueError(f"{name}: a JPEG without a frame header before its scan")


def _edges(row: Row, ny: int, nx: int, decimals: int | None) -> tuple[int, int, int, int]:
    """(x0, y0, x1, y1): the pixels a row's box covers on an image of ny x nx, x1 and y1 exclusive, not clipped. A
    box covers every pixel it touches: its edges, in pixels, are moved outwards to pixel boundaries, an edge
    within the table's rounding of a boundary being on it (up to STEP / 2: a coarser rounding moves no edge
    further than that)."""
    _, xc, yc, w, h = row
    eps = 0.0 if decimals is None else 0.75 * 10.0 ** -decimals     # an edge is centre -+ size / 2: 1.5 roundings
    tx, ty = min(eps * nx, STEP / 2) + EDGE, min(eps * ny, STEP / 2) + EDGE
    return (math.floor((xc - w / 2) * nx + tx), math.floor((yc - h / 2) * ny + ty),
            math.ceil((xc + w / 2) * nx - tx), math.ceil((yc + h / 2) * ny - ty))


def _ids(tables: list[tuple[str, list[Row]]]) -> str:
    """The class ids the tables use, with their row counts and (for ids in few tables) the tables: what `classes`
    has to name."""
    rows: Counter[int] = Counter()
    where: dict[int, list[str]] = {}
    for name, table in tables:
        for cls in sorted({row[0] for row in table}):
            where.setdefault(cls, []).append(name)
        rows.update(row[0] for row in table)
    return "; ".join(f"id {cls}: {rows[cls]} row(s) in {len(where[cls])} table(s)"
                     + (f" ({_cut(where[cls])})" if len(where[cls]) <= 3 else "")
                     for cls in sorted(rows)) or "none (every table is empty)"


def _boxes(tables: list[tuple[str, Table]], yx: tuple[int, int], params: dict,
           problems: list[str]) -> list[np.ndarray]:
    """The boxes of each plane's table (member name, its rows) as rows of (x0, y0, x1, y1, row number, class id),
    in pixels of an image of `yx` and clipped to it; rows that cover no pixel are not among them. Every row is
    checked against params.classes, zero_area_rows, outside_rows and overhang, and what does not fit is added to
    `problems`."""
    (ny, nx), classes, total = yx, params.get("classes"), sum(len(rows) for _, (rows, _) in tables)
    used = max((row[0] for _, (rows, _) in tables for row in rows), default=-1)
    if classes is None or used >= len(classes):
        problems.append(f"params.classes must name every class id of the tables, in id order, the first is id 0 "
                        f"(the tables hold ids only); got {classes!r}. The tables use "
                        f"{_ids([(name, rows) for name, (rows, _) in tables])}")
    out: list[np.ndarray] = []
    flat: list[str] = []
    outside: list[str] = []
    empty: list[str] = []
    past: list[tuple[int, str]] = []
    for name, (rows, decimals) in tables:
        kept = []
        for i, row in enumerate(rows, 1):
            if row[3] == 0 or row[4] == 0:      # a box without area
                flat.append(f"{name} box {i} (class {row[0]}, x_center {row[1]}, y_center {row[2]}, width "
                            f"{row[3]}, height {row[4]})")
                continue
            x0, y0, x1, y1 = _edges(row, ny, nx, decimals)
            at = f"{name} box {i} (class {row[0]}): x {x0}..{x1}, y {y0}..{y1}"
            if x0 >= x1 or y0 >= y1:
                empty.append(at)
            elif x1 <= 0 or y1 <= 0 or x0 >= nx or y0 >= ny:
                outside.append(at)
            else:
                if (over := max(-x0, -y0, x1 - nx, y1 - ny)) > 0:
                    past.append((over, at))
                kept.append((max(x0, 0), max(y0, 0), min(x1, nx), min(y1, ny), i, row[0]))
        out.append(np.array(kept, np.int32).reshape(-1, 6))
    image = f"an image {nx} wide and {ny} high"
    leaves = "covers no pixel of its image and is left out, the other rows keeping their row numbers"
    if len(flat) != (params.get("zero_area_rows") or 0):
        problems.append(f"params.zero_area_rows is {params.get('zero_area_rows')!r}, but the {len(tables)} tables "
                        f"hold {len(flat)} row(s) with a width or a height of 0, among {total} rows"
                        + (f": {_cut(flat)}" if flat else "") + f". Such a row is a box without area: it {leaves}. "
                        f"Set params.zero_area_rows to {len(flat)} to say so" + ("" if flat else " (or drop it)"))
    if len(outside) != (params.get("outside_rows") or 0):
        problems.append(f"params.outside_rows is {params.get('outside_rows')!r}, but {len(outside)} of the {total} "
                        f"rows are boxes that lie wholly outside {image}"
                        + (f": {_cut(outside)}" if outside else "") + f". Such a box {leaves}. Set "
                        f"params.outside_rows to {len(outside)} to say so" + ("" if outside else " (or drop it)"))
    furthest = max((over for over, _ in past), default=0)
    if furthest != (params.get("overhang") or 0):
        by = Counter(over for over, _ in past)
        problems.append(f"params.overhang is {params.get('overhang')!r}, but {len(past)} of the {total} rows are "
                        f"boxes that reach past the edge of {image}"
                        + (f"; boxes by pixels past the edge: {_cut([f'{o} px: {n}' for o, n in sorted(by.items())])}"
                           f"; from the furthest: {_cut([at for _, at in sorted(past, reverse=True)])}"
                           if past else "")
                        + f". Such a box is clipped to its image. Set params.overhang to {furthest}, how far the "
                        "furthest reaches, to say so" + ("" if past else " (or drop it)"))
    if empty:
        problems.append(f"{len(empty)} row(s) have a width and a height but both edges lie within the table's "
                        f"rounding of one pixel boundary of {image}, so they cover no pixel: {_cut(empty)}. This "
                        "snippet has no rule for such a box")
    return out


def _paint(yx: tuple[int, int], boxes: np.ndarray, instance: bool) -> np.ndarray:
    """One table's boxes on its image's (Y, X) grid, filled largest first, so the smaller of two overlapping
    boxes is on top (file order breaks ties). instance: 1-based row number in the file; semantic: class id + 1.
    0 is background."""
    out = np.zeros(yx, np.uint16)
    area = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
    for x0, y0, x1, y1, row, cls in boxes[np.lexsort((boxes[:, 4], -area))].tolist():
        out[y0:y1, x0:x1] = row if instance else cls + 1
    return out


def _image(io: IO, fh: BinaryIO, remote: bool, url: str, info: ZipInfo, boxed: bool) -> tuple[bytes, _Header]:
    """One image's file and its header: one zip member, from `io` as one request of the member's size (kept in
    its cache, inflated and CRC-checked there) or from the zip on disk. `boxed`: its table has rows."""
    name = f"{url}::{info.filename}"
    data = io.fetch(name).read_bytes() if remote else _member(fh, info, name)
    header = _frame(data, name)
    if boxed and header.orientation not in UNTURNED:
        raise ValueError(f"{name} has boxes and an Exif orientation ({header.orientation}) that turns the stored "
                         "pixels against the picture a viewer shows, so its boxes may be drawn on either. This "
                         "snippet does not turn boxes")
    return data, header


class _Planes:
    """One image per z plane. Images: axes zyx (grey) or zcyx (R, G, B), uint8. Boxes: zyx, uint16."""

    def __init__(self, io: IO, fh: BinaryIO, remote: bool, url: str, images: list[ZipInfo], first: _Header,
                 boxed: list[bool], boxes: list[np.ndarray] | None, mode: str | None) -> None:
        self._io, self._fh, self._remote, self._url, self._images = io, fh, remote, url, images
        self._first, self._boxed, self._boxes, self._mode = first, boxed, boxes, mode
        self._yx = (first.ny, first.nx)
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: its c planes are read in turn
        c = (3,) if boxes is None and first.samples == 3 else ()
        self.axes = "z" + ("c" if c else "") + "yx"
        self.shape = (len(images),) + c + self._yx
        self.dtype = np.dtype("uint8" if boxes is None else "uint16")
        self.access = "plane"           # a y/x region costs its file: an image is decoded whole
        self.voxel_size_nm = None       # a JPEG's density describes print size, and a box table has none

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k)[inner] for k in range(len(self._images))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self.shape[1:], bool)[inner].shape,
                                                            self.dtype)
        return self._plane(range(len(self._images))[z])[inner].copy()   # IndexError when out of range, like numpy

    def image(self, k: int) -> tuple[bytes, _Header]:
        """Image k's file and its header, which must be the array's: the shape and components of the first."""
        info, want = self._images[k], self._first
        name = f"{self._url}::{info.filename}"
        data, header = _image(self._io, self._fh, self._remote, self._url, info, self._boxed[k])
        if (header.ny, header.nx, header.samples) != (want.ny, want.nx, want.samples):
            raise ValueError(
                f"{name} is {header.ny}x{header.nx} (Y x X) with {header.samples} component(s), but the array's "
                f"planes are {want.ny}x{want.nx} with {want.samples}: the shape of its first image, "
                f"{self._images[0].filename}, the only one open reads. This snippet reads a set whose images all "
                f"have one shape and checks each when its plane is read; {OTHERS}, and its `canvas` places images "
                "of differing shape on planes of one")
        return data, header

    def _plane(self, k: int) -> np.ndarray:
        """Plane k as (Y, X) or (3, Y, X): its image decoded, or its table's boxes painted."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        if self._boxes is None:
            data, header = self.image(k)
            a = np.asarray(imagecodecs.jpeg_decode(data))
            if a.shape != self._yx + ((3,) if header.samples == 3 else ()) or a.dtype != self.dtype:
                raise ValueError(f"{self._url}::{self._images[k].filename}: decoded as {a.dtype} {a.shape}, its "
                                 f"header says {header.ny}x{header.nx} (Y x X) with {header.samples} component(s)")
            if a.ndim == 3:
                a = np.moveaxis(a, 2, 0)
        else:
            a = _paint(self._yx, self._boxes[k], self._mode == "instance")
        self._last = (k, a)
        return a


def _whole(value: object, least: int) -> bool:
    return type(value) is int and value >= least


def _check(params: dict, urls: list[str]) -> None:
    """Raise unless the params are of the kinds they must be, before anything is read."""
    boxes, classes = params.get("boxes"), params.get("classes")
    if len(urls) != 1 or "::" in urls[0].partition("://")[2]:
        raise ValueError(f"the binding gives one url, the zip that holds the images and their box tables (got "
                         f"{urls}); the member patterns go in params.images and params.tables")
    if boxes is not None and boxes not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (the array is then the boxes; leave it out "
                         f"for the images), got {boxes!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names, got {classes!r}")
    for key in ("zero_area_rows", "outside_rows", "overhang", "count"):
        if params.get(key) is not None and not _whole(params[key], 0):
            raise ValueError(f"params.{key} must be a whole number from 0, got {params[key]!r}")
    if boxes is None and (given := [k for k in BOX_PARAMS if params.get(k) is not None]):
        raise ValueError(f"params.{' and params.'.join(given)} belong to the array of boxes: set params.boxes "
                         f"to one of {BOX_MODES}, or leave them out for the array of images")


def open_array(src: Source, io: IO) -> Array:
    params, url = src.params, src.urls[0] if src.urls else ""
    _check(params, list(src.urls))
    fh, infos, remote = _open_zip(url, io)
    by_name = {info.filename: info for info in infos if not info.filename.endswith("/")}
    names = list(by_name)
    images = _match(names, params.get("images"), "images",
                    "the JPEG images, one per plane, e.g. 'set/images/*.jpg'", url)
    members = _match(names, params.get("tables"), "tables",
                     "the YOLO box tables, one per image and named like it, e.g. 'set/labels/*.txt' (the array "
                     "of images needs them too: its planes are the images that have a table)", url)
    paired = _pair(images, members, params, names, url)

    # every table, and nothing of the images but the first
    tables: list[Table] = []
    strangers: list[tuple[str, str, int]] = []
    for name, data in zip(paired, _members(fh, [by_name[name] for name in paired], url)):
        try:
            tables.append(_rows(data, f"{url}::{name}"))
        except _Other as other:
            strangers.append((name, str(other), len(data)))
    if strangers:
        kinds = Counter((said, size) for _, said, size in strangers)
        start = _cut([f"{n} of {size} bytes start {said!r}" for (said, size), n in kinds.most_common()])
        raise ValueError(f"{url}: {len(strangers)} of the {len(paired)} members that params.tables "
                         f"{params.get('tables')!r} matches are not YOLO box tables: no line of them is a row of "
                         f"numbers. {start}; they are: {_cut([name for name, _, _ in strangers])}. This snippet "
                         f"has no rule for them; {OTHERS} and gives such a table and its image no plane (its "
                         "`not_tables`)")
    boxed = [bool(rows) for rows, _ in tables]
    _, first = _image(io, fh, remote, url, by_name[images[0]], boxed[0])

    problems: list[str] = []
    if params.get("count") is not None and params["count"] != len(images):
        problems.append(f"params.count is {params['count']}, but the array has {len(images)} plane(s): "
                        f"params.images {params.get('images')!r} matches {len(images)} member(s), each with its "
                        f"table among params.tables {params.get('tables')!r}")
    boxes = None
    if params.get("boxes") is not None:
        boxes = _boxes(list(zip(paired, tables)), (first.ny, first.nx), params, problems)
    if problems:
        raise ValueError(f"{url}: {len(problems)} thing(s) about these files do not fit the binding, all found at "
                         f"open (boxes are measured on the {first.ny}x{first.nx} (Y x X) of the first image, "
                         f"{images[0]}, the shape every image must have):\n"
                         + "\n".join(f"({k}) {problem}" for k, problem in enumerate(problems, 1)))
    return _Planes(io, fh, remote, url, [by_name[name] for name in images], first, boxed, boxes,
                   params.get("boxes"))
