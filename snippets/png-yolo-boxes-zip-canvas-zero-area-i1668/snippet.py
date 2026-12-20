"""A YOLO detection set in one zip (`<dir>/images/<stem>.png` with `<dir>/labels/<stem>.txt`) whose PNG images
differ in height and width under names that do not tell them, and whose box tables may hold rows without area:
the images, one per z plane, or (with `params.boxes`) the boxes of their label tables painted on the same planes.

The one url names the zip. `params.glob` is a pattern over its member names that picks the images, and the box
table of `<dir>/images/<stem>.png` is `<dir>/labels/<stem>.txt`: one row per box, `class x_center y_center width
height`, the four numbers as fractions of the image width and height. A raw and its label given the same `glob`
hold the same images in the same order (member name order).

An array has one shape. `params.canvas: [Y, X]` gives every plane that shape: each image, and its boxes, sits
unchanged at the top left of its plane and the rest is 0. With it open reads the first image's header at most
(it says grey or RGB); an image is measured when its plane is read, and one larger than the canvas raises there.

Without it `open_array` measures: it reads the header of every matched PNG (nothing is decoded) and, when the
images differ, raises with every shape, how many images have it and the smallest canvas that holds them all. A
header costs the 1 MiB block of the zip it lies in, and the blocks are asked for in the order they lie in the
zip, adjacent ones in one request. Where the job's byte cap ends that before the last image, the error says how
many images were measured and the canvas that holds those, as `params.measured: [N, Y, X]`, with which the next
open goes on from image N.

A row of a table whose width or height is 0 covers no pixel and is left out, the other rows keeping their row
numbers; `params.zero_area_rows` is how many such rows the tables hold, and open, which reads every table,
raises on another number and lists every one.
"""
import math
import re
from collections import Counter
from fnmatch import fnmatchcase
from io import BufferedReader
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, BudgetExceeded, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
LABEL_ONLY = ("classes", "zero_area_rows")
SHOWN = 12              # folders, files or class ids listed in an error before it is cut
SHAPES_SHOWN = 40       # ... and shapes
ROWS_SHOWN = 100        # ... and rows without area: all of them, short of a table set that is mostly such rows
ID_MAX = 65535          # the boxes are uint16
EDGE = 1e-6             # pixels: a box edge this close to a pixel boundary is on it (the fractions are rounded)
PNG = b"\x89PNG\r\n\x1a\n"
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
HEAD = 33               # a PNG's signature and IHDR chunk
BLOCK = 1 << 20         # io keeps a remote file in blocks of this size: the least a read of any length costs
BUFFER = 1 << 14        # a remote zip is read through a buffer of this size: a member's local header and the
#                         start of its data are one read of the zip, in one block unless they lie across two
LONG = 32 * BLOCK       # the longest single read of the zip: it is held in memory once
SLACK = 1024            # bytes allowed for a member's local header beyond its name
BATCH = 256             # images whose headers are asked for at once when the images are measured
HINT = 1 << 16          # bytes of a class file in the zip that an error about params.classes looks at

Head = tuple[int, int, int]                         # Y, X, samples (1 grey, 3 RGB)
Row = tuple[int, float, float, float, float]        # class id, x_center, y_center, width, height
Span = tuple[int, int]                              # bytes [start, end) of the zip


def _cut(items: list[str], shown: int = SHOWN) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items)} in all)" if len(items) > shown else "")


def _on_disk(f: BinaryIO) -> bool:
    """Whether `f` is a file of this machine (a zip `io` holds whole), not one read by range requests."""
    try:
        f.fileno()
        return True
    except OSError:
        return False


