"""A YOLO detection set in one zip, some of whose members are not what their names say: 8-bit JPEG images, one
per z plane, or the YOLO box tables that belong to them, for a set in which a `.txt` or a `.jpg` may hold some
other text (an error message saved in place of the file), tables hold rows that cover no pixel, boxes reach past
their image and the images differ in shape.

A YOLO box table is a text file with one row per box, `class x_center y_center width height`, the four numbers
as fractions of ITS image's width and height. It belongs to the image with the same file name stem
(`labels/train/a.txt` to `images/train/a.jpg`) and becomes a label plane on that image's grid, every box filled:
by its 1-based row number (`boxes: instance`) or by its class id + 1 (`boxes: semantic`).

The one url names the zip. `params.images` and `params.tables` are patterns over its member names, given to
every array, the raw as well as its labels. `open_array` reads the zip's directory, every matched table and the
header of every matched image (nothing is decoded), so everything that does not fit is found there, all of it in
one error that says what the files hold and which number to set:

- a member that is not what its name says gets no plane, and neither does the image or the table of its stem:
  a table none of whose lines is a row of numbers (`not_tables`), an image that does not start as a JPEG
  (`not_images`). The numbers say how many there are; the planes are the images that are left, sorted by name.
- a row whose width or height is 0 (`zero_area_rows`) and a box that lies wholly outside its image
  (`outside_rows`) cover no pixel: they are left out and the other rows keep their row numbers.
- a box that reaches past the edge of its image is clipped to it; `overhang` is how many pixels the furthest
  reaches.
- `canvas` places images of differing height and width, and their boxes, at the top left of planes of one shape.

`read` decodes one image per plane (boxes: paints the rows read at open), from the blocks of the zip that hold it.
"""
import math
import re
from collections import Counter
from fnmatch import fnmatchcase
from io import BufferedReader, RawIOBase
from typing import BinaryIO, NamedTuple
from zipfile import BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
BOX_PARAMS = ("classes", "zero_area_rows", "outside_rows", "overhang")     # those of an array of boxes only
SHOWN = 12              # files, folders, rows, shapes or ids listed in an error before it is cut
SAID = 80               # characters shown of a member that is not what its name says
ID_MAX = 65535          # the boxes are uint16
STEP = 0.01             # pixels: the most a table's rounding may move an edge onto a pixel boundary is half of it
EDGE = 1e-6             # pixels: what floating point arithmetic may move a number that is written in full
ROUNDED = 12            # decimals: a number with more is a double written in full, not one rounded to so many
HEAD = 4096             # bytes of an image read for its header before the whole member is
BUFFER = 1 << 16        # the buffer a remote zip is read through: zipfile reads a member in many small pieces
BLOCK = 1 << 20         # io.open keeps a remote file in blocks of this size, a request for each one a read lacks
LONG = 32 * BLOCK       # the longest single read of the read-ahead: it is held in memory once
NUMBER = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
UNTURNED = (None, 0, 1)         # Exif orientations that turn nothing: no tag, 0 (not a defined value) and 1

Row = tuple[int, float, float, float, float]        # class id, x_center, y_center, width, height (fractions)
Table = tuple[list[Row], int | None]                # rows, decimals (None: numbers written in full)
Stranger = tuple[str, str, int]                     # member name, how it starts, its size in bytes


class _Other(Exception):
    """A member is not what its name says; the message is how it starts."""


class _Header(NamedTuple):
    ny: int
    nx: int
    samples: int                # 1 (grey) or 3
    orientation: int | None     # Exif Orientation, None without the tag


def _open_zip(url: str, io: IO) -> tuple[ZipFile, BinaryIO | None]:
    """(the zip at `url`, the buffered file it is read through by range, or None when it is on disk). Read by
    range when it can be, else staged whole: a server without Range."""
    try:
        try:
            fh = io.open(url)
            if not isinstance(fh, RawIOBase):           # a file of this machine: io holds the zip whole
                return ZipFile(fh), None
            fh = BufferedReader(fh, BUFFER)             # one buffer serves a run of small members
            return ZipFile(fh), fh
        except NeedsFetch:      # raised by the open or by the first read
            return ZipFile(io.fetch(url)), None
    except BadZipFile:
        raise ValueError(f"{url} is not a zip file; the url names the zip that holds the images and their box "
                         "tables, and params.images and params.tables the members inside it") from None


