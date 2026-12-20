"""Two kinds of array, told apart by the number of urls.

Two urls, a zip of grey JPEG images of differing size and then a CSV table of boxes
(`label,x,y,width,height,filename,resX,resY`, one row per box): the images, or the table's boxes filled on the
images' planes. An array has one shape, so every plane is `params.canvas` (height, width): an image's pixels sit
unchanged in the centre of its plane, at row (height - h) // 2 and column (width - w) // 2, the rest of the plane
is 0, and its boxes are moved by the same offset. A row's `x`, `y` is the top left corner of its box in the pixels
of the JPEG `filename` names, `width` and `height` its extent, and `resX`, `resY` that JPEG's width and height,
which is checked against the frame header of every image the table names. `params.planes` says which images are
the z planes: those the table names, those it does not, or all of them. Nothing says that an image without a row
was looked at, so an array of all images holds planes whose missing boxes mean nothing.

One url, a NumPy `.npy` file of label ids, read by byte range: a float file is presented as uint32, every value
read being checked to be a whole number from 0 to 2**32 - 1 (a fraction, a negative value, NaN or infinity
raises); an integer or bool file is returned as stored.

`open_array` reads the zip's directory, the table and the frame header (SOF) of every image of the array, or the
`.npy` header; no pixel is decoded and no value read. A box plane is painted from the table and the headers alone.
"""
import csv
from fnmatch import fnmatchcase
from io import BytesIO, StringIO
from itertools import permutations
from pathlib import Path
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "jpeg-zip-csv-xywh-boxes-npy-float-ids-i1517"

# ---- the JPEG images of a zip and the boxes of a table --------------------------------------------------------

COLUMNS = ("label", "x", "y", "width", "height", "filename", "resX", "resY")    # the table's header, in any order
PLANES = ("named", "unnamed", "all")
MODES = ("instance", "semantic")
BOX_DTYPE = np.dtype("uint16")
SOI = b"\xff\xd8"
# the frame headers SOF0 to SOF15, which hold the size; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC) are other segments
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})    # markers with no length field: TEM, RSTn, SOI
HEAD = 4096                 # bytes of a member read for its frame header; one that has it later is read whole
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
GAP = 1 << 20               # members closer together than io's 1 MiB blocks are read in one request ...
RUN = 64 << 20              # ... of at most this many bytes
LISTED = 30                 # folders an error lists

Frame = tuple[int, int, int]                    # height, width, components of a JPEG
Row = tuple[int, str, int, int, int, int, str, int, int]    # line, label, x, y, width, height, filename, resX, resY
Box = tuple[int, int, int, int, int]            # x, y, width, height, the id it is filled with


class _Held:
    """A zip's file with one run of its bytes held in memory, for zipfile to read through. `io` serves every read
    from 1 MiB blocks, so the many small reads that the headers of a zip's members take are answered from one read
    of the run they lie in; a read outside the run goes to the file."""

    def __init__(self, f: BinaryIO):
        self._f, self._start, self._run = f, 0, b""

    def hold(self, start: int, end: int) -> None:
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


def _open_zip(url: str, io: IO) -> tuple[ZipFile, _Held]:
    """The zip at `url` and the file it is read through: by range when it can be, else staged whole (a server
    without Range)."""
    try:
        f = _Held(io.open(url))
        return ZipFile(f), f    # zipfile needs seek, tell and read of its file, no more
    except NeedsFetch:
        f = _Held(open(io.fetch(url), "rb"))
        return ZipFile(f), f