def _open_zip(url: str, io: IO) -> tuple[ZipFile, BinaryIO | None]:
    """(the zip at `url`, the buffered range-backed file it is read through or None when it is on disk). Read by
    range when it can be, else staged whole (a server without Range)."""
    try:
        try:
            f = io.open(url)
            if _on_disk(f):
                return ZipFile(f), None
            remote = BufferedReader(f, BUFFER)      # zipfile's reads of a few bytes then cost one read of a block
            return ZipFile(remote), remote
        except NeedsFetch:      # raised by the first read of a server that ignores Range
            return ZipFile(io.fetch(url)), None
    except BadZipFile:
        raise ValueError(f"{url} is not a zip file; the url names the zip that holds the images and their "
                         "labels, and params.glob the images inside it") from None


def _span(info: ZipInfo, lead: int) -> Span:
    """The bytes of the zip that reading the first `lead` bytes of a member's data asks for: from its local
    header on, a whole buffer at least."""
    return info.header_offset, info.header_offset + max(BUFFER, 30 + len(info.filename.encode()) + SLACK
                                                        + min(info.compress_size, lead))


def _ahead(io: IO, f: BinaryIO, url: str, spans: list[Span]) -> None:
    """Have `io` hold the 1 MiB blocks of the remote zip under `spans`, so that the member reads to come cost no
    request. `io` asks for a short read's missing block in a request of its own, and a host that limits requests
    (Zenodo: 133 a minute) is slow at that; here adjacent blocks are one request (to 8 MiB) and, where `io` has
    `read_many`, four requests run at once. No block is read that the member reads would not read. Spans that
    touch or overlap are joined first: the tables of a labels/ folder, which lie together, are one read."""
    size = f.seek(0, 2)
    joined: list[list[int]] = []
    for start, end in sorted(spans):
        if joined and start <= joined[-1][1]:
            joined[-1][1] = max(joined[-1][1], end)
        else:
            joined.append([start, min(end, size)])
    many = getattr(io, "read_many", None)       # a harness pinned before read_many has none (SPEC §2)
    if many is not None:
        many([(url, at, min(end, at + LONG)) for start, end in joined for at in range(start, end, LONG)])
        return
    blocks = sorted({b for start, end in joined for b in range(start // BLOCK, (end - 1) // BLOCK + 1)})
    runs: list[list[int]] = []
    for b in blocks:
        if runs and b == runs[-1][1]:
            runs[-1][1] = b + 1
        else:
            runs.append([b, b + 1])
    for first, last in runs:
        for at in range(first * BLOCK, min(last * BLOCK, size), LONG):
            f.seek(at)
            f.read(min(LONG, last * BLOCK - at))


def _head(zf: ZipFile, name: str, where: str) -> Head:
    """(Y, X, samples) of member `name` from its IHDR chunk, the first 33 bytes of the PNG. Nothing is decoded."""
    with zf.open(name) as fh:
        data = fh.read(HEAD)
    if data[:8] != PNG:
        raise ValueError(f"{where} is not a PNG (it starts {data[:8]!r}); this snippet reads PNG images only")
    if len(data) < HEAD or data[12:16] != b"IHDR":
        raise ValueError(f"{where}: a PNG that does not start with an IHDR chunk")
    nx, ny, bits, kind = (int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big"), data[24], data[25])
    if bits != 8 or kind not in (0, 2) or not (ny and nx):
        raise ValueError(f"{where}: a {bits}-bit {KINDS.get(kind, f'colour type {kind}')} PNG of {ny}x{nx} "
                         "(Y x X); this snippet reads 8-bit grey and 8-bit RGB PNGs (no palette, alpha or 16-bit)")
    return ny, nx, 3 if kind == 2 else 1


def _table_name(image: str) -> str | None:
    """`<dir>/labels/<stem>.txt` for `<dir>/images/<stem>.<ext>`: the last `images` folder of the path becomes
    `labels` (the rule Ultralytics loads a set by). None for an image that is under no `images` folder."""
    parts = image.split("/")
    if "images" not in parts[:-1]:
        return None
    parts[len(parts) - 2 - parts[-2::-1].index("images")] = "labels"
    parts[-1] = (parts[-1].rpartition(".")[0] or parts[-1]) + ".txt"
    return "/".join(parts)


def _rows(data: bytes, where: str) -> list[Row]:
    """The rows of a YOLO box table, in file order (blank lines are not rows); [] for an empty file (an image
    without boxes). Every row is checked: five fields, a whole class id, a centre on the image and a width and a
    height that are fractions of it. A width or height of 0 passes here: the row has a row number."""
    try:
        text = data.removeprefix(b"\xef\xbb\xbf").decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{where}: not a text file, so not a YOLO box table") from None
    rows: list[Row] = []
    for n, line in enumerate(text.splitlines(), 1):
        fields = line.split()
        if not fields:
            continue
        if len(fields) != 5 or not re.fullmatch(r"\d+", fields[0]):
            raise ValueError(f"{where} line {n}: {line[:80]!r} is not a YOLO box row 'class x_center y_center "
                             f"width height' ({len(fields)} fields; a row with more numbers is a polygon or an "
                             "oriented box, which this snippet does not read)")
        try:
            xc, yc, w, h = (float(v) for v in fields[1:])
        except ValueError:
            raise ValueError(f"{where} line {n}: {line[:80]!r} has a field that is not a number") from None
        if not (0 <= xc <= 1 and 0 <= yc <= 1 and 0 <= w <= 1 and 0 <= h <= 1):     # NaN and inf fail here too
            raise ValueError(f"{where} line {n}: {line[:80]!r} is not a box in fractions of its image: the centre "
                             "must lie in 0..1 and width and height in 0..1. Numbers above 1 are pixels, which "
                             "this snippet does not read")
        rows.append((int(fields[0]), xc, yc, w, h))
    if len(rows) > ID_MAX:
        raise ValueError(f"{where}: {len(rows)} boxes do not fit uint16 ids")
    return rows


def _class_hint(zf: ZipFile) -> str:
    """What the zip's own class file says (a `classes.txt`, or a .yaml with an `nc` or a `names` key, as a YOLO
    set's `data.yaml` is), for an error about params.classes: untrusted text, cut."""
    found = [i.filename for i in zf.infolist()
             if i.filename.rpartition("/")[2] == "classes.txt" or i.filename.lower().endswith((".yaml", ".yml"))]
    for name in sorted(found, key=lambda n: (n.count("/"), n))[:SHOWN]:
        with zf.open(name) as fh:
            text = fh.read(HINT).decode("utf-8", "replace")
        lines = [" ".join(line.split()) for line in text.splitlines()]
        lines = [line for line in lines if line and not line.startswith("#")]
        if not name.endswith("classes.txt"):        # from the first of the keys on: `names` may fill several lines
            at = [k for k, line in enumerate(lines) if re.match(r"(nc|names)\s*:", line)]
            lines = lines[at[0]:] if at else []
        if lines:
            said = "".join(c if c.isprintable() else "?" for c in "; ".join(lines)[:300])
            return f"; {name} in the zip says: {said}"
    return "; the zip holds no classes.txt and no .yaml with nc or names that would name them"


def _tables(io: IO, zf: ZipFile, remote: BinaryIO | None, url: str, images: list[str], classes: list[str],
            zero_area_rows: int | None) -> list[list[Row]]:
    """The rows of each image's table: every row checked, its class id held against `classes`, and the number of
    rows without area against `zero_area_rows`."""
    names = set(zf.namelist())
    tables = [_table_name(n) for n in images]
    if missing := [n for n, t in zip(images, tables) if t is None or t not in names]:
        raise ValueError(f"{len(missing)} of the {len(images)} images have no box table in {url} "
                         f"(<dir>/labels/<stem>.txt for <dir>/images/<stem>.png): {_cut(missing)}. An image "
                         "without boxes has an empty table; this snippet does not take a missing one for it")
    infos = [zf.getinfo(t) for t in tables]
    if remote is not None:
        _ahead(io, remote, url, [_span(info, info.compress_size) for info in infos])
    out: list[list[Row]] = [[] for _ in tables]
    for k in sorted(range(len(tables)), key=lambda k: infos[k].header_offset):      # as they lie: the buffer serves
        out[k] = _rows(zf.read(tables[k]), f"{url}::{tables[k]}")      # zipfile inflates a member, checks its CRC
    ids = Counter(row[0] for rows in out for row in rows)
    if any(i >= len(classes) for i in ids):
        raise ValueError(f"params.classes names {len(classes)} class(es), ids 0..{len(classes) - 1}, but the "
                         f"tables of these {len(images)} images hold class ids "
                         f"{_cut([f'{i} ({n} boxes)' for i, n in sorted(ids.items())])}; params.classes is the "
                         f"class names in id order from 0{_class_hint(zf)}")
    flat = [f"{table} row {i} (class {row[0]}, x_center {row[1]}, y_center {row[2]}, width {row[3]}, height "
            f"{row[4]})" for table, rows in zip(tables, out) for i, row in enumerate(rows, 1)
            if row[3] == 0 or row[4] == 0]
    if len(flat) != (zero_area_rows or 0):
        raise ValueError(f"{url}, the tables of the {len(images)} images: params.zero_area_rows is "
                         f"{zero_area_rows!r}, but the {len(tables)} tables hold {len(flat)} row(s) with a width "
                         f"or a height of 0, among {sum(ids.values())} rows"
                         + (f": {_cut(flat, ROWS_SHOWN)}" if flat else "")
                         + ". Such a row is a box without area: it covers no pixel and is left out, the other "
                         f"rows keeping their row numbers. Set params.zero_area_rows to {len(flat)} to say that "
                         "these are left out" + ("" if flat else " (or drop it)"))
    return out


def _shapes(heads: list[Head]) -> str:
    """The shapes among `heads` with how many images have each, the most frequent first."""
    count = Counter((ny, nx) for ny, nx, _ in heads)
    return _cut([f"[{ny}, {nx}] ({n} image{'s' if n > 1 else ''})"
                 for (ny, nx), n in sorted(count.items(), key=lambda s: (-s[1], s[0]))], SHAPES_SHOWN)


def _measure(io: IO, zf: ZipFile, remote: BinaryIO | None, url: str, images: list[str], done: int,
             ) -> tuple[dict[int, Head], BudgetExceeded | None]:
    """The header of every image from the `done`-th on, in the order the members lie in the zip (the order in
    which their blocks are adjacent), by index into `images`; and the error of the job's byte cap, when it ended
    the reading before the last image: the headers read until then are kept, a whole number of the order."""
    infos = [zf.getinfo(n) for n in images]
    order = sorted(range(len(images)), key=lambda k: infos[k].header_offset)
    heads: dict[int, Head] = {}
    try:
        for at in range(done, len(order), BATCH):
            batch = order[at:at + BATCH]
            if remote is not None:
                try:
                    _ahead(io, remote, url, [_span(infos[k], HEAD) for k in batch])
                except BudgetExceeded:      # what fitted is held: the headers below are read until one does not
                    pass
            for k in batch:
                heads[k] = _head(zf, images[k], f"{url}::{images[k]}")
    except BudgetExceeded as cap:
        return heads, cap
    return heads, None


class _Stack:
    """One image per z plane. Images: axes zcyx (RGB) or zyx (grey), uint8. Boxes: zyx, uint16."""

    def __init__(self, zf: ZipFile, remote: BinaryIO | None, url: str, images: list[str], heads: dict[int, Head],
                 yx: tuple[int, int], samples: int, rows: list[list[Row]] | None, mode: str | None) -> None:
        self._zf, self._remote, self._url, self._images, self._heads = zf, remote, url, images, heads
        self._yx, self._samples, self._rows, self._mode = yx, samples, rows, mode
        self._colour = rows is None and samples == 3
        self._last: tuple[int, np.ndarray] | None = None    # the last plane made: its c planes are read in turn
        self.axes = "z" + ("c" if self._colour else "") + "yx"
        self.shape = (len(images),) + ((3,) if self._colour else ()) + yx
        self.dtype = np.dtype("uint8" if rows is None else "uint16")
        self.voxel_size_nm = None       # a box table has none, and a PNG's pHYs chunk is not read
        self.access = "plane"           # one file per plane: any y/x region costs that whole image

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._images))[z])[inner]      # IndexError out of range, like numpy
        planes = [self._plane(k)[inner] for k in range(len(self._images))[z]]
        if planes:
            return np.stack(planes)
        return np.zeros((0,) + np.zeros(self.shape[1:], bool)[inner].shape, self.dtype)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._decoded(k) if self._rows is None else self._painted(k))
        return self._last[1]

    def _where(self, k: int) -> str:
        return f"{self._url}::{self._images[k]}"

    def _measured(self, k: int) -> Head:
        """Image k's (Y, X, samples), from its header when open did not read it, held against the array."""
        if k not in self._heads:
            self._heads[k] = _head(self._zf, self._images[k], self._where(k))
        ny, nx, samples = self._heads[k]
        if ny > self._yx[0] or nx > self._yx[1]:
            both = [max(ny, self._yx[0]), max(nx, self._yx[1])]
            raise ValueError(f"{self._where(k)} is {ny}x{nx} (Y x X), larger than params.canvas "
                             f"{list(self._yx)}: the canvas must hold every image, so at least {both}. Open "
                             "without params.canvas to have every image's shape read and the canvas named")
        if self._rows is None and samples != self._samples:
            raise ValueError(f"{self._where(k)} has {samples} sample(s) a pixel and the first image "
                             f"({self._images[0]}) {self._samples}: an array holds grey or RGB images, not both. "
                             "Narrow params.glob to one kind")
        return ny, nx, samples

    def _data(self, name: str) -> bytes:
        """Member `name` inflated, its CRC checked by zipfile. A remote zip is first read in one long read from the
        member's local header to its end, which `io` asks for in a request or two; zipfile's own reads (the
        header, then the data) would cost the header's block a request of its own."""
        info = self._zf.getinfo(name)
        if self._remote is not None:
            self._remote.seek(info.header_offset)
            self._remote.read(30 + len(info.filename.encode()) + SLACK + info.compress_size)
        return self._zf.read(name)

    def _decoded(self, k: int) -> np.ndarray:
        """Image k at the top left of a plane (Y, X) or (3, Y, X)."""
        ny, nx, samples = self._measured(k)
        a = np.asarray(imagecodecs.png_decode(self._data(self._images[k])))
        want = (ny, nx) + ((3,) if samples == 3 else ())
        if a.dtype != np.uint8 or a.shape != want:
            raise ValueError(f"{self._where(k)}: decoded as {a.dtype} {a.shape}, its header says uint8 {want}")
        a = np.moveaxis(a, 2, 0) if a.ndim == 3 else a
        if (ny, nx) == self._yx:
            return a
        out = np.zeros(a.shape[:-2] + self._yx, np.uint8)
        out[..., :ny, :nx] = a
        return out

    def _painted(self, k: int) -> np.ndarray:
        """The boxes of image k on its plane, on that image's own grid (its header is read, not the image). A
        box covers every pixel it touches: its edges `(centre -+ size / 2) * image size` are moved outwards to
        pixel boundaries, then clipped to the image. A row whose width or height is 0 is left out (open counted
        them). Largest first, so the smaller of two that overlap is on top (file order breaks ties). instance:
        the 1-based row number in the table; semantic: class id + 1. 0 is background and the plane beyond the
        image."""
        ny, nx, _ = self._measured(k)
        boxes = []
        for i, (cls, xc, yc, w, h) in enumerate(self._rows[k], 1):
            if w == 0 or h == 0:
                continue
            x0, x1 = max(math.floor((xc - w / 2) * nx + EDGE), 0), min(math.ceil((xc + w / 2) * nx - EDGE), nx)
            y0, y1 = max(math.floor((yc - h / 2) * ny + EDGE), 0), min(math.ceil((yc + h / 2) * ny - EDGE), ny)
            if not (x0 < x1 and y0 < y1):
                raise ValueError(f"{self._url}::{_table_name(self._images[k])} row {i} (class {cls}, x_center "
                                 f"{xc}, y_center {yc}, width {w}, height {h}): x {x0}..{x1}, y {y0}..{y1} has no "
                                 f"pixel on its image, {nx} wide and {ny} high, though its width and height are "
                                 "not 0")
            boxes.append((-(x1 - x0) * (y1 - y0), i, x0, y0, x1, y1, cls))
        out = np.zeros(self._yx, np.uint16)
        for _, i, x0, y0, x1, y1, cls in sorted(boxes):
            out[y0:y1, x0:x1] = i if self._mode == "instance" else cls + 1
        return out


