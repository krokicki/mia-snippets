"""8-bit JPEG images and their YOLO box tables in a zip that is itself a member of another zip (or in a plain zip),
one image per z plane, or the tables of the same images painted on the same planes.

    <outer zip url>::<inner zip member>          the one url: the zip that holds the files (a plain zip url too)
        <...>/<stem>.jpg                         an image, chosen by params.images
        <...>/<stem>.txt                         its box table, chosen by params.tables: rows `class x_center
                                                 y_center width height`, the four numbers as fractions of the
                                                 image's width and height

`io` addresses one zip level, so the patterns over the inner zip's members are params, not urls. The inner zip is
opened once per job and shared by the job's arrays: by range where `io` can (a plain url, a stored member), staged
whole with `io.fetch` where it cannot (a deflated member cannot be read in part). An image and a table belong
together when they have the same file name stem, wherever the two lie (side by side in one folder, or in
`images/` and `labels/` folders).

An array has one shape, so `params.shape: [Y, X]` keeps the images stored with that shape, in member name order;
a set of several shapes is one raw and one label per shape. Without `params.boxes` the array is the images (colour
samples as c: R, G, B; a grey set has no c). With it the array is the tables of the same images in the same order,
each box filled with its 1-based row number (`instance`) or its class id + 1 (`semantic`).

`open_array` reads the zip's directory and the header of every matched image (nothing is decoded), and for a
label array every table of the kept images, each row checked: what does not fit the params is raised once, with
what the tables hold. `read` decodes one image, or paints one table.
"""
import math
import re
import threading
from collections import Counter
from fnmatch import fnmatchcase
from io import BufferedReader, RawIOBase
from typing import BinaryIO, NamedTuple
from weakref import WeakKeyDictionary
from zipfile import BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
FRAMES = ("displayed", "stored")
# Exif orientation -> (swap, flip x, flip y): how a point (u, v) of the displayed picture, as fractions of its
# width and height, lies in the stored image: x = v if swap else u, y = u if swap else v, then 1 - x / 1 - y
TURNS = {1: (False, False, False), 2: (False, True, False), 3: (False, True, True), 4: (False, False, True),
         5: (True, False, False), 6: (True, False, True), 7: (True, True, True), 8: (True, True, False)}
UNTURNED = (None, 0, 1)         # Exif orientations that turn nothing: no tag, 0 (not a defined value) and 1
SEP = "::"
SHOWN = 12              # patterns, shapes, files or rows listed in an error before it is cut
ID_MAX = 65535          # the boxes are uint16
EDGE = 1e-6             # pixels: what floating point arithmetic may move an edge
SNAP = 0.005            # pixels: the most a table's rounding may move an edge onto a pixel boundary
ROUNDED = 12            # decimals: a number with more is a double written in full, not one rounded to so many
HEAD = 4096             # bytes of an image read for its header before more is asked for
HEAD_MAX = 1 << 16      # ... the second try
BLOCK = 1 << 20         # io.open caches a remote file in blocks of this size; a short read costs each a request
LONG = 32 * BLOCK       # the longest single read of the read-ahead: it is held in memory once
SLACK = 1024            # bytes allowed for a member's local header beyond its name
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}

Row = tuple[int, float, float, float, float]    # class id, x_center, y_center, width, height (fractions)
Box = tuple[int, int, int, int, int, int]       # x0, y0, x1, y1 in pixels (clipped to the image), class id, row number


class _Image(NamedTuple):
    name: str                   # member name
    ny: int
    nx: int
    samples: int                # components of the JPEG: 1 (grey) or 3 (colour)
    orientation: int | None     # Exif orientation


class _Zip:
    """The zip a url names, opened once per job, with what its arrays have read of it: image headers and tables."""

    def __init__(self, url: str, zf: ZipFile, ahead: BinaryIO | None):
        self.url, self.zf = url, zf
        self.ahead = ahead      # a second range-backed file on a zip read by range, for reading ahead; else None
        # a name the directory lists twice is read as zipfile reads it, from its last entry
        self.members: dict[str, ZipInfo] = {i.filename: i for i in zf.infolist()
                                            if not i.is_dir() and not _sidecar(i.filename)}
        self.images: dict[str, _Image] = {}
        self.tables: dict[str, tuple[list[Row], int | None]] = {}
        self.lock = threading.RLock()


