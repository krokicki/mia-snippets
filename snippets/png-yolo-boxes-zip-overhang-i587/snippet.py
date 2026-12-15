"""A YOLO detection set in one zip (`<dir>/images/<stem>.png` with `<dir>/labels/<stem>.txt`) whose PNG images
have one shape and whose box tables hold boxes that reach past their image and rows without area: the images, one
per z plane, or (with `params.boxes`) the boxes of their label tables painted on the same planes.

The one url names the zip. `params.glob` is a pattern over its member names that picks the images, and the box
table of `<dir>/images/<stem>.png` is `<dir>/labels/<stem>.txt`: one row per box, `class x_center y_center width
height`, the four numbers as fractions of the image width and height. A raw and its label given the same `glob`
hold the same images in the same order (member name order).

Everything about the tables is settled at open, which reads every table of the matched images and the first
image's header (the grid; nothing is decoded):

- a box that reaches past its image is clipped to it, and `params.overhang` is the largest number of pixels by
  which any box of the array does. Open raises on another number, with how many boxes overhang, in how many
  tables, by how many pixels, and the furthest ones;
- a row whose width or height is 0 covers no pixel and is left out, the other rows keeping their row numbers,
  and `params.zero_area_rows` is how many such rows the tables hold. Open raises on another number and lists
  every one.

A label plane is painted from the rows read at open on the grid of the first image; reading it costs its own
image's header (33 bytes of the PNG, held against that grid), never the image.
"""
import math
import re
from collections import Counter
from fnmatch import fnmatchcase
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
LABEL_ONLY = ("classes", "overhang", "zero_area_rows")
SHOWN = 12              # folders, files, class ids or overhanging boxes listed in an error before it is cut
ROWS_SHOWN = 100        # ... and rows without area: all of them, short of a table set that is mostly such rows
ID_MAX = 65535          # the boxes are uint16
EDGE = 1e-6             # pixels: a box edge this close to a pixel boundary is on it (the fractions are rounded)
PNG = b"\x89PNG\r\n\x1a\n"
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
HEAD = 33               # a PNG's signature and IHDR chunk
BLOCK = 1 << 20         # io.open caches a remote file in blocks of this size; a short read costs each a request
LONG = 32 * BLOCK       # the longest single read of the read-ahead: it is held in memory once
SLACK = 1024            # bytes allowed for a member's local header beyond its name
HINT = 1 << 16          # bytes of a class file in the zip that an error about params.classes looks at

Head = tuple[int, int, int]                         # Y, X, samples (1 grey, 3 RGB)
Row = tuple[int, float, float, float, float]        # class id, x_center, y_center, width, height
Box = tuple[int, int, int, int, int, int, int]      # -area, row number, x0, y0, x1, y1, class id: as painted
Over = tuple[int, str, int, int, int, int, int, int]    # px past the edge, table, row number, x0, x1, y0, y1, class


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
    """(the zip at `url`, the range-backed file it is read through or None when it is on disk). Read by range when
    it can be, else staged whole (a server without Range)."""
    try:
        try:
            f = io.open(url)
            return ZipFile(f), None if _on_disk(f) else f
        except NeedsFetch:      # raised by the first read of a server that ignores Range
            return ZipFile(io.fetch(url)), None
    except BadZipFile:
        raise ValueError(f"{url} is not a zip file; the url names the zip that holds the images and their "
                         "labels, and params.glob the images inside it") from None


def _read_ahead(f: BinaryIO, zf: ZipFile, members: list[str]) -> None:
    """Read, in long reads, the parts of the remote zip that reading `members` will ask for: each from its local
    header to the end of its data. `io` caches a file in 1 MiB blocks and asks for each missing block of a short
    read in a request of its own, while one read over several blocks is one request (to 8 MiB); a host that
    limits requests (Zenodo) is slow at the former. Members are joined where less than a block lies between
    them, so no block is read that the member reads would not read: the tables of a labels/ folder, which lie
    together in the zip, are one read."""
    size = f.seek(0, 2)
    spans: list[list[int]] = []
    for info in sorted((zf.getinfo(m) for m in members), key=lambda i: i.header_offset):
        start = info.header_offset
        end = min(size, start + 30 + len(info.filename.encode()) + SLACK + info.compress_size)
        if spans and start - spans[-1][1] <= BLOCK:
            spans[-1][1] = max(spans[-1][1], end)
        else:
            spans.append([start, end])
    for start, end in spans:
        for at in range(start, end, LONG):
            f.seek(at)
            f.read(min(LONG, end - at))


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


def _tables(zf: ZipFile, url: str, images: list[str], tables: list[str], classes: list[str]) -> list[list[Row]]:
    """The rows of each image's table, every row checked and its class id held against `classes`."""
    out = [_rows(zf.read(t), f"{url}::{t}") for t in tables]        # zipfile inflates a member and checks its CRC
    ids = Counter(row[0] for rows in out for row in rows)
    if any(i >= len(classes) for i in ids):
        raise ValueError(f"params.classes names {len(classes)} class(es), ids 0..{len(classes) - 1}, but the "
                         f"tables of these {len(images)} images hold class ids "
                         f"{_cut([f'{i} ({n} boxes)' for i, n in sorted(ids.items())])}; params.classes is the "
                         f"class names in id order from 0{_class_hint(zf)}")
    return out


