"""8 bit colour JPEG images chosen from the members of one zip, one image per z plane (`zcyx`, c being red, green,
blue); or, with `params.points`, the points of each of those images marked on its grid (`zyx`).

A points file is headerless text with one line per point, `x y class`: three whole numbers separated by spaces, x
the pixel column and y the pixel row of the image, class a class id from 0. It belongs to the image with the same
file name (without folders and extension): `Label/12.txt` to `Dataset/12.jpg`. The label is 0 where there is no
point and class id + 1 at a point's pixel, so class 0 is not the background. The files do not say whether the first
pixel is 0 or 1, so a label takes `params.origin`, and without it the error states the ranges of x and y beside the
images' width and height.

Only some of the images have a points file, and a points file may be empty (0 bytes) beside an image full of
cells. So `params.tiles` (a pattern over points files) chooses the images by name, an empty file choosing none,
and `params.size` those of one height and width: nothing is padded, cropped or resampled. A raw and its label take
the same `images`, `tiles`, `size` and `count`, so plane k of both is the same image.

`open_array` reads the zip's directory and the JPEG frame header of every image chosen by name, and for a label
its points files. `read` inflates and decodes the images of the planes it is asked for.
"""
import re
import struct
import zlib
from collections import Counter
from collections.abc import Callable
from fnmatch import fnmatchcase
from typing import BinaryIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "jpeg-zip-xy-class-points-i1570"
JPEG = b"\xff\xd8"
STEP = 16384                # bytes of a member read at a time until its JPEG frame header is found
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
GAP = 1 << 20               # headers closer together than io's 1 MiB blocks are read in one request ...
RUN = 64 << 20              # ... of at most this many bytes
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
ROW = re.compile(r"\s*(-?\d{1,9})\s+(-?\d{1,9})\s+(-?\d{1,9})\s*", re.ASCII)
SHOWN = 60                  # folders listed in an error before it is cut
NAMED = 8                   # file names listed in an error before it is cut

Tile = tuple[str, str, int, int]            # (name, image member, height, width)
Points = tuple[np.ndarray, np.ndarray, np.ndarray]      # (column, row, label value) of every point of one tile


def _stem(member: str) -> str:
    """A member's file name without its folders and its extension: what joins a points file to its image."""
    leaf = member.rpartition("/")[2]
    return leaf.rpartition(".")[0] or leaf


def _cut(items: list[str], shown: int = NAMED) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items)} in all)" if len(items) > shown else "")


def _folders(names: list[str]) -> str:
    """What a zip offers a pattern: its folders, with the number and the extensions of the files directly in each."""
    count: dict[str, Counter] = {}
    for n in names:
        folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
        leaf = n.rpartition("/")[2]
        count.setdefault(folder, Counter())["." + leaf.rpartition(".")[2] if "." in leaf else "no extension"] += 1
    shown = [f"{folder} ({', '.join(f'{k} {ext}' for ext, k in sorted(exts.items()))})"
             for folder, exts in sorted(count.items())]
    return "; ".join(shown[:SHOWN]) + (f"; ... ({len(shown)} folders)" if len(shown) > SHOWN else "")


def _open_zip(url: str, io: IO) -> tuple[ZipFile, BinaryIO]:
    """The zip at `url` and the file it is read through: by range when it can be (a plain URL, a stored member of
    an outer zip), else staged whole (a deflated member of an outer zip)."""
    try:
        f = io.open(url)
    except NeedsFetch:
        f = open(io.fetch(url), "rb")
    try:
        return ZipFile(f), f
    except BadZipFile:
        f.close()
        raise ValueError(f"{url} is not a zip file; the url names the zip that holds the images and their points "
                         "files, and params.images, params.tiles and params.points the files inside it") from None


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