_JOBS: "WeakKeyDictionary[IO, dict[str, _Zip]]" = WeakKeyDictionary()   # the zips of each job's io, by url
_JOBS_LOCK = threading.Lock()


def _sidecar(name: str) -> bool:
    """A file macOS's Archive Utility adds to a zip: the `__MACOSX/` tree of AppleDouble files (named as the files
    they belong to, `__MACOSX/set/._1.jpg`), a Finder `.DS_Store`, or an AppleDouble file anywhere."""
    *folders, file = name.split("/")
    return "__MACOSX" in folders or file == ".DS_Store" or file.startswith("._")


def _cut(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _stem(name: str) -> str:
    """A member's file name without its folders and extension: what a box table shares with its image."""
    base = name.rpartition("/")[2]
    stem, dot, _ = base.rpartition(".")
    return stem if dot and stem else base


def _split(url: str) -> tuple[str, list[str]]:
    """(the url of the file `io` asks a host for, the `::` parts after it). `::` counts in the path, not in an
    IPv6 host."""
    at = url.find(SEP, max(url.find("/", url.find("://") + 3), 0))
    return (url, []) if at < 0 else (url[:at], url[at + len(SEP):].split(SEP))


def _offers(names: list[str]) -> str:
    """What a zip holds, as patterns a binding can give: one per folder and extension, with the number of files
    there and one of them. Where that makes more than SHOWN patterns, the folders are written `*`, the deepest
    level first, until it does not."""
    if not names:
        return "no file (macOS sidecars left out)"
    depth = max(name.count("/") for name in names)
    found: dict[str, list[str]] = {}
    for wild in range(depth + 1):
        found = {}
        for name in names:
            *folders, base = name.split("/")
            ext = "." + base.rpartition(".")[2] if "." in base[1:] else ""
            kept = [f if level < depth - wild else "*" for level, f in enumerate(folders)]
            found.setdefault("/".join([*kept, "*" + ext]), []).append(name)
        if len(found) <= SHOWN:
            break
    return _cut([f"'{pattern}' ({len(files)} file{'s' * (len(files) > 1)}, e.g. {min(files)})"
                 for pattern, files in sorted(found.items())]) + " (`*` also crosses `/`; macOS sidecars left out)"


def _open(url: str, io: IO) -> _Zip:
    """The zip at `url`: read by range when it can be (a plain url, a stored member; `io` reads a zip that is in
    the raw cache in place), staged whole when it cannot (a deflated member, a server without Range)."""
    outer, inner = _split(url)
    if inner:
        held = [n for n in io.list(outer) if not n.endswith("/") and not _sidecar(n)]
        if inner[0] not in held:
            raise ValueError(f"{outer} has no member {inner[0]!r}; the url names the zip that holds the images and "
                             f"their box tables, as <outer zip url>{SEP}<inner zip member>. {outer} holds: "
                             f"{_cut([repr(n) for n in sorted(held)])}")
    try:
        try:
            f = io.open(url)
            if not isinstance(f, RawIOBase):            # a file of this machine: `io` holds the zip whole
                return _Zip(url, ZipFile(f), None)
            # zipfile reads a member in many small pieces; one buffer of a block serves a run of small members
            return _Zip(url, ZipFile(BufferedReader(f, BLOCK)), io.open(url))
        except NeedsFetch:      # a deflated member, or the first read of a server that ignores Range
            return _Zip(url, ZipFile(io.fetch(url)), None)
    except BadZipFile:
        raise ValueError(f"{url} is not a zip file; the url names the zip that holds the images and their box "
                         "tables, and params.images and params.tables the members inside it") from None


def _zip(url: str, io: IO) -> _Zip:
    """The job's zip at `url`, opened (and, where it must be, staged) once however many arrays read it."""
    with _JOBS_LOCK:
        try:
            zips = _JOBS.setdefault(io, {})
        except TypeError:       # an io that cannot be a weak key: nothing is shared
            zips = {}
        if url not in zips:
            zips[url] = _open(url, io)
        return zips[url]


def _read_ahead(f: BinaryIO, needs: list[tuple[ZipInfo, int]]) -> None:
    """Read, in long reads, the parts of a zip read by range that the member reads to come will ask for: each
    member of `needs` from its local header, as many bytes of its data as its number says. `io` caches a file in
    1 MiB blocks and asks for each missing block of a short read in a request of its own, while a long read is a
    few large requests. Ranges are joined only where less than a block lies between them, so no block is read
    that the member reads would not read."""
    size = f.seek(0, 2)
    spans: list[list[int]] = []
    for info, lead in sorted(needs, key=lambda n: n[0].header_offset):
        start = info.header_offset
        end = min(size, start + 30 + len(info.filename.encode()) + SLACK + min(info.compress_size, lead))
        if spans and start - spans[-1][1] <= BLOCK:
            spans[-1][1] = max(spans[-1][1], end)
        else:
            spans.append([start, end])
    for start, end in spans:
        if end - start <= BLOCK:        # a block or two: the member read itself asks no more often
            continue
        for at in range(start, end, LONG):
            f.seek(at)
            f.read(min(LONG, end - at))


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


def _header(data: bytes, name: str, where: str) -> _Image | None:
    """What a JPEG's segments before its scan state: size, components, Exif orientation. Nothing is decoded. None
    when `data`, the start of the file, ends before the frame header."""
    reads = "this snippet reads 8-bit JPEGs with three components (colour) or one (grey)"
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError(f"{where} is not a JPEG (it starts {data[:8]!r}); {reads}. Give params.images a pattern "
                         "that takes the images alone")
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
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        if marker == 0xDA:                                          # start of scan: no frame header before it
            raise ValueError(f"{where}: a JPEG without a frame header before its scan")
        if marker in SOF:
            if pos + 10 > len(data):
                return None
            bits, ny, nx, ns = (data[pos + 4], int.from_bytes(data[pos + 5:pos + 7], "big"),
                                int.from_bytes(data[pos + 7:pos + 9], "big"), data[pos + 9])
            if bits != 8 or ns not in (1, 3) or not (ny and nx):
                raise ValueError(f"{where}: a {bits}-bit JPEG of {ny}x{nx} (Y x X) with {ns} components; {reads}")
            return _Image(name, ny, nx, ns, orientation)
        if marker == 0xE1 and orientation is None:
            if pos + 2 + length > len(data):
                return None
            if data[pos + 4:pos + 10] == b"Exif\x00\x00":
                orientation = _orientation(data[pos + 10:pos + 2 + length])
        pos += 2 + length
    return None


def _images(z: _Zip, names: list[str]) -> list[_Image]:
    """The members `names` as _Images, each from its header: the first bytes of the member, and more only where
    the frame header lies behind a long Exif block or colour profile. What the job's other arrays read is kept."""
    new = sorted((z.members[n] for n in names if n not in z.images), key=lambda info: info.header_offset)
    if new and z.ahead is not None:
        _read_ahead(z.ahead, [(info, HEAD) for info in new])
    for info in new:            # in the order the zip stores them: a run of headers is one block of the file
        where = f"{z.url}{SEP}{info.filename}"
        for lead in (HEAD, HEAD_MAX, -1):
            with z.zf.open(info) as fh:
                image = _header(fh.read(lead), info.filename, where)
            if image is not None:
                break
        else:
            raise ValueError(f"{where}: a JPEG without a frame header")
        z.images[info.filename] = image
    return [z.images[n] for n in names]


def _rows(data: bytes, where: str) -> tuple[list[Row], int | None]:
    """The rows of a YOLO box table, in file order ([] for a file without boxes), and how its numbers are
    written: d when every one has the same count d of decimals, up to ROUNDED (they are rounded to d decimals),
    None otherwise (written in full, so exact)."""
    try:
        text = data.removeprefix(b"\xef\xbb\xbf").decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{where}: not a text file, so not a YOLO box table") from None
    rows: list[Row] = []
    decimals: set[int] = set()
    for n, line in enumerate(text.splitlines(), 1):
        fields = line.split()
        if not fields:
            continue
        if len(fields) != 5 or not re.fullmatch(r"\d+", fields[0]):
            raise ValueError(f"{where} line {n}: {line[:80]!r} is not a YOLO box row 'class x_center y_center "
                             "width height' (a row with more numbers is a polygon or an oriented box, which this "
                             "snippet does not read); give params.tables a pattern that takes the box tables alone")
        try:
            xc, yc, w, h = (float(f) for f in fields[1:])
        except ValueError:
            raise ValueError(f"{where} line {n}: {line[:80]!r} has a field that is not a number") from None
        if not all(math.isfinite(v) for v in (xc, yc, w, h)) or w < 0 or h < 0:
            raise ValueError(f"{where} line {n}: {line[:80]!r} is not a box: its numbers must be finite and its "
                             "width and height not negative")
        for f in fields[1:]:
            plain = re.fullmatch(r"[+-]?\d*\.(\d+)", f)
            decimals.add(len(plain.group(1)) if plain else -1)      # -1: a whole number or an exponent
        rows.append((int(fields[0]), xc, yc, w, h))
    return rows, (decimals.pop() if len(decimals) == 1 and 0 < max(decimals) <= ROUNDED else None)


def _pixels(row: Row, decimals: int | None, ny: int, nx: int,
            turn: tuple[bool, bool, bool]) -> tuple[tuple[int, int, int, int], int]:
    """((x0, y0, x1, y1): the box of a row of positive width and height on a stored image of ny x nx, not yet
    clipped; how many pixels it reaches past the image). `turn` (TURNS) takes the fractions from the displayed
    picture to the stored image first. A box covers every pixel it touches: its edges `(centre -+ size / 2) *
    image size` are moved outwards to pixel boundaries. An edge within the table's rounding of a boundary is on
    it: a number rounded to d decimals is within 0.5e-d of what was meant and an edge, centre -+ size / 2, within
    1.5 times that, so an edge written as 960.0005 px is the boundary 960 and not a pixel more. The rounding
    counts up to SNAP, and never so far that a box would lose its last pixel."""
    _, xc, yc, w, h = row
    swap, flip_x, flip_y = turn
    if swap:
        xc, yc, w, h = yc, xc, h, w
    xc, yc = 1 - xc if flip_x else xc, 1 - yc if flip_y else yc
    eps = 0.0 if decimals is None else 0.75 * 10.0 ** -decimals
    tx, ty = min(eps * nx + EDGE, SNAP, w * nx / 4), min(eps * ny + EDGE, SNAP, h * ny / 4)
    x0, x1 = math.floor((xc - w / 2) * nx + tx), math.ceil((xc + w / 2) * nx - tx)
    y0, y1 = math.floor((yc - h / 2) * ny + ty), math.ceil((yc + h / 2) * ny - ty)
    return (x0, y0, x1, y1), max(-x0, -y0, x1 - nx, y1 - ny, 0)


def _class_hint(z: _Zip) -> str:
    """What the zip's own class list says (`classes.txt`, one name per line in id order, or the `nc` and `names`
    lines of a `data.yaml`), for an error about params.classes: as it stands, untrusted and cut."""
    said = []
    for file in ("classes.txt", "data.yaml"):
        found = sorted((n for n in z.members if n.rpartition("/")[2] == file), key=lambda n: (n.count("/"), n))
        if found:
            lines = z.zf.read(z.members[found[0]])[:1 << 16].decode("utf-8", "replace").splitlines()
            if file == "data.yaml":
                lines = [line for line in lines if re.match(r"\s*(nc|names)\s*:", line)]
            text = "".join(c if c.isprintable() else "?" for c in "; ".join(" ".join(line.split()) for line in lines))
            said.append(f"{found[0]} in the zip says: {text[:300]}")
    return "".join(f"; {s}" for s in said)


def _boxes(z: _Zip, images: list[_Image], table_of: dict[str, str], classes: list[str] | None, overhang: int,
           zero_area_rows: int, drawn_on: str | None) -> list[list[Box]]:
    """The boxes of each image's table, in pixels of the stored image and clipped to it, every row checked: its
    class id against `classes`, its image's Exif orientation against `drawn_on`, its area against
    `zero_area_rows`, its place against the image and `overhang`. What does not fit is counted over all the
    tables and raised once, so that the params are chosen from one error."""
    new = [z.members[table_of[im.name]] for im in images if table_of[im.name] not in z.tables]
    if new and z.ahead is not None:
        _read_ahead(z.ahead, [(info, info.compress_size) for info in new])
    out: list[list[Box]] = []
    ids: Counter[int] = Counter()
    over: Counter[int] = Counter()
    turned: Counter[int] = Counter()
    flat: list[str] = []
    furthest, outside, total = (0, ""), "", 0
    for im in images:
        table = table_of[im.name]
        where = f"{z.url}{SEP}{table}"
        if table not in z.tables:       # zipfile inflates the member and checks its CRC
            z.tables[table] = _rows(z.zf.read(z.members[table]), where)
        rows, decimals = z.tables[table]
        total += len(rows)
        if len(rows) > ID_MAX:
            raise ValueError(f"{where}: {len(rows)} boxes do not fit uint16 ids")
        turn = TURNS[1]
        if rows and im.orientation not in UNTURNED:
            turned[im.orientation] += 1
            if drawn_on == "displayed":
                if im.orientation not in TURNS:
                    raise ValueError(f"{z.url}{SEP}{im.name}: Exif orientation {im.orientation} is not one of 0..8")
                turn = TURNS[im.orientation]
        boxes: list[Box] = []
        for k, row in enumerate(rows, 1):
            ids[row[0]] += 1
            if row[3] == 0 or row[4] == 0:
                flat.append(f"{table} row {k} ({' '.join(f'{v:g}' for v in row)})")
                continue
            (x0, y0, x1, y1), past = _pixels(row, decimals, im.ny, im.nx, turn)
            at = (f"{where} box {k} (class {row[0]}): x {x0}..{x1}, y {y0}..{y1} on its image {im.name}, {im.nx} "
                  f"wide and {im.ny} high as stored")
            if past:
                over[past] += 1
                furthest = max(furthest, (past, at))
            x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, im.nx), min(y1, im.ny)
            if not (x0 < x1 and y0 < y1):
                outside = outside or at
            boxes.append((x0, y0, x1, y1, row[0], k))
        out.append(boxes)
    wrong = []
    if classes is None or any(i >= len(classes) for i in ids):
        wrong.append(f"params.classes must name every class id of the tables, in id order, the first is id 0 (the "
                     f"tables hold ids only); got {classes!r}. The tables hold class ids "
                     f"{_cut([f'{i} ({n} rows)' for i, n in sorted(ids.items())]) or 'none'}{_class_hint(z)}")
    if turned and drawn_on is None:
        wrong.append(f"{sum(turned.values())} of the images with boxes have an Exif orientation that turns the "
                     f"picture ({_cut([f'orientation {o}: {n}' for o, n in sorted(turned.items())])}), so their "
                     "stored pixels are turned against the picture a viewer shows; set params.drawn_on to say "
                     f"which of the two the box fractions are of ({' or '.join(FRAMES)})")
    if len(flat) != zero_area_rows:
        wrong.append(f"params.zero_area_rows is {zero_area_rows}, but {len(flat)} row(s) have a width or a height "
                     f"of 0{': ' + _cut(flat) if flat else ''}. Such a row covers no pixel and is left out, the "
                     f"other rows keeping their row numbers; set params.zero_area_rows to {len(flat)}")
    if not (turned and drawn_on is None):       # the places of boxes that may yet be turned say nothing
        if over and max(over) > overhang:
            wrong.append(f"{sum(n for past, n in over.items() if past > overhang)} box(es) reach more than "
                         f"params.overhang ({overhang}) pixels past their image; boxes by pixels past the edge: "
                         f"{_cut([f'{past} px: {n}' for past, n in sorted(over.items())])}; the furthest is "
                         f"{furthest[1]}. Set params.overhang to the largest overhang if the boxes are otherwise "
                         "on their images; they are clipped to the image")
        elif outside:
            wrong.append(f"{outside} keeps no pixel of its image")
    if wrong:
        raise ValueError(f"the {total} rows of the {len(images)} box tables do not fit the params. "
                         + " ".join(f"({n}) {said}." for n, said in enumerate(wrong, 1)))
    return out


