"""RGB or RGBA PNG tiles chosen from the members of one zip, one tile per z plane (`zcyx`, the alpha sample
dropped); or, with `params.points`, the keypoints of each of those tiles marked on its grid (`zyx`).

A points file is headerless text with one line per point, `x y class`: three whole numbers separated by spaces, x
the pixel column and y the pixel row of the tile, counted from 0, and class a class id from 0. It belongs to the
image with the same file name (without folders and extension): `labels/bulk/ptg1/1033.txt` to `images/1033.png`.
The label is 0 where there is no point and class id + 1 at a point's pixel, so class 0 is not the background.

The points files live in folders apart from the images, one folder per annotator, and a folder covers some of the
tiles; the tiles are of several sizes. So `params.tiles` (a glob over points files) chooses the tiles by name and
`params.size` those of one height and width: nothing is padded, cropped or resampled. A raw and its label take the
same `images`, `tiles`, `size` and `count`, so plane k of both is the same tile.

`open_array` reads the zip's directory and the PNG header (IHDR) of every tile chosen by name, and for a label its
points files. `read` inflates and decodes the tiles of the planes it is asked for.
"""
import re
import struct
import zlib
from collections import Counter
from collections.abc import Callable
from fnmatch import fnmatchcase
from typing import BinaryIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "png-zip-xy-class-points-krokicki-85"
PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 29                   # a PNG's signature (8) and its IHDR chunk up to the interlace byte
INFLATE = 4096              # compressed bytes of a deflated member read to inflate its first HEAD bytes
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
GAP = 1 << 20               # headers closer together than io's 1 MiB blocks are read in one request ...
RUN = 64 << 20              # ... of at most this many bytes
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
ROW = re.compile(r"\s*(-?\d{1,9})\s+(-?\d{1,9})\s+(-?\d{1,9})\s*", re.ASCII)
SHOWN = 60                  # folders listed in an error before it is cut

Tile = tuple[str, str, int, int, int]       # (name, image member, height, width, bit depth)
Points = tuple[np.ndarray, np.ndarray, np.ndarray]      # (column, row, label value) of every point of one tile


def _stem(member: str) -> str:
    """A member's file name without its folders and its extension: what joins a points file to its image."""
    leaf = member.rpartition("/")[2]
    return leaf.rpartition(".")[0] or leaf


def _folders(names: list[str]) -> str:
    """What a zip offers a glob: its folders, with the number and the extensions of the files directly in each."""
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
    an outer zip), else staged whole (a deflated member of an outer zip, a server without Range)."""
    try:
        f = io.open(url)
    except NeedsFetch:
        f = open(io.fetch(url), "rb")
    return ZipFile(f), f


def _head(at: Callable[[int, int], bytes], info: ZipInfo, name: str) -> bytes:
    """The first HEAD bytes of a member's data, inflated if need be; `at(pos, n)` gives n bytes of the zip."""
    local = at(info.header_offset, 30)
    if len(local) != 30 or local[:4] != b"PK\x03\x04":
        raise ValueError(f"{name}: the zip has no local file header where its directory says")
    if info.flag_bits & 1:
        raise ValueError(f"{name} is encrypted")
    name_len, extra_len = struct.unpack("<2H", local[26:30])
    data = info.header_offset + 30 + name_len + extra_len
    if info.compress_type == ZIP_STORED:
        return at(data, min(HEAD, info.compress_size))
    if info.compress_type == ZIP_DEFLATED:
        return zlib.decompressobj(-15).decompress(at(data, min(INFLATE, info.compress_size)), HEAD)
    raise ValueError(f"{name}: zip compression method {info.compress_type}; stored and deflated members are read")


def _heads(f: BinaryIO, infos: list[ZipInfo], url: str) -> list[bytes]:
    """The first HEAD bytes of each member's data. Members that lie close together in the zip are read in one piece
    (io reads in 1 MiB blocks whatever is asked, and a request for a long run is cheaper than one per member)."""
    span = {id(i): 30 + 2 * len(i.filename.encode()) + SLACK + (HEAD if i.compress_type == ZIP_STORED else INFLATE)
            for i in infos}
    heads: dict[int, bytes] = {}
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
            f.seek(pos)                 # an extra field longer than SLACK: read where the header points
            return f.read(n)

        for info in order[k:j]:
            heads[id(info)] = _head(at, info, f"{url}::{info.filename}")
        k = j
    return [heads[id(i)] for i in infos]