def _frame(data: bytes, name: str) -> tuple[int, int] | None:
    """(height, width) from the segments before the scan of the JPEG that starts with `data`; None when `data`
    ends before the frame header. Nothing is decoded. 8 bit images of three components are read."""
    if data[:2] != JPEG:
        raise ValueError(f"{name} is not a JPEG (starts {data[:8]!r}); {NAME} reads JPEG images, so params.images "
                         "must match JPEGs only")
    pos, orientation = 2, None
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            raise ValueError(f"{name}: not a JPEG segment at byte {pos}")
        marker = data[pos + 1]
        if marker == 0xFF:                                          # a fill byte before the marker
            pos += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:        # markers without a length
            pos += 2
            continue
        if marker in (0xD9, 0xDA):                                  # the end or a scan: no frame header before it
            raise ValueError(f"{name}: a JPEG without a frame header before its image data")
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        if marker in SOF:
            if pos + 10 > len(data):
                return None
            depth, height, width, parts = struct.unpack(">BHHB", data[pos + 4:pos + 10])
            if not (height and width):
                raise ValueError(f"{name}: its JPEG frame header gives {height} x {width} (height x width)")
            if depth != 8 or parts != 3:
                kind = {1: "grey", 3: "colour", 4: "four-component (CMYK)"}.get(parts, f"{parts}-component")
                raise ValueError(f"{name}: a {depth} bit {kind} JPEG; {NAME} reads 8 bit colour JPEGs (three "
                                 "components), as red, green, blue")
            if orientation not in (None, 0, 1):
                raise ValueError(f"{name}: Exif orientation {orientation}, so the stored pixels are not the picture "
                                 "as it is shown, and the points files do not say which of the two their x and y "
                                 "are in; this snippet does not guess")
            return height, width
        if marker == 0xE1 and orientation is None:
            if pos + 2 + length > len(data):
                return None
            if data[pos + 4:pos + 10] == b"Exif\x00\x00":
                orientation = _orientation(data[pos + 10:pos + 2 + length])
        pos += 2 + max(length, 2)
    return None


def _size(at: Callable[[int, int], bytes], info: ZipInfo, name: str) -> tuple[int, int]:
    """(height, width) of a JPEG member, from as much of its start as holds its frame header, inflated if need be;
    `at(pos, n)` gives n bytes of the zip."""
    local = at(info.header_offset, 30)
    if len(local) != 30 or local[:4] != b"PK\x03\x04":
        raise ValueError(f"{name}: the zip has no local file header where its directory says")
    if info.flag_bits & 1:
        raise ValueError(f"{name} is encrypted")
    if info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
        raise ValueError(f"{name}: zip compression method {info.compress_type}; stored and deflated members are read")
    name_len, extra_len = struct.unpack("<2H", local[26:30])
    start = info.header_offset + 30 + name_len + extra_len
    inflate = zlib.decompressobj(-15) if info.compress_type == ZIP_DEFLATED else None
    taken, data = 0, b""
    while taken < info.compress_size:
        piece = at(start + taken, min(STEP, info.compress_size - taken))
        if not piece:
            break
        taken += len(piece)
        try:
            data += inflate.decompress(piece) if inflate else piece
        except zlib.error as e:
            raise ValueError(f"{name}: the member does not inflate ({e})") from None
        frame = _frame(data, name) if data else None
        if frame is not None:
            return frame
    raise ValueError(f"{name}: a JPEG that ends before its frame header" if data else f"{name} is empty, not a JPEG")


def _sizes_of(f: BinaryIO, infos: list[ZipInfo], url: str) -> list[tuple[int, int]]:
    """(height, width) of each JPEG member. Members that lie close together in the zip are read in one piece (io
    reads in 1 MiB blocks whatever is asked, and a request for a long run is cheaper than one per member)."""
    span = {id(i): 30 + 2 * len(i.filename.encode()) + SLACK + STEP for i in infos}
    sizes: dict[int, tuple[int, int]] = {}
    order = sorted(infos, key=lambda i: i.header_offset)
    k = 0
    while k < len(order):
        start = order[k].header_offset
        end, j = start + span[id(order[k])], k + 1
        while j < len(order) and order[j].header_offset - end < GAP and order[j].header_offset - start < RUN:
            end, j = max(end, order[j].header_offset + span[id(order[j])]), j + 1
        f.seek(start)
        run = f.read(end - start)       # short at the end of the zip

        def at(pos: int, n: int, start: int = start, run: bytes = run) -> bytes:
            if start <= pos and pos + n <= start + len(run):
                return run[pos - start:pos - start + n]
            f.seek(pos)                 # a long extra field, or a frame header beyond the first STEP bytes
            return f.read(n)

        for info in order[k:j]:
            sizes[id(info)] = _size(at, info, f"{url}::{info.filename}")
        k = j
    return [sizes[id(i)] for i in infos]


def _rows(data: bytes, name: str) -> np.ndarray:
    """The points of one file as (N, 3) whole numbers x, y, class; blank lines are passed over."""
    rows = []
    for k, line in enumerate(data.decode("utf-8-sig", "replace").splitlines(), 1):
        if not line.strip():
            continue
        m = ROW.fullmatch(line)
        if m is None:
            raise ValueError(f"{name} line {k}: {line[:80]!r} is not a point 'x y class', three whole numbers "
                             "separated by spaces (x the pixel column, y the pixel row, class a class id)")
        rows.append((int(m[1]), int(m[2]), int(m[3])))
    return np.array(rows, np.int64).reshape(-1, 3)