class _Stack:
    """One image per z plane. Images: axes zcyx (colour) or zyx (grey), uint8. Boxes: zyx, uint16."""

    def __init__(self, io: IO, z: _Zip, images: list[_Image], boxes: list[list[Box]] | None, mode: str | None):
        self._io = io           # kept with the array: the zip is read through it for as long as planes are
        self._z, self._images, self._boxes, self._mode = z, images, boxes, mode
        self._yx = (images[0].ny, images[0].nx)
        self._colour = boxes is None and images[0].samples == 3
        self._last: tuple[int, np.ndarray] | None = None    # the last plane made: its c planes are read in turn
        self.axes = "z" + ("c" if self._colour else "") + "yx"
        self.shape = (len(images),) + ((3,) if self._colour else ()) + self._yx
        self.dtype = np.dtype("uint8" if boxes is None else "uint16")
        self.voxel_size_nm = None       # a JPEG's density describes a print size, and a box table has none
        self.access = "plane"           # one file per plane: any y/x region costs that whole image

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise KeyError(f"the region names {sorted(set(region) - set(self.axes))}; the axes are {self.axes}")
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._images))[z])[inner].copy()   # IndexError out of range, like numpy
        planes = [self._plane(k)[inner] for k in range(len(self._images))[z]]
        if planes:
            return np.stack(planes)
        return np.zeros((0,) + np.zeros(self.shape[1:], bool)[inner].shape, self.dtype)

    def _plane(self, k: int) -> np.ndarray:
        last = self._last
        if last is None or last[0] != k:
            self._last = last = (k, self._decoded(k) if self._boxes is None else self._painted(k))
        return last[1]

    def _decoded(self, k: int) -> np.ndarray:
        """Image k as stored, (Y, X) or (3, Y, X): no Exif orientation is applied."""
        im = self._images[k]
        data = self._z.zf.read(self._z.members[im.name])        # zipfile inflates the member and checks its CRC
        a = np.asarray(imagecodecs.jpeg_decode(data))
        if a.dtype != np.uint8 or a.shape != self._yx + ((3,) if im.samples == 3 else ()):
            raise ValueError(f"{self._z.url}{SEP}{im.name}: decoded as {a.dtype} {a.shape}, its header says a JPEG "
                             f"of {self._yx} with {im.samples} component(s)")
        return np.ascontiguousarray(np.moveaxis(a, 2, 0) if a.ndim == 3 else a)

    def _painted(self, k: int) -> np.ndarray:
        """The boxes of image k, largest first, so the smaller of two that overlap is on top (file order breaks
        ties). instance: the 1-based row number in the table; semantic: class id + 1. 0 is background."""
        out = np.zeros(self._yx, np.uint16)
        for x0, y0, x1, y1, cls, row in sorted(self._boxes[k], key=lambda b: (-(b[2] - b[0]) * (b[3] - b[1]), b[5])):
            out[y0:y1, x0:x1] = row if self._mode == "instance" else cls + 1
        return out