def _text(url: str, io: IO) -> str:
    try:
        with io.open(url) as fh:
            data = fh.read()
    except NeedsFetch:
        data = io.fetch(url).read_bytes()
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{url} is not UTF-8 text ({e}); the second url is the CSV table of boxes") from None


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob, for an error message: its folders with the number of files in each and the first
    of them. Where there are more than LISTED, the deepest folders are counted into their parents until the list is
    that short."""
    count: dict[tuple[str, ...], tuple[int, str]] = {}      # folder -> (files, the first of them by name)
    for n in sorted(z.namelist()):
        if not n.endswith("/"):
            folder = tuple(n.split("/")[:-1])
            count[folder] = (count[folder][0] + 1, count[folder][1]) if folder in count else (1, n)
    merged: set[tuple[str, ...]] = set()
    while len(count) > LISTED and max(map(len, count)) > 1:
        depth = max(map(len, count))
        for folder in sorted(f for f in count if len(f) == depth):
            n, first = count.pop(folder)
            up = count.get(folder[:-1], (0, first))
            count[folder[:-1]] = (up[0] + n, min(up[1], first))
            merged.add(folder[:-1])
    shown = [f"{'/'.join(f) + '/' if f else '(top level)'} ({n} files{', subfolders included' * (f in merged)}, "
             f"e.g. {first})" for f, (n, first) in sorted(count.items())]
    return ", ".join(shown[:LISTED]) + (f", ... ({len(shown)} folders)" if len(shown) > LISTED else "")


def _frame(head: bytes, name: str) -> Frame | None:
    """(height, width, components) from a JPEG's frame header (SOFn), walking the segments before it; None when
    `head`, the start of the file, ends before the header does. Nothing is decoded."""
    if head[:2] != SOI:
        raise ValueError(f"{name} is not a JPEG (starts {head[:4]!r})")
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
                                 "one component (grey) or three identical ones (grey saved as colour)")
            return h, w, n
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{name}: the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(head[pos + 2:pos + 4], "big")
    return None


def _frames(z: ZipFile, f: _Held, infos: list[ZipInfo], url: str) -> list[Frame]:
    """(height, width, components) of each member, from the first HEAD bytes of its data (the whole member where
    the frame header lies later, behind an EXIF block or a colour profile). Members that lie close together in the
    zip are read in one piece: a request for a long run is cheaper than one per member."""
    span = {id(i): 30 + len(i.filename.encode()) + SLACK + HEAD for i in infos}
    frames: dict[int, Frame] = {}
    order = sorted(infos, key=lambda i: i.header_offset)
    k = 0
    while k < len(order):
        start = order[k].header_offset
        end, j = start + span[id(order[k])], k + 1
        while j < len(order) and order[j].header_offset - end < GAP and order[j].header_offset - start < RUN:
            end, j = max(end, order[j].header_offset + span[id(order[j])]), j + 1
        f.hold(start, end)
        for info in order[k:j]:
            name = f"{url}::{info.filename}"
            with z.open(info) as member:        # zipfile reads the local header and inflates a deflated member
                frame = _frame(member.read(HEAD), name)
            if frame is None and info.file_size > HEAD:
                frame = _frame(z.read(info), name)
            if frame is None:
                raise ValueError(f"{name}: the JPEG ends after {info.file_size} bytes, before a frame header (SOF)")
            frames[id(info)] = frame
        k = j
    f.drop()
    return [frames[id(i)] for i in infos]


def _sizes(names: list[str], frames: list[Frame]) -> str:
    """What the images offer a canvas: the range of their heights and widths and the smallest canvas that holds
    them all."""
    hs, ws = [f[0] for f in frames], [f[1] for f in frames]
    kh, kw = int(np.argmax(hs)), int(np.argmax(ws))
    return (f"the {len(frames)} images are {min(hs)} to {hs[kh]} pixels high and {min(ws)} to {ws[kw]} wide; the "
            f"tallest is {names[kh]} ({hs[kh]}x{ws[kh]}, height x width), the widest {names[kw]} "
            f"({hs[kw]}x{ws[kw]}); the smallest canvas that holds them all is canvas: [{hs[kh]}, {ws[kw]}]")


class _Stack:
    """One image per z plane, each in the centre of a canvas: what the image array and the box array share."""
    axes = "zyx"
    access = "plane"            # one file per z plane: a y/x region that meets the image costs decoding it whole
    voxel_size_nm = None        # neither the table nor a JPEG gives one (a JFIF density is a print size)

    def __init__(self, n: int, canvas: tuple[int, int]):
        self._n, self._canvas = n, canvas
        self.shape = (n, *canvas)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = [k for k in region if k not in self.axes]
        if unknown:
            raise ValueError(f"region names {unknown}, the array's axes are {self.axes!r}")
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(self._n)[z], y, x)             # IndexError when out of range, like numpy
        planes = [self._plane(k, y, x) for k in range(self._n)[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.uint8(0), self._canvas)[y, x].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        raise NotImplementedError


class _Images(_Stack):
    """The images. A file is decoded when a region that meets it is read; the last one decoded is kept, so the
    patches of one image cost one decoding."""
    dtype = np.dtype("uint8")

    def __init__(self, z: ZipFile, url: str, names: list[str], frames: list[Frame], canvas: tuple[int, int]):
        super().__init__(len(names), canvas)
        self._z, self._url, self._names, self._frames = z, url, names, frames
        self._last: tuple[int, np.ndarray] | None = None

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """The region (y, x) of plane k: file k's pixels where the region meets them, 0 elsewhere."""
        (H, W), (h, w) = self._canvas, self._frames[k][:2]
        top, left = (H - h) // 2, (W - w) // 2
        ys, xs = np.arange(H)[y], np.arange(W)[x]                   # the canvas rows and columns asked for
        rows, cols = np.atleast_1d(ys), np.atleast_1d(xs)
        on_y, on_x = (rows >= top) & (rows < top + h), (cols >= left) & (cols < left + w)
        out = np.zeros((len(rows), len(cols)), self.dtype)
        if on_y.any() and on_x.any():
            out[np.ix_(on_y, on_x)] = self._image(k)[np.ix_(rows[on_y] - top, cols[on_x] - left)]
        return out[0 if np.ndim(ys) == 0 else slice(None), 0 if np.ndim(xs) == 0 else slice(None)]

    def _image(self, k: int) -> np.ndarray:
        """File k decoded, (h, w): a grey JPEG's samples, or the one plane a three-component JPEG's samples are
        identical copies of."""
        if self._last is None or self._last[0] != k:
            h, w, n = self._frames[k]
            name = f"{self._url}::{self._names[k]}"
            data = self._z.read(self._names[k])     # zipfile inflates the member and checks its CRC
            if data[:2] != SOI:
                raise ValueError(f"{name} is not a JPEG (starts {data[:4]!r})")
            a = np.asarray(imagecodecs.jpeg_decode(data))
            if a.dtype != self.dtype or a.shape != ((h, w) if n == 1 else (h, w, 3)):
                raise ValueError(f"{name}: decoded as {a.dtype} {a.shape}, but its frame header gives {h}x{w} "
                                 f"(height x width) with {n} components of 8 bits")
            if n == 3:
                differ = (a != a[..., :1]).any(axis=2)
                if differ.any():
                    raise ValueError(f"{name}: a colour JPEG, its R, G and B samples differ in {int(differ.sum())} "
                                     f"of {h * w} pixels; {NAME} reads a three-component JPEG only as the one "
                                     "plane its samples are identical copies of (grey saved as colour), and no "
                                     "colour")
                a = a[..., 0]
            self._last = (k, a)
        return self._last[1]