def _edges(row: Row, ny: int, nx: int) -> tuple[int, int, int, int]:
    """x0, x1, y0, y1 of a box on an image `ny` high and `nx` wide, before clipping: its edges `(centre -+ size
    / 2) * image size` moved outwards to pixel boundaries, so that it covers every pixel it touches."""
    _, xc, yc, w, h = row
    return (math.floor((xc - w / 2) * nx + EDGE), math.ceil((xc + w / 2) * nx - EDGE),
            math.floor((yc - h / 2) * ny + EDGE), math.ceil((yc + h / 2) * ny - EDGE))


def _placed(url: str, tables: list[str], rows: list[list[Row]], ny: int, nx: int,
            ) -> tuple[list[list[Box]], list[str], list[Over]]:
    """(the boxes of each table as they are painted, the rows without area, the boxes that reach past the image).
    A row whose width or height is 0 gets no box; every other box is clipped to the image and must keep a pixel
    on it."""
    placed: list[list[Box]] = []
    flat: list[str] = []
    over: list[Over] = []
    for table, table_rows in zip(tables, rows):
        boxes: list[Box] = []
        for i, row in enumerate(table_rows, 1):
            if row[3] == 0 or row[4] == 0:
                flat.append(f"{table} row {i} (class {row[0]}, x_center {row[1]}, y_center {row[2]}, width "
                            f"{row[3]}, height {row[4]})")
                continue
            x0, x1, y0, y1 = _edges(row, ny, nx)
            past = max(-x0, x1 - nx, -y0, y1 - ny)
            if past > 0:
                over.append((past, table, i, x0, x1, y0, y1, row[0]))
            x0, x1, y0, y1 = max(x0, 0), min(x1, nx), max(y0, 0), min(y1, ny)
            if not (x0 < x1 and y0 < y1):
                raise ValueError(f"{url}::{table} row {i} (class {row[0]}, x_center {row[1]}, y_center {row[2]}, "
                                 f"width {row[3]}, height {row[4]}) has no pixel on its image, {nx} wide and "
                                 f"{ny} high, though its width and height are not 0")
            boxes.append((-(x1 - x0) * (y1 - y0), i, x0, y0, x1, y1, row[0]))
        placed.append(sorted(boxes))
    return placed, flat, over


def _declared(overhang: int | None, zero_area_rows: int | None, tables: list[str], rows: list[list[Row]],
              flat: list[str], over: list[Over], ny: int, nx: int) -> list[str]:
    """What params.zero_area_rows and params.overhang say against what the tables hold: a sentence for each that
    is another number, with the rows or boxes it is about and the number to set."""
    total = sum(len(table_rows) for table_rows in rows)
    wrong = []
    if len(flat) != (zero_area_rows or 0):
        wrong.append(f"params.zero_area_rows is {zero_area_rows!r}, but the {len(tables)} tables hold {len(flat)} "
                     f"row(s) with a width or a height of 0, among {total} rows"
                     + (f": {_cut(flat, ROWS_SHOWN)}" if flat else "")
                     + ". Such a row is a box without area: it covers no pixel and is left out, the other rows "
                     f"keeping their row numbers. Set params.zero_area_rows to {len(flat)} to say that these are "
                     "left out" + ("" if flat else " (or drop it)"))
    most = max((o[0] for o in over), default=0)
    if most != (overhang or 0):
        by_px = Counter(o[0] for o in over)
        worst = [f"{table} row {i} (class {cls}) by {past} px: pixel edges x {x0}..{x1}, y {y0}..{y1}"
                 for past, table, i, x0, x1, y0, y1, cls in sorted(over, key=lambda o: (-o[0], o[1], o[2]))]
        wrong.append(f"params.overhang is {overhang!r}, but {len(over)} of the {total} rows, in "
                     f"{len({o[1] for o in over})} of the {len(tables)} tables, reach past their image ({nx} wide "
                     f"and {ny} high, x 0..{nx}, y 0..{ny}), by {most} px at most"
                     + (f" (px past the edge: boxes) {_cut([f'{px}: {n}' for px, n in sorted(by_px.items())], 40)}"
                        f". The furthest: {_cut(worst)}" if over else "")
                     + f". Such a box is clipped to its image. Set params.overhang to {most}, the largest "
                     "overhang of these tables in pixels, to say that they are clipped"
                     + ("" if over else " (or drop it)"))
    return wrong