def _match(z: _Zip, pattern: object, param: str, what: str) -> list[str]:
    """The members `pattern` matches, sorted by name. A missing pattern and one that matches nothing raise,
    naming what the zip holds."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"params.{param} is required: an fnmatch pattern over the zip's member names for {what}. "
                         f"{z.url} holds: {_offers(list(z.members))}")
    found = sorted(n for n in z.members if fnmatchcase(n, pattern))
    if not found:
        raise ValueError(f"params.{param} {pattern!r} matches no member of {z.url}, which holds: "
                         f"{_offers(list(z.members))}")
    return found


def _shapes(images: list[_Image]) -> str:
    """The stored shapes of the images with how many have each, the most frequent first."""
    count = Counter((im.ny, im.nx) for im in images)
    return _cut([f"[{ny}, {nx}] ({n} image{'s' * (n > 1)})"
                 for (ny, nx), n in sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))])


def _whole(value: object, least: int) -> bool:
    return type(value) is int and value >= least


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    boxes, classes, shape, count = p.get("boxes"), p.get("classes"), p.get("shape"), p.get("count")
    overhang, zero_area_rows, drawn_on = p.get("overhang"), p.get("zero_area_rows"), p.get("drawn_on")
    if len(src.urls) != 1 or len(_split(src.urls[0])[1]) > 1:
        raise ValueError("the binding gives one url, the zip that holds the images and their box tables: a plain "
                         f"zip url, or <outer zip url>{SEP}<inner zip member> for a zip that lies in a zip (got "
                         f"{list(src.urls)}); the patterns over that zip's members go in params.images and "
                         "params.tables")
    if boxes is not None and boxes not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (the array is then the boxes; leave it out "
                         f"for the images), got {boxes!r}")
    label_only = {"tables": p.get("tables"), "classes": classes, "overhang": overhang,
                  "zero_area_rows": zero_area_rows, "drawn_on": drawn_on}
    if boxes is None and (given := [name for name, value in label_only.items() if value is not None]):
        raise ValueError(f"params.{', params.'.join(given)} apply to the array of boxes: set params.boxes to one "
                         f"of {BOX_MODES}, or drop them for the array of images")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names, got {classes!r}")
    if overhang is not None and not _whole(overhang, 0):
        raise ValueError(f"params.overhang must be a whole number of pixels from 0, got {overhang!r}")
    if zero_area_rows is not None and not _whole(zero_area_rows, 0):
        raise ValueError(f"params.zero_area_rows must be a whole number of rows from 0, got {zero_area_rows!r}")
    if drawn_on is not None and drawn_on not in FRAMES:
        raise ValueError(f"params.drawn_on must be one of {FRAMES}, got {drawn_on!r}")
    if shape is not None and not (isinstance(shape, list) and len(shape) == 2 and all(_whole(n, 1) for n in shape)):
        raise ValueError(f"params.shape must be [Y, X] in pixels, got {shape!r}")
    if count is not None and not _whole(count, 1):
        raise ValueError(f"params.count must be a whole number of planes from 1, got {count!r}")

    z = _zip(src.urls[0], io)
    with z.lock:
        members = _match(z, p.get("images"), "images", "the JPEG images, e.g. 'set/*/*.jpg'")
        table_of: dict[str, str] = {}       # image member -> its table's member
        if boxes is not None:
            tables = _match(z, p.get("tables"), "tables",
                            "the YOLO box tables, one per image and named like it, e.g. 'set/*/*.txt'")
            holds = f"{z.url} holds: {_offers(list(z.members))}"
            if both := sorted(set(members) & set(tables)):
                raise ValueError(f"params.images and params.tables both match {len(both)} member(s), e.g. "
                                 f"{_cut(both)}; an image is not a box table. {holds}")
            # an image and its table have the same file name stem, and nothing else is asked of them
            for what, param, found in (("images", "images", members), ("box tables", "tables", tables)):
                twice = Counter(_stem(name) for name in found)
                if shared := [name for name in found if twice[_stem(name)] > 1]:
                    raise ValueError(f"params.{param} {p.get(param)!r} matches several {what} of one file name "
                                     f"stem ({_cut(shared)}); an image and its table find each other by that stem "
                                     f"alone, so each must be the only one: give a pattern that takes one folder "
                                     f"of them. {holds}")
            by_stem = {_stem(name): name for name in tables}
            if bare := [name for name in members if _stem(name) not in by_stem]:
                raise ValueError(f"{len(bare)} of the {len(members)} images have no box table of their file name "
                                 f"stem among params.tables {p.get('tables')!r}: {_cut(bare)}. An image without "
                                 f"boxes has an empty table; a missing one is not taken for it. {holds}")
            stems = {_stem(name) for name in members}
            if lone := [name for name in tables if _stem(name) not in stems]:
                raise ValueError(f"{len(lone)} of the {len(tables)} box tables have no image of their file name "
                                 f"stem among params.images {p.get('images')!r}: {_cut(lone)}. {holds}")
            table_of = {name: by_stem[_stem(name)] for name in members}

        found = _images(z, members)
        offered = (f"The stored shapes of the {len(found)} images params.images {p.get('images')!r} matches, as "
                   f"[Y, X]: {_shapes(found)}")
        if shape is None:
            if len({(im.ny, im.nx) for im in found}) > 1:
                raise ValueError("the images differ in shape and an array has one: set params.shape to [Y, X] to "
                                 "keep the images of that shape, and bind one raw and one label per shape with "
                                 f"the same images and tables. {offered}")
            images = found
        else:
            images = [im for im in found if [im.ny, im.nx] == shape]
            if not images:
                raise ValueError(f"no image has params.shape {shape}. {offered}")
        if len({im.samples for im in images}) > 1:
            grey = [im.name for im in images if im.samples == 1]
            raise ValueError(f"{len(grey)} of the {len(images)} images kept are grey and the others colour; grey "
                             "and colour images are not one array, so give params.images a pattern that takes "
                             f"one kind. The grey ones: {_cut(grey)}")
        if count is not None and count != len(images):
            raise ValueError(f"params.count is {count}, but {len(images)} images are kept"
                             + (f" (those of params.shape {shape})" if shape is not None else "") + f". {offered}")
        if boxes is None:
            return _Stack(io, z, images, None, None)
        painted = _boxes(z, images, table_of, classes, overhang or 0, zero_area_rows or 0, drawn_on)
        return _Stack(io, z, images, painted, boxes)