def _folders(names: list[str]) -> str:
    """The folders of a zip that hold PNG members, with how many: what params.glob chooses from."""
    count = Counter(n.rpartition("/")[0] + "/" for n in names if n.lower().endswith(".png"))
    if not count:
        return "the zip holds no .png member"
    return "the zip's folders with .png members: " + _cut([f"{d} ({n})" for d, n in sorted(count.items())])


def _member(url: str) -> str:
    """The zip member a url names after `::` in its path, '' when it names none."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return "" if at < 0 else url[at + 2:]


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _checked(p: dict, urls: list[str]) -> None:
    """The params that can be judged without the zip; each refusal says what the param is."""
    canvas, mode, classes, count, measured = (p.get(k) for k in ("canvas", "boxes", "classes", "count", "measured"))
    if len(urls) != 1 or _member(urls[0]):
        raise ValueError(f"the urls must be one url that names the zip, got {urls}; the pattern for the images "
                         "inside it goes in params.glob (e.g. 'train/images/*.png'), not after `::`")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2
                                   and all(_whole(n) and n > 0 for n in canvas)):
        raise ValueError(f"params.canvas must be [Y, X] in pixels, got {canvas!r}")
    if measured is not None and not (isinstance(measured, list) and len(measured) == 3
                                     and all(_whole(n) and n > 0 for n in measured)):
        raise ValueError(f"params.measured must be [N, Y, X] as an open without params.canvas named it (the N "
                         f"images it measured and the height and width that hold them), got {measured!r}")
    if measured is not None and canvas is not None:
        raise ValueError("params.measured goes with an open without params.canvas, which reads the headers of "
                         "the images that are left and names the canvas; with params.canvas no image is "
                         "measured at open, so drop one of the two")
    if mode is not None and mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (for the label array; none for the images), "
                         f"got {mode!r}")
    if mode is None and (given := [k for k in LABEL_ONLY if p.get(k) is not None]):
        raise ValueError(f"params.{' and params.'.join(given)} belong to the array of boxes: set params.boxes to "
                         f"one of {BOX_MODES}, or leave them out for the array of images")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names in class id order, got {classes!r}")
    if count is not None and not (_whole(count) and count > 0):
        raise ValueError(f"params.count must be the number of images, a whole number above 0, got {count!r}")
    if (zero := p.get("zero_area_rows")) is not None and not (_whole(zero) and zero >= 0):
        raise ValueError(f"params.zero_area_rows must be a whole number from 0, got {zero!r}")


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    _checked(p, list(src.urls))
    glob, canvas, mode, classes, count = (p.get(k) for k in ("glob", "canvas", "boxes", "classes", "count"))
    measured = p.get("measured")
    url = src.urls[0]
    zf, remote = _open_zip(url, io)
    names = [n for n in zf.namelist() if not n.endswith("/")]
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be a pattern over the zip's member names that picks the images, such "
                         f"as 'train/images/*.png', got {glob!r}; {_folders(names)}")
    images = sorted(n for n in names if fnmatchcase(n, glob))
    if not images:
        raise ValueError(f"no member of {url} matches params.glob {glob!r}; {_folders(names)}")
    if count is not None and len(images) != count:
        raise ValueError(f"params.glob {glob!r} matches {len(images)} members of {url}, not params.count {count}; "
                         f"{_folders(names)}")
    if measured is not None and measured[0] >= len(images):
        raise ValueError(f"params.measured {measured} says {measured[0]} images were measured, but params.glob "
                         f"{glob!r} matches {len(images)}: it is [N, Y, X] as an open of this zip with this glob "
                         "and no params.canvas named it, N being below the number of images")
    rows = None
    if mode is not None:
        if classes is None:
            raise ValueError("params.boxes needs params.classes: the class names in class id order, the first is "
                             f"id 0 (the tables hold ids only){_class_hint(zf)}")
        rows = _tables(io, zf, remote, url, images, classes, p.get("zero_area_rows"))
    if canvas is not None:      # the first image says grey or RGB; the others are measured when they are read
        yx = (canvas[0], canvas[1])
        if mode is not None:
            return _Stack(zf, remote, url, images, {}, yx, 0, rows, mode)
        first = _head(zf, images[0], f"{url}::{images[0]}")
        stack = _Stack(zf, remote, url, images, {0: first}, yx, first[2], None, None)
        stack._measured(0)      # a first image larger than the canvas raises here
        return stack
    done, held = (measured[0], measured[1:]) if measured is not None else (0, [0, 0])
    heads, cap = _measure(io, zf, remote, url, images, done)
    found = list(heads.values())
    hold = [max([held[0]] + [h[0] for h in found]), max([held[1]] + [h[1] for h in found])]
    if mode is None and len({h[2] for h in found}) > 1:
        grey = [images[k] for k in sorted(heads) if heads[k][2] == 1]
        raise ValueError(f"the {len(found)} images matching {glob!r} whose headers were read mix grey and RGB "
                         f"PNGs, and an array has one number of samples; the {len(grey)} grey ones: {_cut(grey)}. "
                         "Narrow params.glob to one kind")
    seen = (f"The shapes, [Y, X], of the {len(found)} measured by this open: {_shapes(found)}" if done or cap
            else f"The shapes, [Y, X]: {_shapes(found)}")
    if cap is not None:
        if not found:
            raise cap
        raise BudgetExceeded(
            f"{url}: the job's byte cap ended the reading of the PNG headers after {done + len(found)} of the "
            f"{len(images)} images matching {glob!r} (a header costs the 1 MiB block of the zip it lies in; they "
            f"are read in the order the members lie in the zip). Those {done + len(found)} are held by {hold} "
            f"([Y, X]). Open again with params.measured: [{done + len(found)}, {hold[0]}, {hold[1]}], the same "
            "glob and no params.canvas: the headers of the images that are left are read then, and the open "
            f"that reads the last one names params.canvas. {seen}. ({cap})") from cap
    if done or len({h[:2] for h in found}) > 1:
        many = (f"have {len({h[:2] for h in found})} shapes" if not done else
                f"are all measured ({done} by params.measured {measured}, {len(found)} by this open)")
        raise ValueError(f"the {len(images)} images matching {glob!r} {many} and an array has one shape: set "
                         f"params.canvas to {hold} ([Y, X]), the smallest canvas that holds them all, on the raw "
                         "and on its labels" + (", and drop params.measured" if done else "") + "; each image "
                         "and its boxes then sit at the top left of a plane of that shape, 0 beyond the image. "
                         f"{seen}")
    first = heads[0]
    return _Stack(zf, remote, url, images, heads, first[:2], first[2], rows, mode)