class _Stack:
    """One image per z plane. Images: axes zcyx (RGB) or zyx (grey), uint8. Boxes: zyx, uint16."""

    def __init__(self, zf: ZipFile, remote: BinaryIO | None, url: str, images: list[str], first: Head,
                 boxes: list[list[Box]] | None, mode: str | None) -> None:
        self._zf, self._remote, self._url, self._images = zf, remote, url, images
        self._yx, self._samples, self._boxes, self._mode = first[:2], first[2], boxes, mode
        self._heads: dict[int, Head] = {0: first}
        self._colour = boxes is None and first[2] == 3
        self._last: tuple[int, np.ndarray] | None = None    # the last plane made: its c planes are read in turn
        self.axes = "z" + ("c" if self._colour else "") + "yx"
        self.shape = (len(images),) + ((3,) if self._colour else ()) + self._yx
        self.dtype = np.dtype("uint8" if boxes is None else "uint16")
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
            self._last = (k, self._decoded(k) if self._boxes is None else self._painted(k))
        return self._last[1]

    def _where(self, k: int) -> str:
        return f"{self._url}::{self._images[k]}"

    def _measured(self, k: int) -> Head:
        """Image k's (Y, X, samples) from its header, held against the first image's, which is the array's."""
        if k not in self._heads:
            self._heads[k] = _head(self._zf, self._images[k], self._where(k))
        ny, nx, samples = self._heads[k]
        if (ny, nx) != self._yx:
            raise ValueError(f"{self._where(k)} is {ny}x{nx} (Y x X) and the first image ({self._images[0]}) "
                             f"{self._yx[0]}x{self._yx[1]}: this snippet reads images of one shape, and it "
                             "measured the boxes of every table on the first image's grid. Narrow params.glob to "
                             "the images of one shape")
        if self._boxes is None and samples != self._samples:
            raise ValueError(f"{self._where(k)} has {samples} sample(s) a pixel and the first image "
                             f"({self._images[0]}) {self._samples}: an array holds grey or RGB images, not both. "
                             "Narrow params.glob to one kind")
        return ny, nx, samples

    def _data(self, name: str) -> bytes:
        """Member `name` inflated, its CRC checked by zipfile. A remote zip is first read in one long read from the
        member's local header to its end, which `io` asks for in a request or two; zipfile's own reads (the
        header, then the data) would cost the header's block a request of its own."""
        if self._remote is not None:
            _read_ahead(self._remote, self._zf, [name])
        return self._zf.read(name)

    def _decoded(self, k: int) -> np.ndarray:
        """Image k as (Y, X) or (3, Y, X)."""
        ny, nx, samples = self._measured(k)
        a = np.asarray(imagecodecs.png_decode(self._data(self._images[k])))
        want = (ny, nx) + ((3,) if samples == 3 else ())
        if a.dtype != np.uint8 or a.shape != want:
            raise ValueError(f"{self._where(k)}: decoded as {a.dtype} {a.shape}, its header says uint8 {want}")
        return np.moveaxis(a, 2, 0) if a.ndim == 3 else a

    def _painted(self, k: int) -> np.ndarray:
        """The boxes of image k on its plane, as open placed them: clipped to the image, rows without area left
        out, largest first, so the smaller of two that overlap is on top (file order breaks ties). instance: the
        1-based row number in the table; semantic: class id + 1. 0 is background. The image's own header is read
        (not the image): its shape must be the one the boxes were placed on."""
        self._measured(k)
        out = np.zeros(self._yx, np.uint16)
        for _, i, x0, y0, x1, y1, cls in self._boxes[k]:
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


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, mode, classes, count = (p.get(k) for k in ("glob", "boxes", "classes", "count"))
    overhang, zero_area_rows = p.get("overhang"), p.get("zero_area_rows")
    if len(src.urls) != 1 or _member(src.urls[0]):
        raise ValueError(f"the urls must be one url that names the zip, got {list(src.urls)}; the pattern for the "
                         "images inside it goes in params.glob (e.g. 'train/images/*.png'), not after `::`")
    url = src.urls[0]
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
    for key, value in (("overhang", overhang), ("zero_area_rows", zero_area_rows)):
        if value is not None and not (_whole(value) and value >= 0):
            raise ValueError(f"params.{key} must be a whole number from 0, got {value!r}")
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
    if mode is None:
        return _Stack(zf, remote, url, images, _head(zf, images[0], f"{url}::{images[0]}"), None, None)
    if classes is None:
        raise ValueError("params.boxes needs params.classes: the class names in class id order, the first is "
                         f"id 0 (the tables hold ids only){_class_hint(zf)}")
    found = set(names)
    tables = [_table_name(n) for n in images]
    if missing := [n for n, t in zip(images, tables) if t is None or t not in found]:
        raise ValueError(f"{len(missing)} of the {len(images)} images have no box table in {url} "
                         f"(<dir>/labels/<stem>.txt for <dir>/images/<stem>.png): {_cut(missing)}. An image "
                         "without boxes has an empty table; this snippet does not take a missing one for it")
    if remote is not None:
        _read_ahead(remote, zf, tables)
    rows = _tables(zf, url, images, tables, classes)
    first = _head(zf, images[0], f"{url}::{images[0]}")     # the grid of every plane: boxes are measured on it
    placed, flat, over = _placed(url, tables, rows, first[0], first[1])
    if wrong := _declared(overhang, zero_area_rows, tables, rows, flat, over, first[0], first[1]):
        raise ValueError(f"{url}, the tables of the {len(images)} images matching {glob!r}: " + " ALSO: ".join(wrong))
    return _Stack(zf, remote, url, images, first, placed, mode)
