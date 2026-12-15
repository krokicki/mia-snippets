"""Crops of larger images, grey 8-bit PNGs in a zip, and for each the same-named 1-bit mask of the whole image,
cut to the crop's box: one crop per z plane, placed by a CSV table.

The deposit (Zenodo 15374443, liver spheroids) holds a crop around each spheroid at acquisition resolution and a
mask on the whole acquisition grid, but no image on that grid. The table has one row per image: its file name
(`location_in_bucket`), the acquisition size (`h`, `w`) and the spheroid's box as fractions of it (`xmin`, `xmax`,
`ymin`, `ymax`). A crop of height ch and width cw is centred on the box:

    top  = floor((ymin + ymax) / 2 * h - ch / 2)
    left = floor((xmin + xmax) / 2 * w - cw / 2)

and where that window passes the edge of the image the crop file holds 0. The README says how this was
established on every file. The crops array returns each crop file as it is. The masks array returns, for each
crop, the mask's pixels inside that window as 0/1, and 0 where the window is outside the image. Nothing is
resampled: a mask pixel and a crop pixel are the same pixel of the acquisition.

The planes are the table's rows of one acquisition size (`params.grid`), in the order of their file names, the
same for both arrays. Nothing is decoded at open; `read` decodes the files of the planes it is asked for.
"""
import csv
import math
from io import StringIO
from typing import BinaryIO, NamedTuple
from zipfile import BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 29               # a PNG's signature (8 bytes) and its IHDR chunk up to the interlace byte
PNG_COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
NAME = "location_in_bucket"                             # the table's column that holds a file's name
COLUMNS = (NAME, "h", "w", "xmin", "xmax", "ymin", "ymax")
OFFER_MAX = 40              # folders, sizes or names listed in an error
DTYPE = np.dtype("uint8")
Size = tuple[int, int]      # (height, width)


class _Row(NamedTuple):
    """One row of the table: an image's file name, its acquisition size and the box centre as fractions of it."""
    name: str
    grid: Size
    cy: float
    cx: float

    def corner(self, size: Size) -> Size:
        """(top, left) on the acquisition grid of a crop of `size`; either may be negative."""
        return (math.floor(self.cy * self.grid[0] - size[0] / 2), math.floor(self.cx * self.grid[1] - size[1] / 2))


class _Folder:
    """The files of one folder of one zip, by base name."""

    def __init__(self, zf: ZipFile, url: str, folder: str):
        self.zf, self.url, self.folder = zf, url, folder
        self.members: dict[str, ZipInfo] = {i.filename[len(folder) + 1:]: i for i in zf.infolist()
                                            if i.filename.startswith(folder + "/") and not i.is_dir()}

    def label(self, name: str) -> str:
        return f"{self.url}::{self.folder}/{name}"

    def head(self, name: str) -> tuple[int, int, int]:
        """(height, width, bit depth) of a grey PNG, from the start of the member; any other file raises."""
        with self.zf.open(self.members[name]) as member:        # raises for an encrypted member
            head = member.read(PNG_HEAD)
        return _ihdr(head, self.label(name))

    def pixels(self, name: str, size: Size, bits: int, what: str) -> np.ndarray:
        """The file decoded whole, (height, width) uint8; a file that is not a grey PNG of `size` and `bits` raises
        and says what it is and what was expected (`what`)."""
        data = self.zf.read(self.members[name])                 # zipfile inflates the member and checks its CRC
        height, width, depth = _ihdr(data, self.label(name))
        if (height, width) != size or depth != bits:
            raise ValueError(f"{self.label(name)} is a grey PNG of {height}x{width} (height x width), {depth} bits "
                             f"a sample; {what}")
        img = np.asarray(imagecodecs.png_decode(data))
        if img.shape != size or img.dtype != DTYPE:             # a transparent grey (tRNS) decodes with alpha
            raise ValueError(f"{self.label(name)}: a grey PNG of {height}x{width}, {depth} bits, decoded as "
                             f"{img.dtype} {img.shape}; this snippet reads grey PNGs without transparency only")
        return img