def _ihdr(head: bytes, name: str) -> tuple[int, int, int]:
    """(height, width, bit depth) from the start of a PNG; 8 and 16 bit RGB and RGBA images are read."""
    if head[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (starts {head[:8]!r})")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind not in (2, 6) or depth not in (8, 16):
        raise ValueError(f"{name}: a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG; {NAME} reads 8 and 16 "
                         "bit RGB PNGs, with or without alpha")
    return height, width, depth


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
    no nearer point. Of two points equally near (so also of two in one pixel) the one earlier in the file is kept."""
    cols, rows, values = points
    out = np.zeros((h, w), np.uint8)
    if radius == 0:
        flat, first = np.unique(rows * w + cols, return_index=True)
        out.flat[flat] = values[first]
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
    """One tile per z plane: its red, green and blue samples (`zcyx`), or its points painted on its grid (`zyx`).
    The last plane made is kept, so the patches and c planes of one tile cost one decoding."""
    access = "plane"            # one file per z plane: any y/x region costs decoding that whole tile
    voxel_size_nm = None        # nothing in the files is a pixel size (README: Voxel size)

    def __init__(self, z: ZipFile, url: str, tiles: list[Tile], points: list[Points] | None, radius: int):
        self._z, self._url, self._tiles, self._points, self._radius = z, url, tiles, points, radius
        h, w, depth = tiles[0][2:]
        if points is None:
            self.axes, self.shape = "zcyx", (len(tiles), 3, h, w)
            self.dtype = np.dtype("uint8" if depth == 8 else "uint16")
        else:
            self.axes, self.shape, self.dtype = "zyx", (len(tiles), h, w), np.dtype("uint8")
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
        """Tile k decoded, as (3, height, width): its colour samples as stored, without the alpha sample."""
        member = self._tiles[k][1]
        name = f"{self._url}::{member}"
        data = self._z.read(member)             # zipfile inflates the member and checks its CRC
        if data[:8] != PNG:
            raise ValueError(f"{name} is not a PNG (starts {data[:8]!r})")
        a = np.asarray(imagecodecs.png_decode(data))
        if a.ndim != 3 or a.shape[2] not in (3, 4) or a.dtype != self.dtype or a.shape[:2] != self.shape[-2:]:
            raise ValueError(f"{name} decoded as {a.dtype} {list(a.shape)}, but its header said an RGB image of "
                             f"{self.dtype} {list(self.shape[-2:])} (height, width)")
        return np.ascontiguousarray(np.moveaxis(a[:, :, :3], 2, 0))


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
    images, tiles = _glob(params.get("images"), "images", "dataset/images/*.png"), \
        _glob(params.get("tiles"), "tiles", "dataset/labels/bulk/ptg1/*.txt")
    size, count = params.get("size"), params.get("count")
    if size is not None and not (isinstance(size, list) and len(size) == 2
                                 and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in size)):
        raise ValueError(f"params.size must be [height, width], two positive whole numbers, got {size!r}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    names = [n for n in z.namelist() if not n.endswith("/")]
    if images is None:
        raise ValueError("params.images is required: the member name pattern of the tile images, such as "
                         f"'dataset/images/*.png'; {url} has {_folders(names)}")
    by_name: dict[str, str] = {}
    for member in sorted(n for n in names if fnmatchcase(n, images)):
        other = by_name.setdefault(_stem(member), member)
        if other != member:
            raise ValueError(f"params.images {images!r} matches two files named {_stem(member)!r}, {other} and "
                             f"{member}; a points file belongs to the image of its name, so the pattern must choose "
                             "the images of one folder")
    if not by_name:
        raise ValueError(f"no member of {url} matches params.images {images!r}; the zip has {_folders(names)}")
    if tiles is not None:
        wanted = {_stem(n): n for n in sorted(names, reverse=True) if fnmatchcase(n, tiles)}
        if not wanted:
            raise ValueError(f"no member of {url} matches params.tiles {tiles!r}; the zip has {_folders(names)}")
        if lost := sorted(n for stem, n in wanted.items() if stem not in by_name):
            raise ValueError(f"params.tiles {tiles!r} matches {len(lost)} files whose name is no image's, e.g. "
                             f"{lost[0]}: params.images {images!r} matches {len(by_name)} images, the first "
                             f"{next(iter(by_name.values()))}")
        by_name = {stem: member for stem, member in by_name.items() if stem in wanted}
    members = list(by_name.values())
    heads = _heads(f, [z.getinfo(m) for m in members], url)
    found = [(stem, member, *_ihdr(head, f"{url}::{member}")) for (stem, member), head in zip(by_name.items(), heads)]
    chosen = [t for t in found if size is None or list(t[2:4]) == size]
    if not chosen:
        raise ValueError(f"params.size {size} is the height and width of none of the {len(found)} tiles that "
                         f"params.images and params.tiles choose; they are: {_sizes(found)}")
    if len({t[2:4] for t in chosen}) > 1:
        raise ValueError(f"the {len(chosen)} tiles that params.images and params.tiles choose are of several sizes "
                         f"(height x width), and an array has one: {_sizes(chosen)}. Set params.size to one of them, "
                         "one binding entry per size; nothing is padded or resampled")
    if len({t[4] for t in chosen}) > 1:
        deep = next(t for t in chosen if t[4] != chosen[0][4])
        raise ValueError(f"{url}::{deep[1]} is a {deep[4]} bit PNG, but {url}::{chosen[0][1]} is {chosen[0][4]} bit; "
                         "all tiles of one array must agree")
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but params.images, params.tiles and params.size choose "
                         f"{len(chosen)} tiles (of the {len(found)} chosen by name: {_sizes(found)})")
    return chosen, names


def _points(z: ZipFile, url: str, names: list[str], tiles: list[Tile], params: dict) -> list[Points]:
    """The points of every tile, read from the one file that params.points matches for it."""
    points, classes = _glob(params.get("points"), "points", "dataset/labels/bulk/ptg1/*.txt"), params.get("classes")
    if not (isinstance(classes, list) and 0 < len(classes) <= 255 and len(set(map(str, classes))) == len(classes)
            and all(isinstance(c, str) and c for c in classes)):
        raise ValueError("params.classes is required with params.points: the class names in the order of the class "
                         "ids in the points files' third column (at most 255, each once), e.g. ['stroma', "
                         f"'epithelium', 'other'] for ids 0, 1, 2; got {classes!r}")
    files: dict[str, list[str]] = {}
    for n in sorted(names):
        if fnmatchcase(n, points):
            files.setdefault(_stem(n), []).append(n)
    if not files:
        raise ValueError(f"no member of {url} matches params.points {points!r}; the zip has {_folders(names)}")
    matched = f"it matches files in {_folders([n for group in files.values() for n in group])}"
    if without := [t for t in tiles if t[0] not in files]:
        raise ValueError(f"{len(without)} of the array's {len(tiles)} tiles have no points file under params.points "
                         f"{points!r}, e.g. {url}::{without[0][1]} ({matched}). Choose the tiles that have one with "
                         "params.tiles, in the raw as well: the same pattern, or one that matches these files' names")
    if several := [t for t in tiles if len(files[t[0]]) > 1]:
        raise ValueError(f"{len(several)} of the array's {len(tiles)} tiles have several points files under "
                         f"params.points {points!r}, e.g. {', '.join(files[several[0][0]])}; a label is one file "
                         f"per tile, so narrow the pattern to one folder ({matched})")
    out: list[Points] = []
    ids: Counter = Counter()
    wrong: str | None = None
    for stem, _, h, w, _ in tiles:
        name = f"{url}::{files[stem][0]}"
        xyc = _rows(z.read(files[stem][0]), name)
        x, y, c = xyc[:, 0], xyc[:, 1], xyc[:, 2]
        outside = np.flatnonzero((x < 0) | (x >= w) | (y < 0) | (y >= h))
        if outside.size:
            k = int(outside[0])
            raise ValueError(f"{name}: {outside.size} of its {len(xyc)} points lie outside its tile of {h}x{w} "
                             f"pixels (height x width), the first is point {k + 1}: x={int(x[k])} y={int(y[k])}. "
                             "The points are not in pixels of this image, counted from 0")
        ids.update(c.tolist())
        if wrong is None and ((c < 0) | (c >= len(classes))).any():
            wrong = name
        out.append((x, y, (c + 1).astype(np.uint8)))
    if wrong is not None:
        held = ", ".join(f"{i} ({n} points)" for i, n in sorted(ids.items()))
        raise ValueError(f"params.classes names {len(classes)} classes (ids 0 to {len(classes) - 1}), but the points "
                         f"files hold the class ids {held}, e.g. in {wrong}; name every class, in id order")
    return out


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one zip, got {len(src.urls)} urls; the patterns for the files inside it go "
                         "in params.images, params.tiles and params.points")
    url = src.urls[0]
    inner = url[max(url.find("/", url.find("://") + 3), 0):].partition("::")[2]     # the zip inside an outer zip
    if "::" in inner or any(ch in inner for ch in "*?["):
        raise ValueError(f"{url}: the url names the zip that holds the tiles (a plain url, or one zip inside another "
                         "as <outer zip>::<member>); the patterns for the files inside it go in params.images, "
                         "params.tiles and params.points")
    radius, label = params.get("radius", 0), params.get("points") is not None
    if isinstance(radius, bool) or not isinstance(radius, int) or radius < 0:
        raise ValueError(f"params.radius must be a whole number of pixels >= 0, got {radius!r}")
    if not label and (radius or params.get("classes") is not None):
        raise ValueError("params.classes and params.radius belong to a label, which params.points selects: the "
                         "pattern of the points files to read, one per tile")
    z, f = _open_zip(url, io)
    try:
        tiles, names = _choose(z, f, url, params)
        return _Tiles(z, url, tiles, _points(z, url, names, tiles, params) if label else None, radius)
    except BaseException:
        z.close()
        f.close()
        raise