def _paint(points: Points, h: int, w: int, radius: int) -> np.ndarray:
    """The plane of one tile: 0, and a point's value at its pixel, or on every pixel within `radius` of it that has
    no nearer point (of two points equally near, the one earlier in the file is kept)."""
    cols, rows, values = points
    out = np.zeros((h, w), np.uint8)
    if radius == 0:
        out[rows, cols] = values        # points of one pixel have one value: open has checked it
        return out
    best = np.full((h, w), radius * radius + 1, np.int64)       # squared distance to the nearest point so far
    for c, r, v in zip(cols.tolist(), rows.tolist(), values.tolist()):      # in file order: only a nearer one replaces
        ya, yb, xa, xb = max(r - radius, 0), min(r + radius + 1, h), max(c - radius, 0), min(c + radius + 1, w)
        d2 = (np.arange(ya, yb)[:, None] - r) ** 2 + (np.arange(xa, xb)[None, :] - c) ** 2
        nearer = d2 < best[ya:yb, xa:xb]
        best[ya:yb, xa:xb][nearer] = d2[nearer]
        out[ya:yb, xa:xb][nearer] = v
    return out


class _Tiles:
    """One image per z plane: its red, green and blue samples (`zcyx`), or its points painted on its grid (`zyx`).
    The last plane made is kept, so the patches and c planes of one image cost one decoding."""
    access = "plane"            # one file per z plane: any y/x region costs decoding that whole image
    voxel_size_nm = None        # nothing in the files states a pixel size (README: Limits)
    dtype = np.dtype("uint8")

    def __init__(self, z: ZipFile, url: str, tiles: list[Tile], points: list[Points] | None, radius: int):
        self._z, self._url, self._tiles, self._points, self._radius = z, url, tiles, points, radius
        h, w = tiles[0][2:]
        self.axes, self.shape = ("zcyx", (len(tiles), 3, h, w)) if points is None else ("zyx", (len(tiles), h, w))
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._tiles))[z])[idx].copy()     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._tiles))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            h, w = self.shape[-2:]
            self._last = (k, self._image(k) if self._points is None else _paint(self._points[k], h, w, self._radius))
        return self._last[1]

    def _image(self, k: int) -> np.ndarray:
        """Image k decoded, as (3, height, width): red, green, blue as libjpeg gives them."""
        member = self._tiles[k][1]
        name = f"{self._url}::{member}"
        data = self._z.read(member)             # zipfile inflates the member and checks its CRC
        if data[:2] != JPEG:
            raise ValueError(f"{name} is not a JPEG (starts {data[:8]!r})")
        a = np.asarray(imagecodecs.jpeg_decode(data))
        if a.shape != (*self.shape[-2:], 3) or a.dtype != self.dtype:
            raise ValueError(f"{name} decoded as {a.dtype} {list(a.shape)}, but its header said an 8 bit colour "
                             f"image of {list(self.shape[-2:])} (height, width)")
        return np.ascontiguousarray(np.moveaxis(a, 2, 0))


def _glob(value: object, key: str, example: str) -> str | None:
    if value is not None and (not isinstance(value, str) or not value):
        raise ValueError(f"params.{key} must be a member name pattern such as {example!r}, got {value!r}")
    return value


def _sizes(tiles: list[Tile]) -> str:
    """What the tiles offer params.size: each height and width, how many tiles have it and the first of them."""
    groups: dict[tuple[int, int], list[Tile]] = {}
    for t in tiles:
        groups.setdefault(t[2:4], []).append(t)
    return "; ".join(f"{len(g)} of {h}x{w} (size: [{h}, {w}], the first is {g[0][1]})"
                     for (h, w), g in sorted(groups.items(), key=lambda item: (-len(item[1]), item[0])))