def _ihdr(head: bytes, name: str) -> tuple[int, int, int]:
    """(height, width, bit depth) from a PNG's IHDR; a file that is not a grey PNG raises."""
    if len(head) < PNG_HEAD or head[:8] != PNG or head[12:16] != b"IHDR":
        raise ValueError(f"{name} is not a PNG: its first bytes are {head[:8]!r}")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    bits, colour = head[24], head[25]
    if colour != 0:
        raise ValueError(f"{name} is a PNG of {PNG_COLOURS.get(colour, f'colour type {colour}')}, {bits} bits a "
                         "sample; this snippet reads grey PNGs only (colour type 0: 8-bit crops, 1-bit masks)")
    return height, width, bits


class _Stack:
    axes = "zyx"                # z is there for one row too: a stack of separate images in name order, not depth
    access = "plane"            # one file per z plane: any y/x region costs inflating and decoding that image
    voxel_size_nm = None        # neither the PNGs nor the table state a pixel size
    dtype = DTYPE

    def __init__(self, rows: list[_Row], crops: _Folder, size: Size):
        self._rows, self._crops, self._size = rows, crops, size
        self.shape = (len(rows), *size)
        self._last: tuple[int, np.ndarray] | None = None        # the last plane built: its patches share one decode

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._rows))[z])[idx].copy()   # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._rows))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self._size, DTYPE)[idx].shape), DTYPE)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._build(self._rows[k]))
        return self._last[1]

    def _build(self, row: _Row) -> np.ndarray:
        raise NotImplementedError

    def _other_size(self, row: _Row) -> str:
        grid, size = row.grid, self._size
        return (f"the crops of the rows with h, w = {grid[0]}, {grid[1]} are {size[0]}x{size[1]} (the first of "
                "them by name), 8 bits a sample, and an array has one shape")


class _Crops(_Stack):
    """The crop files as they are."""

    def _build(self, row: _Row) -> np.ndarray:
        return self._crops.pixels(row.name, self._size, 8, self._other_size(row))


class _Masks(_Stack):
    """For each crop, the pixels of the same-named mask inside the crop's window, as 0/1."""

    def __init__(self, rows: list[_Row], crops: _Folder, size: Size, masks: _Folder):
        super().__init__(rows, crops, size)
        self._masks = masks

    def _build(self, row: _Row) -> np.ndarray:
        height, width, bits = self._crops.head(row.name)        # the crop this plane is cut for: its header only
        if (height, width) != self._size or bits != 8:
            raise ValueError(f"{self._crops.label(row.name)} is a grey PNG of {height}x{width} (height x width), "
                             f"{bits} bits a sample; {self._other_size(row)}")
        (h, w), (ch, cw) = row.grid, self._size
        mask = self._masks.pixels(row.name, row.grid, 1, f"the table gives h, w = {h}, {w} for this image, and "
                                  "a mask is a 1-bit PNG on that grid")
        top, left = row.corner(self._size)
        ya, yb, xa, xb = max(top, 0), min(top + ch, h), max(left, 0), min(left + cw, w)
        plane = np.zeros(self._size, DTYPE)                     # 0 where the window is outside the image
        # libpng hands on a 1-bit sample as 0/1 or stretched to 0/255, by version: either way nonzero is the stored 1
        plane[ya - top:yb - top, xa - left:xb - left] = mask[ya:yb, xa:xb] != 0
        return plane


def _bytes(url: str, io: IO) -> bytes:
    try:
        with io.open(url) as fh:
            return fh.read()
    except NeedsFetch:
        return io.fetch(url).read_bytes()


def _zip(url: str, io: IO) -> ZipFile:
    """The zip's directory through `zipfile`, over range reads, or over the staged file where ranges won't do."""
    try:
        try:
            fh: BinaryIO = io.open(url)
            return ZipFile(fh)
        except NeedsFetch:                  # a deflated member of an outer zip, a server without Range
            return ZipFile(open(io.fetch(url), "rb"))
    except BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e}); the urls are the table (a url ending .csv) and the zips that "
                         "hold the crops and the masks") from e


def _number(text: str, column: str, where: str) -> float:
    try:
        value = float(text)
    except (TypeError, ValueError):
        value = math.nan
    if not math.isfinite(value):
        raise ValueError(f"{where}: column {column!r} holds {text!r}, not a number")
    return value