class _Boxes(_Stack):
    """The table's boxes on the planes of the images. Nothing is decoded: the frame headers gave the sizes."""
    dtype = BOX_DTYPE

    def __init__(self, frames: list[Frame], canvas: tuple[int, int], boxes: list[list[Box]]):
        super().__init__(len(frames), canvas)
        self._frames, self._boxes = frames, boxes       # boxes[k]: the rows of image k, in table order
        self._last: tuple[int, np.ndarray] | None = None

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._paint(k))
        return self._last[1][y, x].copy()

    def _paint(self, k: int) -> np.ndarray:
        """The boxes of image k on a canvas of zeros, each filled with its id."""
        (H, W), (h, w) = self._canvas, self._frames[k][:2]
        top, left = (H - h) // 2, (W - w) // 2
        plane = np.zeros(self._canvas, self.dtype)
        # the largest first, so that a box inside another stays visible; boxes of one area in table order
        for bx, by, bw, bh, value in sorted(self._boxes[k], key=lambda b: -b[2] * b[3]):
            plane[top + by:top + by + bh, left + bx:left + bx + bw] = value
        return plane


def _rows(text: str, table: str) -> list[Row]:
    """The table's rows, each checked: whole numbers, and a box that lies on an image of resX x resY."""
    lines = list(csv.reader(StringIO(text, newline="")))
    header = [c.strip() for c in lines[0]] if lines else []
    if any(header.count(c) != 1 for c in COLUMNS):
        raise ValueError(f"{table}: the header must name each of the columns {', '.join(COLUMNS)} once (one row "
                         f"per box: label, the box's top left corner x, y and its width and height in pixels of "
                         f"the JPEG named filename, and that JPEG's width resX and height resY), but it is {header}")
    col = [header.index(c) for c in COLUMNS]
    rows: list[Row] = []
    for line, cells in enumerate(lines[1:], start=2):
        if not cells:
            continue                        # a blank line
        if len(cells) != len(header):
            raise ValueError(f"{table} line {line}: {len(cells)} cells under a header of {len(header)}")
        label, *numbers = (cells[c].strip() for c in col)
        name = numbers.pop(4)
        try:
            x, y, w, h, res_x, res_y = (int(v) for v in numbers)
        except ValueError:
            raise ValueError(f"{table} line {line}: x, y, width, height, resX and resY must be whole numbers of "
                             f"pixels, got {numbers}") from None
        if w <= 0 or h <= 0 or x < 0 or y < 0 or x + w > res_x or y + h > res_y:
            raise ValueError(f"{table} line {line}: the box x {x}, y {y}, width {w}, height {h} of {name} is empty "
                             f"or does not lie on an image of resX {res_x} by resY {res_y}, with x, y read as its "
                             "top left corner; the tested table has no such row, so the file may count "
                             f"differently (x, y as the centre, say), which {NAME} does not read")
        rows.append((line, label, x, y, w, h, name, res_x, res_y))
    if not rows:
        raise ValueError(f"{table}: the table has a header and no row")
    return rows