def _choose(z: ZipFile, f: BinaryIO, url: str, params: dict) -> tuple[list[Tile], list[str]]:
    """The tiles of the array, in the order of their image member names, and the zip's file names."""
    images, tiles = _glob(params.get("images"), "images", "Dataset/*.jpg"), \
        _glob(params.get("tiles"), "tiles", "Label/*.txt")
    size, count = params.get("size"), params.get("count")
    if size is not None and not (isinstance(size, list) and len(size) == 2
                                 and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in size)):
        raise ValueError(f"params.size must be [height, width], two positive whole numbers, got {size!r}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    names = [n for n in z.namelist() if not n.endswith("/")]
    if images is None:
        raise ValueError("params.images is required: the member name pattern of the images, such as "
                         f"'*/Dataset/*.jpg'; {url} has {_folders(names)}")
    by_name: dict[str, str] = {}
    for member in sorted(n for n in names if fnmatchcase(n, images)):
        other = by_name.setdefault(_stem(member), member)
        if other != member:
            raise ValueError(f"params.images {images!r} matches two files named {_stem(member)!r}, {other} and "
                             f"{member}; a points file belongs to the image of its name, so the pattern must choose "
                             "the images of one folder and one extension")
    if not by_name:
        raise ValueError(f"no member of {url} matches params.images {images!r}; the zip has {_folders(names)}")
    said = f"params.images {images!r} matches {len(by_name)} images"
    if tiles is not None:
        matched = sorted(n for n in names if fnmatchcase(n, tiles))
        if not matched:
            raise ValueError(f"no member of {url} matches params.tiles {tiles!r}; the zip has {_folders(names)}")
        if lost := [n for n in matched if _stem(n) not in by_name]:
            raise ValueError(f"params.tiles {tiles!r} matches {len(lost)} files whose name is no image's, e.g. "
                             f"{lost[0]}: {said}, the first {next(iter(by_name.values()))}")
        empty = [n for n in matched if z.getinfo(n).file_size == 0]
        wanted = {_stem(n) for n in matched if z.getinfo(n).file_size}
        by_name = {stem: member for stem, member in by_name.items() if stem in wanted}
        said += (f", params.tiles {tiles!r} {len(matched)} files" + (
            f", of which {len(empty)} are empty (0 bytes) and choose no image: "
            f"{_cut([n.rpartition('/')[2] for n in empty])}" if empty else ""))
        if not by_name:
            raise ValueError(f"params.tiles chooses no image: {said}")
    members = list(by_name.values())
    found = [(stem, member, *hw) for (stem, member), hw
             in zip(by_name.items(), _sizes_of(f, [z.getinfo(m) for m in members], url))]
    chosen = [t for t in found if size is None or list(t[2:4]) == size]
    if not chosen:
        raise ValueError(f"params.size {size} is the height and width of none of the {len(found)} images that "
                         f"params.images and params.tiles choose; they are: {_sizes(found)}")
    if len({t[2:4] for t in chosen}) > 1:
        raise ValueError(f"the {len(chosen)} images that params.images and params.tiles choose are of several sizes "
                         f"(height x width), and an array has one: {_sizes(chosen)}. Set params.size to one of them, "
                         "one binding entry per size; nothing is padded or resampled")
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but params.images, params.tiles and params.size choose "
                         f"{len(chosen)} images: {said}; those chosen by name are {_sizes(found)}")
    return chosen, names