def _read_ahead(fh: BinaryIO, needs: list[ZipInfo], lead: int | None) -> None:
    """Read, in long reads, the blocks of the remote zip that the member reads to come will ask for: those that
    hold the local header of each member of `needs` and the first `lead` bytes of its data (None: all of it).
    `io` asks for each missing block of a short read in a request of its own, one after the other, where a long
    read is a few large requests side by side. Only runs of adjacent blocks are read here, so no block is
    fetched that holds nothing of `needs`; `fh` is the file the zip is read through, so it stays in step."""
    size = fh.seek(0, 2)
    blocks: set[int] = set()
    for info in needs:
        data = info.compress_size if lead is None else min(info.compress_size, lead)
        end = min(size, info.header_offset + 30 + len(info.filename.encode()) + len(info.extra) + data)
        blocks.update(range(info.header_offset // BLOCK, max(end - 1, info.header_offset) // BLOCK + 1))
    run: list[int] = []
    for block in sorted(blocks) + [-1]:
        if run and block == run[-1] + 1 and len(run) < LONG // BLOCK:
            run.append(block)
            continue
        if len(run) > 1:        # a block by itself is as well asked for by the member read that needs it
            fh.seek(run[0] * BLOCK)
            fh.read(min(size, (run[-1] + 1) * BLOCK) - run[0] * BLOCK)
        run = [block]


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
                             "read). A member with rows of numbers is taken for a table, and every line of a "
                             "table must be a box row")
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


def _frame(data: bytes, name: str) -> _Header | None:
    """The header of a JPEG, from the segments before its scan; nothing is decoded. None when `data` ends before
    the frame header. Raises _Other for bytes that do not start as a JPEG."""
    if data[:3] != b"\xff\xd8\xff":
        raise _Other(_said(data))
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
            if pos + 2 + length > len(data):
                return None
            orientation = _orientation(data[pos + 10:pos + 2 + length])
        if marker in SOF:
            if pos + 10 > len(data):
                return None
            bits, ny, nx, ns = (data[pos + 4], int.from_bytes(data[pos + 5:pos + 7], "big"),
                                int.from_bytes(data[pos + 7:pos + 9], "big"), data[pos + 9])
            if bits != 8 or ns not in (1, 3) or not (ny and nx):
                raise ValueError(f"{name}: a {bits}-bit JPEG of {ny}x{nx} (Y x X) with {ns} components; this "
                                 "snippet reads 8-bit JPEGs of one (grey) or three components only")
            return _Header(ny, nx, ns, orientation)
        if marker == 0xDA:                              # start of scan: no frame header came before it
            raise ValueError(f"{name}: a JPEG whose scan starts before any frame header")
        pos += 2 + length
    return None


def _head(zf: ZipFile, member: str, name: str) -> _Header:
    """An image's header, from its first HEAD bytes, or from the whole member when the frame header comes later
    than that. Raises _Other for a member that is not a JPEG."""
    with zf.open(member) as f:
        header = _frame(f.read(HEAD), name)
    if header is None:
        header = _frame(zf.read(member), name)
    if header is None:
        raise ValueError(f"{name}: a JPEG without a start-of-frame segment")
    return header


def _strangers(found: list[Stranger]) -> str:
    """Members that are not what their names say, for an error: what they hold, where they lie, which they are."""
    kinds = Counter((said, size) for _, said, size in found)
    folders = Counter(name.rpartition("/")[0] + "/" for name, _, _ in found)
    return (_cut([f"{n} of {size} bytes start {said!r}" for (said, size), n in kinds.most_common()])
            + "; by folder: " + _cut([f"{folder} {n}" for folder, n in sorted(folders.items())])
            + "; they are: " + _cut([name for name, _, _ in found]))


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


def _boxes(planes: list[tuple[str, _Header, Table]], params: dict, problems: list[str]) -> list[np.ndarray]:
    """The boxes of each plane's table (member name, its image's header, its rows) as rows of (x0, y0, x1, y1,
    row number, class id), in pixels and clipped to the image; rows that cover no pixel are not among them. Every
    row is checked against params.classes, zero_area_rows, outside_rows and overhang, and what does not fit is
    added to `problems`."""
    classes, total = params.get("classes"), sum(len(rows) for _, _, (rows, _) in planes)
    used = max((row[0] for _, _, (rows, _) in planes for row in rows), default=-1)
    if classes is None or used >= len(classes):
        problems.append(f"params.classes must name every class id of the tables, in id order, the first is id 0 "
                        f"(the tables hold ids only); got {classes!r}. The tables use "
                        f"{_ids([(name, rows) for name, _, (rows, _) in planes])}")
    out: list[np.ndarray] = []
    flat: list[str] = []
    outside: list[str] = []
    empty: list[str] = []
    past: list[tuple[int, str]] = []
    for name, (ny, nx, _, _), (rows, decimals) in planes:
        kept = []
        for i, row in enumerate(rows, 1):
            if row[3] == 0 or row[4] == 0:      # a box without area
                flat.append(f"{name} box {i} (class {row[0]}, x_center {row[1]}, y_center {row[2]}, width "
                            f"{row[3]}, height {row[4]})")
                continue
            x0, y0, x1, y1 = _edges(row, ny, nx, decimals)
            at = f"{name} box {i} (class {row[0]}): x {x0}..{x1}, y {y0}..{y1} on an image {nx} wide and {ny} high"
            if x0 >= x1 or y0 >= y1:
                empty.append(at)
            elif x1 <= 0 or y1 <= 0 or x0 >= nx or y0 >= ny:
                outside.append(at)
            else:
                if (over := max(-x0, -y0, x1 - nx, y1 - ny)) > 0:
                    past.append((over, at))
                kept.append((max(x0, 0), max(y0, 0), min(x1, nx), min(y1, ny), i, row[0]))
        out.append(np.array(kept, np.int32).reshape(-1, 6))
    leaves = "covers no pixel of its image and is left out, the other rows keeping their row numbers"
    if len(flat) != (params.get("zero_area_rows") or 0):
        problems.append(f"params.zero_area_rows is {params.get('zero_area_rows')!r}, but the tables of the "
                        f"{len(planes)} planes hold {len(flat)} row(s) with a width or a height of 0, among "
                        f"{total} rows" + (f": {_cut(flat)}" if flat else "") + f". Such a row is a box without "
                        f"area: it {leaves}. Set params.zero_area_rows to {len(flat)} to say so"
                        + ("" if flat else " (or drop it)"))
    if len(outside) != (params.get("outside_rows") or 0):
        problems.append(f"params.outside_rows is {params.get('outside_rows')!r}, but {len(outside)} of the {total} "
                        "rows are boxes that lie wholly outside their image"
                        + (f": {_cut(outside)}" if outside else "") + f". Such a box {leaves}. Set "
                        f"params.outside_rows to {len(outside)} to say so" + ("" if outside else " (or drop it)"))
    furthest = max((over for over, _ in past), default=0)
    if furthest != (params.get("overhang") or 0):
        by = Counter(over for over, _ in past)
        problems.append(f"params.overhang is {params.get('overhang')!r}, but {len(past)} of the {total} rows are "
                        "boxes that reach past the edge of their image"
                        + (f"; boxes by pixels past the edge: {_cut([f'{o} px: {n}' for o, n in sorted(by.items())])}"
                           f"; from the furthest: {_cut([at for _, at in sorted(past, reverse=True)])}"
                           if past else "")
                        + f". Such a box is clipped to its image. Set params.overhang to {furthest}, how far the "
                        "furthest reaches, to say so" + ("" if past else " (or drop it)"))
    if empty:
        problems.append(f"{len(empty)} row(s) have a width and a height but both edges lie within the table's "
                        f"rounding of one pixel boundary, so they cover no pixel: {_cut(empty)}. This snippet has "
                        "no rule for such a box")
    return out


class _Planes:
    """One image per z plane. Images: axes zyx (grey) or zcyx (R, G, B), uint8. Boxes: zyx, uint16."""

    def __init__(self, zf: ZipFile, url: str, images: list[tuple[str, _Header]], yx: tuple[int, int],
                 boxes: list[np.ndarray] | None, mode: str | None) -> None:
        self._zip, self._url, self._images, self._yx, self._boxes, self._mode = zf, url, images, yx, boxes, mode
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: its c planes are read in turn
        c = (3,) if boxes is None and images[0][1].samples == 3 else ()
        self.axes = "z" + ("c" if c else "") + "yx"
        self.shape = (len(images),) + c + yx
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

    def _plane(self, k: int) -> np.ndarray:
        """Plane k as (Y, X) or (3, Y, X) of the array's shape: its image, or its boxes, at the top left and 0
        beyond."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        member, (ny, nx, samples, _) = self._images[k]
        if self._boxes is None:
            data = self._zip.read(member)               # zipfile inflates the member and checks its CRC
            a = np.asarray(imagecodecs.jpeg_decode(data))
            if a.shape != (ny, nx) + ((3,) if samples == 3 else ()) or a.dtype != self.dtype:
                raise ValueError(f"{self._url}::{member}: decoded as {a.dtype} {a.shape}, its header says "
                                 f"{ny}x{nx} (Y x X) with {samples} component(s)")
            if a.ndim == 3:
                a = np.moveaxis(a, 2, 0)
        else:
            a = _paint((ny, nx), self._boxes[k], self._mode == "instance")
        if (ny, nx) != self._yx:                        # a smaller image on the canvas
            plane = np.zeros(a.shape[:-2] + self._yx, a.dtype)
            plane[..., :ny, :nx] = a
            a = plane
        self._last = (k, a)
        return a


def _paint(yx: tuple[int, int], boxes: np.ndarray, instance: bool) -> np.ndarray:
    """One table's boxes on its image's (Y, X) grid, filled largest first, so the smaller of two overlapping
    boxes is on top (file order breaks ties). instance: 1-based row number in the file; semantic: class id + 1.
    0 is background."""
    out = np.zeros(yx, np.uint16)
    area = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
    for x0, y0, x1, y1, row, cls in boxes[np.lexsort((boxes[:, 4], -area))].tolist():
        out[y0:y1, x0:x1] = row if instance else cls + 1
    return out


def _whole(value: object, least: int) -> bool:
    return type(value) is int and value >= least


def _check(params: dict, urls: list[str]) -> None:
    """Raise unless the params are of the kinds they must be, before anything is read."""
    boxes, classes, canvas = params.get("boxes"), params.get("classes"), params.get("canvas")
    if len(urls) != 1 or "::" in urls[0].partition("://")[2]:
        raise ValueError(f"the binding gives one url, the zip that holds the images and their box tables (got "
                         f"{urls}); the member patterns go in params.images and params.tables")
    if boxes is not None and boxes not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (the array is then the boxes; leave it out "
                         f"for the images), got {boxes!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names, got {classes!r}")
    for key in ("not_tables", "not_images", "zero_area_rows", "outside_rows", "overhang", "count"):
        if params.get(key) is not None and not _whole(params[key], 0):
            raise ValueError(f"params.{key} must be a whole number from 0, got {params[key]!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2
                                   and all(_whole(n, 1) for n in canvas)):
        raise ValueError(f"params.canvas must be [Y, X] in pixels, got {canvas!r}")
    if boxes is None and (given := [k for k in BOX_PARAMS if params.get(k) is not None]):
        raise ValueError(f"params.{' and params.'.join(given)} belong to the array of boxes: set params.boxes "
                         f"to one of {BOX_MODES}, or leave them out for the array of images")


def open_array(src: Source, io: IO) -> Array:
    params, url = src.params, src.urls[0] if src.urls else ""
    _check(params, list(src.urls))
    zf, remote = _open_zip(url, io)
    names = [n for n in zf.namelist() if not n.endswith("/")]
    images = _match(names, params.get("images"), "images",
                    "the JPEG images, one per plane, e.g. 'set/images/*.jpg'", url)
    members = _match(names, params.get("tables"), "tables",
                     "the YOLO box tables, one per image and named like it, e.g. 'set/labels/*.txt' (the array "
                     "of images needs them too: an image whose table is no table gets no plane)", url)
    paired = _pair(images, members, params, names, url)

    # every table and the header of every image: what is not a table, not a JPEG
    if remote is not None:
        _read_ahead(remote, [zf.getinfo(name) for name in paired], None)
    tables: list[Table | None] = []
    not_tables: list[Stranger] = []
    for name in paired:
        try:
            tables.append(_rows(zf.read(name), f"{url}::{name}"))
        except _Other as other:
            tables.append(None)
            not_tables.append((name, str(other), zf.getinfo(name).file_size))
    if remote is not None:
        _read_ahead(remote, [zf.getinfo(name) for name in images], 2 * HEAD)
    headers: list[_Header | None] = []
    not_images: list[Stranger] = []
    for name in images:
        try:
            headers.append(_head(zf, name, f"{url}::{name}"))
        except _Other as other:
            headers.append(None)
            not_images.append((name, str(other), zf.getinfo(name).file_size))
    planes = [(image, header, table, name) for image, header, table, name in zip(images, headers, tables, paired)
              if header is not None and table is not None]
    matched = (f"params.images {params.get('images')!r} matches {len(images)} member(s), each with its table "
               f"among params.tables {params.get('tables')!r}")

    problems: list[str] = []
    for key, found, what, other in (
            ("not_tables", not_tables, "YOLO box tables: no line of them is a row of numbers", "image"),
            ("not_images", not_images, "JPEG files: they do not start as one", "table")):
        if len(found) != (params.get(key) or 0):
            pattern = "tables" if key == "not_tables" else "images"
            problems.append(f"params.{key} is {params.get(key)!r}, but {len(found)} of the {len(images)} members "
                            f"that params.{pattern} matches are not {what}"
                            + (f". {_strangers(found)}" if found else "")
                            + f". Such a member and the {other} of its file name stem get no plane. Set "
                            f"params.{key} to {len(found)} on the raw and on its labels to say so"
                            + ("" if found else " (or drop it)"))
    if not planes:
        raise ValueError("\n".join([f"{url}: no image is left with a box table. {matched}"] + problems))
    if params.get("count") is not None and params["count"] != len(planes):
        problems.append(f"params.count is {params['count']}, but the array has {len(planes)} plane(s): {matched}, "
                        f"less {len(not_tables)} whose table is not a table and {len(not_images)} that are not "
                        f"JPEG files ({len(images) - len(planes)} in all)")
    shapes = Counter((header.ny, header.nx) for _, header, _, _ in planes)
    listed = _cut([f"[{ny}, {nx}] ({n} image(s))" for (ny, nx), n in shapes.most_common()])
    holds = [max(ny for ny, _ in shapes), max(nx for _, nx in shapes)]
    canvas = params.get("canvas")
    if canvas is None and len(shapes) > 1:
        problems.append(f"the {len(planes)} images differ in shape (Y x X) and an array has one: {listed}. Set "
                        f"params.canvas to [Y, X] at least as large as every image ({holds} holds them all) to "
                        "place each image, and its boxes, at the top left of a plane of that shape, on the raw "
                        "and on its labels")
    if canvas is not None and (canvas[0] < holds[0] or canvas[1] < holds[1]):
        problems.append(f"params.canvas {canvas} does not hold every image: the canvas must be at least {holds}. "
                        f"The images are (Y x X): {listed}")
    kinds = Counter(header.samples for _, header, _, _ in planes)
    if len(kinds) > 1:
        problems.append(f"{kinds[1]} of the images are JPEGs of one component (grey) and {kinds[3]} of three "
                        "(colour), and an array has one number of channels; this snippet reads a set of one "
                        "kind (jpeg-yolo-boxes-zip-grey-rgb-i520 reads a mixed one)")
    if turned := [f"{image} (orientation {header.orientation})" for image, header, (rows, _), _ in planes
                  if rows and header.orientation not in UNTURNED]:
        problems.append(f"{len(turned)} image(s) with boxes have an Exif orientation that turns the stored pixels "
                        f"against the picture a viewer shows, so their boxes may be drawn on either: "
                        f"{_cut(turned)}. This snippet does not turn boxes")
    boxes = None
    if params.get("boxes") is not None:
        boxes = _boxes([(name, header, table) for _, header, table, name in planes], params, problems)
    if problems:
        raise ValueError(f"{url}: {len(problems)} thing(s) about these files do not fit the binding, all found at "
                         "open:\n" + "\n".join(f"({k}) {problem}" for k, problem in enumerate(problems, 1)))
    yx = (canvas[0], canvas[1]) if canvas is not None else (holds[0], holds[1])
    return _Planes(zf, url, [(image, header) for image, header, _, _ in planes], yx, boxes, params.get("boxes"))