def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def _open_planes(urls: list[str], p: dict, io: IO) -> Array:
    glob, canvas, planes, mode, classes = (p.get(k) for k in ("glob", "canvas", "planes", "boxes", "classes"))
    if p.get("axes") is not None:
        raise ValueError("params.axes belongs to a .npy array (one url); with the zip and the table the axes are zyx")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'STM_images/*.jpg', got {glob!r}")
    if canvas is not None and not _size(canvas):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if planes is not None and planes not in PLANES:
        raise ValueError(f"params.planes must be one of {PLANES}, got {planes!r}")
    if mode is not None and mode not in MODES:
        raise ValueError(f"params.boxes must be one of {MODES} (a box array) or absent (the images), got {mode!r}")
    if classes is not None:
        if mode != "semantic":
            raise ValueError("params.classes is for boxes: semantic only; boxes: instance numbers the rows of an "
                             "image and the images have no classes")
        if not (isinstance(classes, list) and classes and all(isinstance(c, str) and c for c in classes)
                and len(set(classes)) == len(classes)):
            raise ValueError(f"params.classes must be a list of distinct label values (strings), got {classes!r}")
    if any("::" in u for u in urls):
        raise ValueError("urls: the zip of JPEG images and then the CSV table of boxes, as plain urls; the images "
                         f"inside the zip go in params.glob. Got {urls}")
    try:
        z, f = _open_zip(urls[0], io)
    except BadZipFile as e:
        raise ValueError(f"{urls[0]} is not a zip ({e}); the first url is the zip of images, the table comes "
                         "second") from None
    if glob is None:
        raise ValueError("params.glob is required: the member name pattern of the images, such as "
                         f"'STM_images/*.jpg'; {urls[0]} has {_folders(z)}")
    # a name the directory lists twice is read as zipfile reads it, from its last entry
    infos = {i.filename: i for i in z.infolist() if not i.is_dir() and fnmatchcase(i.filename, glob)}
    if not infos:
        raise ValueError(f"no member of {urls[0]} matches params.glob {glob!r}; the zip has {_folders(z)}")
    names = sorted(infos)
    index: dict[str, int] = {}                  # file name -> its place among the glob's matches
    for k, n in enumerate(names):
        if index.setdefault(n.rpartition("/")[2], k) != k:
            raise ValueError(f"params.glob {glob!r} matches two members with the file name "
                             f"{n.rpartition('/')[2]!r}; the table names an image by its file name alone, so "
                             "anchor the glob at one folder")

    table = urls[1]
    rows = _rows(_text(table, io), table)
    missing = sorted({r[6] for r in rows} - set(index))
    if missing:
        raise ValueError(f"{table}: {sum(r[6] in missing for r in rows)} rows name {len(missing)} files that are "
                         f"not among the {len(index)} members params.glob {glob!r} matches in the zip, e.g. "
                         f"{missing[:5]}; the members are named like {sorted(index)[:3]}. Every row must belong to "
                         "an image the glob matches")
    named = {index[r[6]] for r in rows}
    offered = (f"params.glob matches {len(names)} images; {table} names {len(named)} of them in {len(rows)} rows "
               f"and has no row for {len(names) - len(named)}")
    if planes is None:
        raise ValueError(f"params.planes is required, one of {PLANES}: {offered}. 'named' is the images the table "
                         "names (an image array and its box arrays, plane for plane), 'unnamed' the others (images "
                         "only: nothing says they were annotated), 'all' every image, in member name order as "
                         "jpeg-zip-grey-canvas-glob-krokicki-91 presents them (a box plane of an image without a "
                         "row is then all 0, which does not mean that the image holds nothing)")
    if planes == "unnamed" and mode is not None:
        raise ValueError(f"params.planes 'unnamed' has no boxes, it is for the images alone: {offered}")
    chosen = [k for k in range(len(names))
              if planes == "all" or (k in named) == (planes == "named")]
    if not chosen:
        raise ValueError(f"params.planes {planes!r} leaves no image: {offered}")
    members = [names[k] for k in chosen]
    frames = _frames(z, f, [infos[n] for n in members], urls[0])
    place = {k: i for i, k in enumerate(chosen)}        # place among the glob's matches -> z plane

    # resX, resY must be the JPEG's own width and height: the boxes are placed by the image's size
    for line, _, _, _, _, _, name, res_x, res_y in rows:
        i = place.get(index[name])
        if i is not None and (frames[i][1], frames[i][0]) != (res_x, res_y):
            raise ValueError(f"{table} line {line}: resX {res_x}, resY {res_y}, but the frame header of "
                             f"{urls[0]}::{members[i]} gives a width of {frames[i][1]} and a height of "
                             f"{frames[i][0]}; the boxes of this row are counted on another grid than the JPEG's "
                             f"pixels, which {NAME} does not rescale")
    if canvas is None:
        raise ValueError("params.canvas is required: [height, width] of every plane; with params.planes "
                         f"{planes!r}, {_sizes(members, frames)}")
    H, W = canvas
    larger = [i for i, fr in enumerate(frames) if fr[0] > H or fr[1] > W]
    if larger:
        raise ValueError(f"{len(larger)} of the images are larger than params.canvas {H}x{W}, e.g. "
                         f"{members[larger[0]]} ({frames[larger[0]][0]}x{frames[larger[0]][1]}); "
                         f"{_sizes(members, frames)}. Nothing is cropped: give a canvas that holds them")
    if mode is None:
        return _Images(z, urls[0], members, frames, (H, W))

    found: dict[str, int] = {}
    for r in rows:
        found[r[1]] = found.get(r[1], 0) + 1
    labels = ", ".join(f"{c!r} ({n} rows)" for c, n in sorted(found.items()))
    if mode == "semantic":
        if classes is None:
            raise ValueError("params.classes is required with boxes: semantic: the table's label values in id "
                             f"order (a box is filled with the 1-based position of its label). {table} has: {labels}")
        unlisted = sorted(set(found) - set(classes))
        if unlisted:
            raise ValueError(f"{table}: label values {unlisted} are not in params.classes, so their boxes would "
                             f"have no id. The table has: {labels}")
    ids = {c: i for i, c in enumerate(classes or [], start=1)}
    boxes: list[list[Box]] = [[] for _ in chosen]
    for line, label, x, y, w, h, name, _, _ in rows:
        i = place[index[name]]                  # planes is named or all here: every row has a plane
        value = ids[label] if mode == "semantic" else len(boxes[i]) + 1
        if value > np.iinfo(BOX_DTYPE).max:
            raise ValueError(f"{table} line {line}: id {value} does not fit {BOX_DTYPE}")
        boxes[i].append((x, y, w, h, value))
    return _Boxes(frames, (H, W), boxes)