def _points(z: ZipFile, url: str, names: list[str], tiles: list[Tile], params: dict, radius: int) -> list[Points]:
    """The points of every tile, read from the one file that params.points matches for it."""
    points, classes = _glob(params.get("points"), "points", "Label/*.txt"), params.get("classes")
    origin = params.get("origin")
    if not (isinstance(classes, list) and 0 < len(classes) <= 255 and len(set(map(str, classes))) == len(classes)
            and all(isinstance(c, str) and c for c in classes)):
        raise ValueError("params.classes is required with params.points: the class names in the order of the class "
                         "ids in the points files' third column (at most 255, each once), e.g. ['normal_cell', "
                         f"'macrocyte', 'microcyte'] for ids 0, 1, 2; got {classes!r}")
    files: dict[str, list[str]] = {}
    for n in sorted(names):
        if fnmatchcase(n, points):
            files.setdefault(_stem(n), []).append(n)
    if not files:
        raise ValueError(f"no member of {url} matches params.points {points!r}; the zip has {_folders(names)}")
    matched = f"it matches files in {_folders([n for group in files.values() for n in group])}"
    if without := [t for t in tiles if t[0] not in files]:
        raise ValueError(f"{len(without)} of the array's {len(tiles)} images have no points file under params.points "
                         f"{points!r}, e.g. {url}::{without[0][1]} ({matched}). Choose the images that have one with "
                         "params.tiles, in the raw as well: the same pattern, or one that matches these files' names")
    if several := [t for t in tiles if len(files[t[0]]) > 1]:
        raise ValueError(f"{len(several)} of the array's {len(tiles)} images have several points files under "
                         f"params.points {points!r}, e.g. {', '.join(files[several[0][0]])}; a label is one file "
                         f"per image, so narrow the pattern to one folder ({matched})")
    h, w = tiles[0][2:]
    read = [(f"{url}::{files[stem][0]}", _rows(z.read(files[stem][0]), f"{url}::{files[stem][0]}"))
            for stem, *_ in tiles]              # zipfile checks each member's CRC
    if none := [name.rpartition("/")[2] for name, xyc in read if not len(xyc)]:
        raise ValueError(f"{len(none)} of the array's {len(tiles)} images have a points file without a point: "
                         f"{_cut(none)}. Such a file marks nothing, though its image may be full of cells; choose "
                         "the images with params.tiles (in the raw as well), which passes over files of 0 bytes, by "
                         "the very pattern of params.points")
    every = np.concatenate([xyc for _, xyc in read])
    x, y = every[:, 0], every[:, 1]
    beyond = {o: int(((x < o) | (x >= w + o) | (y < o) | (y >= h + o)).sum()) for o in (0, 1)}
    ranges = (f"over the {len(every)} points of the {len(read)} files x runs from {x.min()} to {x.max()} and y from "
              f"{y.min()} to {y.max()}, on images {w} wide and {h} high; counted from 0 (origin: 0) {beyond[0]} "
              f"points lie outside their image, counted from 1 (origin: 1) {beyond[1]}")
    if origin not in (0, 1) or isinstance(origin, bool):
        raise ValueError(f"params.origin is required with params.points, 0 or 1, got {origin!r}: the x and the y "
                         "that the points files give the image's first (upper left) pixel; it is subtracted from "
                         f"every coordinate. The files do not say which it is; {ranges}")
    ids = Counter(every[:, 2].tolist())
    if min(ids) < 0 or max(ids) >= len(classes):
        held = ", ".join(f"{i} ({n} points)" for i, n in sorted(ids.items()))
        wrong = next(name for name, xyc in read if ((xyc[:, 2] < 0) | (xyc[:, 2] >= len(classes))).any())
        raise ValueError(f"params.classes names {len(classes)} classes (ids 0 to {len(classes) - 1}), but the points "
                         f"files hold the class ids {held}, e.g. in {wrong}; name every class, in id order")
    out: list[Points] = []
    for name, xyc in read:
        col, row, value = xyc[:, 0] - origin, xyc[:, 1] - origin, (xyc[:, 2] + 1).astype(np.uint8)
        outside = np.flatnonzero((col < 0) | (col >= w) | (row < 0) | (row >= h))
        if outside.size:
            k = int(outside[0])
            raise ValueError(f"{name}: with params.origin {origin}, {outside.size} of its {len(xyc)} points lie "
                             f"outside its image, the first is point {k + 1}: x={int(xyc[k, 0])} y={int(xyc[k, 1])}. "
                             f"Nothing is clipped; {ranges}")
        if radius == 0:         # a pixel holds one value; with a radius the nearest point takes a pixel
            flat = row * w + col
            order = np.argsort(flat, kind="stable")
            clash = np.flatnonzero((np.diff(flat[order]) == 0) & (np.diff(value[order].astype(np.int64)) != 0))
            if clash.size:
                a, b = sorted((int(order[clash[0]]), int(order[clash[0] + 1])))
                raise ValueError(f"{name}: points {a + 1} and {b + 1} lie in one pixel (x={int(xyc[a, 0])} "
                                 f"y={int(xyc[a, 1])}) with the classes {int(xyc[a, 2])} and {int(xyc[b, 2])}, and "
                                 "a pixel holds one; this snippet drops no point")
        out.append((col, row, value))
    return out


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one zip, got {len(src.urls)} urls; the patterns for the files inside it go "
                         "in params.images, params.tiles and params.points")
    url = src.urls[0]
    inner = url[max(url.find("/", url.find("://") + 3), 0):].partition("::")[2]     # the zip inside an outer zip
    if "::" in inner or any(ch in inner for ch in "*?["):
        raise ValueError(f"{url}: the url names the zip that holds the images (a plain url, or one zip inside another "
                         "as <outer zip>::<member>); the patterns for the files inside it go in params.images, "
                         "params.tiles and params.points")
    radius, label = params.get("radius", 0), params.get("points") is not None
    if isinstance(radius, bool) or not isinstance(radius, int) or radius < 0:
        raise ValueError(f"params.radius must be a whole number of pixels >= 0, got {radius!r}")
    if not label and (radius or params.get("classes") is not None or params.get("origin") is not None):
        raise ValueError("params.classes, params.origin and params.radius belong to a label, which params.points "
                         "selects: the pattern of the points files to read, one per image")
    z, f = _open_zip(url, io)
    try:
        tiles, names = _choose(z, f, url, params)
        return _Tiles(z, url, tiles, _points(z, url, names, tiles, params, radius) if label else None, radius)
    except BaseException:
        z.close()
        f.close()
        raise