def _table(url: str, io: IO) -> list[_Row]:
    """The table's rows, each with the box centre it gives; a table without the columns, or a row whose numbers
    are no acquisition size and box, raises."""
    reader = csv.DictReader(StringIO(_bytes(url, io).decode("utf-8-sig"), newline=""))
    columns = list(reader.fieldnames or [])
    missing = [c for c in COLUMNS if c not in columns]
    if missing:
        raise ValueError(f"{url} has no column {', '.join(map(repr, missing))}. This snippet reads a table with the "
                         f"columns {', '.join(COLUMNS)} (the file name, the acquisition size and the box as "
                         f"fractions of it); this one has {len(columns)} columns: {', '.join(columns[:OFFER_MAX])}")
    rows: dict[str, _Row] = {}
    for n, record in enumerate(reader, start=2):
        name = (record[NAME] or "").strip()
        where = f"{url} line {n} ({name!r})"
        if not name or "/" in name:
            raise ValueError(f"{where}: column {NAME!r} must hold a file's base name")
        if name in rows:
            raise ValueError(f"{where}: the table has a second row for this file, and a file has one box")
        h, w, xmin, xmax, ymin, ymax = (_number(record[c], c, where) for c in COLUMNS[1:])
        if h < 1 or w < 1 or h != int(h) or w != int(w):
            raise ValueError(f"{where}: h, w = {record['h']}, {record['w']} is not an image size in pixels")
        if not (0 <= xmin < xmax <= 1 and 0 <= ymin < ymax <= 1):
            raise ValueError(f"{where}: the box xmin, xmax, ymin, ymax = {xmin}, {xmax}, {ymin}, {ymax} is not a "
                             "box in fractions of the image (0 <= min < max <= 1)")
        # the same arithmetic the placing was checked with on every file: (min + max) / 2, then times the size
        rows[name] = _Row(name, (int(h), int(w)), (ymin + ymax) / 2, (xmin + xmax) / 2)
    if not rows:
        raise ValueError(f"{url} has no rows")
    return [rows[name] for name in sorted(rows)]


def _grids(rows: list[_Row]) -> str:
    """The acquisition sizes of a table's rows, each as params.grid takes it, with its rows."""
    groups: dict[Size, list[str]] = {}
    for row in rows:
        groups.setdefault(row.grid, []).append(row.name)
    lines = [f"grid: [{h}, {w}] ({len(names)} rows; first: {names[0]})"
             for (h, w), names in sorted(groups.items(), key=lambda g: (-len(g[1]), g[0]))]
    more = [f"... ({len(lines)} sizes in all)"] if len(lines) > OFFER_MAX else []
    return "; ".join(lines[:OFFER_MAX] + more)


def _offer(zips: dict[str, ZipFile]) -> str:
    """What the zips hold, as file counts by folder and extension: an error's reader chooses a folder from it."""
    out = []
    for url, zf in zips.items():
        counts: dict[str, dict[str, int]] = {}
        for info in zf.infolist():
            if info.is_dir():
                continue
            folder, _, base = info.filename.rpartition("/")
            ext = "." + base.rpartition(".")[2] if "." in base.lstrip(".") else "(no extension)"
            by_ext = counts.setdefault(folder or "(top level)", {})
            by_ext[ext] = by_ext.get(ext, 0) + 1
        lines = [f"{folder!r}: " + ", ".join(f"{n} {ext}" for ext, n in sorted(by_ext.items()))
                 for folder, by_ext in sorted(counts.items())]
        more = [f"... ({len(lines)} folders in all)"] if len(lines) > OFFER_MAX else []
        out.append(f"{url} holds " + "; ".join(lines[:OFFER_MAX] + more))
    return ". ".join(out)


def _folder(param: str, value: object, zips: dict[str, ZipFile], rows: list[_Row], table: str) -> _Folder:
    """The folder a param names, in the one zip that has it, holding a file for every row; else an error that
    says what the zips hold."""
    if not isinstance(value, str) or not value.strip("/"):
        raise ValueError(f"params.{param} must be the folder, inside one of the zips, of the files named in the "
                         f"table's {NAME} column, e.g. 'images_labeled_cropped_0.2', got {value!r}. {_offer(zips)}")
    name = value.strip("/")
    found = [f for f in (_Folder(zf, url, name) for url, zf in zips.items()) if f.members]
    if len(found) != 1:
        raise ValueError(f"params.{param} {value!r} is a folder of " + ("none" if not found else "several")
                         + f" of the zips; it must be a folder of one. {_offer(zips)}")
    missing = [row.name for row in rows if row.name not in found[0].members]
    if missing:
        raise ValueError(f"{len(missing)} of the {len(rows)} rows of {table} that make this array name a file that "
                         f"{found[0].url} does not hold under params.{param} {name + '/'!r} (which holds "
                         f"{len(found[0].members)} files, e.g. {next(iter(found[0].members))!r}); the first: "
                         + ", ".join(missing[:5]) + f". {_offer(zips)}")
    return found[0]