# ---- a .npy file of label ids ---------------------------------------------------------------------------------

NPY = b"\x93NUMPY"
MAX_HEADER = 10000          # bytes of header text; numpy's own limit for a header it parses
# format 3.0 has the layout of 2.0 (its header is UTF-8, for field names; a dtype with fields is refused below)
HEADERS = {(1, 0): np.lib.format.read_array_header_1_0, (2, 0): np.lib.format.read_array_header_2_0,
           (3, 0): np.lib.format.read_array_header_2_0}
LETTERS = "czyx"
DEFAULT_AXES = {2: "yx", 3: "zyx"}
IDS = np.dtype("uint32")    # what a float file's ids are presented as
LIMIT = 2.0 ** 32           # the first value uint32 does not hold; exact as float32 and as float64
# Selected stretches of the file that lie closer together than this are read as one stretch. `io` reads in
# blocks of this size, so a gap shorter than it holds no block that the stretches on either side do not need.
MERGE = 1 << 20


def _fits(ndim: int) -> list[str]:
    """Every axes string an array of `ndim` dimensions can be given: letters of czyx, each once, with y and x."""
    return ["".join(p) for p in permutations(LETTERS, ndim) if "y" in p and "x" in p]


class _Ids:
    """One `.npy` file of label ids. Read by range where `io.open` can (a plain url, a stored zip member),
    otherwise staged whole with `io.fetch` (a deflated member, a server without Range)."""
    voxel_size_nm = None        # an .npy file is its values and nothing else: no calibration

    def __init__(self, io: IO, url: str, axes: str | None):
        self._io, self._url = io, url
        self._path: Path | None = None
        try:
            with self._open() as fh:
                self._header(fh)
        except NeedsFetch:
            self._path = io.fetch(url)
            with self._open() as fh:
                self._header(fh)
        self.access = "chunk" if self._path is None else "file"
        self.shape = self._stored_shape
        self.axes = self._axes(axes)
        # A Fortran-ordered file is a C-ordered one of the reversed shape: its first axis varies fastest. It is
        # read as that, and each result is transposed back.
        self._order = self.axes[::-1] if self._fortran else self.axes       # the axes in the file's byte order
        self._dims = self.shape[::-1] if self._fortran else self.shape
        # _step[k]: the bytes one index of file axis k covers
        self._step = [self._stored.itemsize * int(np.prod(self._dims[k + 1:], dtype=object))
                      for k in range(len(self._dims))]

    def _open(self) -> BinaryIO:
        return self._path.open("rb") if self._path is not None else self._io.open(self._url)

    def _header(self, fh: BinaryIO) -> None:
        url = self._url
        head = fh.read(8)
        if head[:6] != NPY:
            what = " (a zip: with one url the file is a .npy of label ids; the zip of images takes the table as " \
                   "a second url)" if head[:2] == b"PK" else ""
            raise ValueError(f"{url} is not a .npy file: it starts {head!r}{what}")
        version = (head[6], head[7])
        if version not in HEADERS:
            raise ValueError(f"{url}: .npy format version {version[0]}.{version[1]}; {NAME} reads 1.0, 2.0 and 3.0")
        # the header's length field (2 bytes in 1.0, 4 after) and its text, read here and parsed from memory
        field = fh.read(2 if version == (1, 0) else 4)
        length = int.from_bytes(field, "little")
        if length > MAX_HEADER:
            raise ValueError(f"{url}: its .npy header says it is {length} bytes long; one of a bool, integer or "
                             f"float array is a few hundred, and more than {MAX_HEADER} is not read")
        text = fh.read(length)
        self._offset = 8 + len(field) + length
        try:
            shape, fortran, stored = HEADERS[version](BytesIO(field + text))
        except Exception as e:          # a damaged header, a dtype description numpy does not take
            raise ValueError(f"{url}: its .npy header does not parse: {type(e).__name__}: {e}") from None
        self._stored_shape = tuple(int(n) for n in shape)
        self._stored, self._fortran = np.dtype(stored), bool(fortran)
        self._holds = f"{self._stored} {self._stored_shape}"
        if self._stored.hasobject:
            raise ValueError(f"{url}: an object array ({self._holds}); its values are pickled, and nothing is "
                             "unpickled here")
        if self._stored.fields is not None or self._stored.kind not in "biuf":
            raise ValueError(f"{url}: dtype {self._holds}; {NAME} reads label ids stored as bool, integer or float")
        # ids stored as floats are presented as unsigned integers; integers and bools as stored (native byte order)
        self._float = self._stored.kind == "f"
        self.dtype = IDS if self._float else self._stored.newbyteorder("=")
        if not 2 <= len(self._stored_shape) <= 4 or 0 in self._stored_shape:
            raise ValueError(f"{url}: shape {self._stored_shape} ({self._stored}); {NAME} reads one non-empty "
                             "array of 2 to 4 dimensions (y and x, with z and c)")
        need = self._offset + self._stored.itemsize * int(np.prod(self._stored_shape, dtype=object))
        size = fh.seek(0, 2)
        if size < need:
            raise ValueError(f"{url}: the file is {size} bytes long, and the {self._holds} its header promises "
                             f"takes {need}: the file is cut short")

    def _axes(self, axes: str | None) -> str:
        """The array's axes: params.axes when given, else what the number of dimensions stands for."""
        n, fits = len(self.shape), _fits(len(self.shape))
        holds = f"{self._url} holds {self._holds}, {n} dimensions in the order stored"
        if axes is None:
            if n not in DEFAULT_AXES:
                raise ValueError(f"{holds}: an .npy file names no axis, and {NAME} takes 2-D as yx and 3-D as zyx "
                                 f"only. params.axes names the axes of this one, a letter per dimension: one of "
                                 f"{', '.join(fits)}")
            return DEFAULT_AXES[n]
        if not isinstance(axes, str) or axes not in fits:
            raise ValueError(f"params.axes {axes!r} does not fit: {holds}. params.axes is a letter per dimension "
                             f"out of {LETTERS}, each once, with y and x: one of {', '.join(fits)}"
                             + (f" (without the param: {DEFAULT_AXES[n]})" if n in DEFAULT_AXES else ""))
        return axes

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = [k for k in region if k not in self.axes]
        if unknown:
            raise ValueError(f"{self._url}: region names {unknown}, the array's axes are {self.axes!r}")
        sel = [region.get(a, slice(None)) for a in self._order]         # in the file's byte order
        picks: list[int | range] = []
        for k, (s, n) in enumerate(zip(sel, self._dims)):
            picks.append(range(n)[s])           # a range for a slice; for an int, IndexError when out of range
            if not isinstance(s, slice):
                sel[k] = picks[k]               # the index counted from the start, as a plain int
        if any(isinstance(p, range) and not len(p) for p in picks):     # an empty range, as numpy: nothing is read
            shape = tuple(len(p) for p in picks if isinstance(p, range))
            return np.empty(shape[::-1] if self._fortran else shape, self.dtype)
        # lo[k], hi[k]: the lowest and highest index picked along file axis k
        lo = [p if isinstance(p, int) else min(p[0], p[-1]) for p in picks]
        hi = [p if isinstance(p, int) else max(p[0], p[-1]) for p in picks]
        with self._open() as fh:
            out = self._block(fh, 0, self._offset, sel, picks, lo, hi)
        out = self._whole(np.asarray(out)) if self._float else np.array(out, dtype=self.dtype)
        return out.T if self._fortran else out

    def _whole(self, a: np.ndarray) -> np.ndarray:
        """Float values as ids: each a whole number that uint32 holds, or the read raises. A NaN fails every
        comparison, so it is refused with the fractions."""
        ok = (a >= 0) & (a < LIMIT) & (a == np.floor(a))
        if not ok.all():
            bad = np.unique(a[~ok])
            raise ValueError(f"{self._url}: a {self._holds} file read as label ids holds {int((~ok).sum())} values "
                             f"among the {a.size} read that are not whole numbers from 0 to {int(LIMIT) - 1}, e.g. "
                             f"{', '.join(repr(float(v)) for v in bad[:5])}. {NAME} presents floats as ids only "
                             "where every value is one; an array of measurements is a raw, read as stored by "
                             "npy-volume-i633")
        return a.astype(IDS)

    def _block(self, fh: BinaryIO, k: int, base: int, sel: list, picks: list, lo: list[int],
               hi: list[int]) -> np.ndarray:
        """What `sel[k:]` picks of the sub-array of file axes k and on that starts at byte `base`.

        The values one index of axis k covers lie together in the file, and of them the read needs the stretch from
        the first picked value to the last. Where the stretches of the picked indices lie close together (`MERGE`)
        they are read as one, from the first picked value of the first index to the last of the last, and cut in
        memory; where they lie far apart (one patch of each plane of a large volume), each index is read on its
        own, the same way one axis further in."""
        n = len(self._dims)
        if k == n:                      # every axis indexed by an int: one value
            fh.seek(base)
            return np.frombuffer(fh.read(self._stored.itemsize), self._stored)[0]
        pick, step = picks[k], self._step[k]
        if isinstance(pick, int):
            return self._block(fh, k + 1, base + pick * step, sel, picks, lo, hi)
        # the picked values of one index of axis k lie at [first, last) from that index's start
        first = sum(lo[j] * self._step[j] for j in range(k + 1, n))
        last = sum(hi[j] * self._step[j] for j in range(k + 1, n)) + self._stored.itemsize
        if k < n - 1 and step * abs(pick.step) - (last - first) >= MERGE:
            return np.stack([self._block(fh, k + 1, base + i * step, sel, picks, lo, hi) for i in pick])
        count = hi[k] - lo[k] + 1
        buffer = bytearray(count * step)        # indices lo..hi of axis k whole; only [first, ...last) is filled
        length = (count - 1) * step + last - first
        fh.seek(base + lo[k] * step + first)
        if fh.readinto(memoryview(buffer)[first:first + length]) != length:
            raise ValueError(f"{self._url}: the file ends before the {self._holds} its header promises is complete")
        block = np.frombuffer(buffer, self._stored).reshape((count, *self._dims[k + 1:]))
        block = block[(slice(None, None, abs(pick.step)), *sel[k + 1:])]
        return block[::-1] if pick.step < 0 else block


def open_array(src: Source, io: IO) -> Array:
    urls, p = list(src.urls), src.params
    if len(urls) == 2:
        return _open_planes(urls, p, io)
    if len(urls) != 1:
        raise ValueError(f"{NAME} takes one url, a .npy file of label ids, or two, the zip of JPEG images and then "
                         f"the CSV table of their boxes; got {len(urls)} urls")
    given = sorted(k for k in ("glob", "canvas", "planes", "boxes", "classes") if p.get(k) is not None)
    if given:
        raise ValueError(f"params {given} belong to the images and boxes, whose urls are the zip and then the CSV "
                         "table; one url is a .npy file of label ids, which takes params.axes only")
    if io.expand(urls[0]) != [urls[0]]:
        raise ValueError(f"{NAME} reads one .npy file per array, and {urls[0]} is a glob; name the file")
    return _Ids(io, urls[0], p.get("axes"))