def _path(url: str) -> str:
    return url.partition("?")[0].partition("#")[0].lower()


def open_array(src: Source, io: IO) -> Array:
    crops_folder, masks_folder, grid = (src.params.get(k) for k in ("crops", "masks", "grid"))
    if grid is not None and not (isinstance(grid, list) and len(grid) == 2 and all(
            isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in grid)):
        raise ValueError(f"params.grid must be [h, w], the acquisition size of the rows to read as the table gives "
                         f"it, two positive whole numbers, got {grid!r}")
    tables = [u for u in src.urls if _path(u).endswith(".csv")]
    zip_urls = [u for u in src.urls if u not in tables]
    if len(tables) != 1 or not zip_urls or len(set(zip_urls)) != len(zip_urls):
        raise ValueError("the urls must be one table, a url ending .csv, and the zips that hold the crops and (for "
                         f"the masks array) the masks, each once; got {len(tables)} url(s) ending .csv and "
                         f"{len(zip_urls)} other(s): {', '.join(src.urls) or 'none'}")
    rows = _table(tables[0], io)
    if grid is None and len({row.grid for row in rows}) > 1:
        raise ValueError(f"the {len(rows)} rows of {tables[0]} are of several acquisition sizes (columns h, w) and "
                         "their crops differ in size with them, and an array has one shape. Bind one array per "
                         f"size with params.grid, the same for a raw and its label: {_grids(rows)}")
    if grid is not None:
        chosen = [row for row in rows if list(row.grid) == grid]
        if not chosen:
            raise ValueError(f"params.grid {grid} is the acquisition size (h, w) of no row of {tables[0]}. Its "
                             f"rows are: {_grids(rows)}")
        rows = chosen
    zips = {url: _zip(url, io) for url in zip_urls}
    crops = _folder("crops", crops_folder, zips, rows, tables[0])
    height, width, bits = crops.head(rows[0].name)      # the array's shape: the first crop's header
    if bits != 8:
        raise ValueError(f"{crops.label(rows[0].name)} is a grey PNG of {bits} bits a sample; the crops this "
                         "snippet reads are of 8 (params.crops names the folder of the crops, params.masks that of "
                         f"the masks). {_offer(zips)}")
    if height % 2 or width % 2:
        raise ValueError(f"{crops.label(rows[0].name)} is {height}x{width} (height x width); how a crop is placed "
                         "on its image was established for crops of even height and width only (see the README), "
                         "so this snippet does not place it")
    size = (height, width)
    for row in rows:        # arithmetic only: every crop's window must hold a part of its image
        (top, left), (h, w) = row.corner(size), row.grid
        if top >= h or left >= w or top + height <= 0 or left + width <= 0:
            raise ValueError(f"{tables[0]} ({row.name!r}): a {height}x{width} crop centred on the row's box lies "
                             f"outside the {h}x{w} image, so the box is not this crop's")
    if masks_folder is None:
        return _Crops(rows, crops, size)
    masks = _folder("masks", masks_folder, zips, rows, tables[0])
    if masks.url == crops.url and masks.folder == crops.folder:
        raise ValueError(f"params.masks and params.crops both name {crops.folder + '/'!r}; params.masks is the "
                         f"folder of the 1-bit masks of the whole images. {_offer(zips)}")
    h, w, bits = masks.head(rows[0].name)               # the first mask's header: a wrong folder fails at open
    if (h, w) != rows[0].grid or bits != 1:
        raise ValueError(f"{masks.label(rows[0].name)} is a grey PNG of {h}x{w} (height x width), {bits} bits a "
                         f"sample; the table gives h, w = {rows[0].grid[0]}, {rows[0].grid[1]} for this image, and "
                         f"a mask is a 1-bit PNG on that grid. {_offer(zips)}")
    return _Masks(rows, crops, size, masks)
