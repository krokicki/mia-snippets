"""RGB tiles chosen by pattern from the members of one zip, each a TIFF or a PNG (told apart by the first bytes),
one tile per z plane with R, G, B as the c axis (`array: tiles`, `zcyx`, uint8); or the nucleus centroids that a
MATLAB v5 MAT-file holds for each of those tiles, marked on its grid as class ids (`array: points`, `zyx`, uint8).

A table is one .mat file per tile with two variables, as HoVer-Net style tools write them (here with scipy):
`inst_centroid`, a real array of N rows and 2 columns, x then y in pixels counted from 0, and `inst_type`, N whole
numbers, the class of each row. The label is 0 where there is no point and, at each point's pixel, the 1-based
position of its inst_type in `params.classes`. Whether a whole coordinate is a pixel's corner or its centre is
`params.coordinates`: the files do not say.

The table of a tile is the member `params.tables` names from the tile's folder ('../centroids/{stem}.mat'), or
the one `params.tables_of` gives it. With `tables` an array holds the tiles that have a table, so a raw and its
label with the same params but `array` pair plane for plane. Tiles of differing size sit in the centre of a
canvas (`params.canvas`), 0 around them.

The MAT-file is parsed here (level 5: a 128-byte header, then one element per variable, zlib-compressed or
plain) with numpy and the standard library. `open_array` reads the zip's directory, the header of the first tile
and, for a label, the tables (small, and stored side by side in the zip); `read` decodes the tiles of the planes
it is asked for, and for a label reads the header of each such tile for its size.
"""
import struct
import zlib
from collections import Counter
from fnmatch import fnmatchcase
from io import BytesIO
from zipfile import ZipFile

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-png-zip-canvas-mat5-class-centroids-i987"
ARRAYS = ("tiles", "points")
COORDINATES = ("corner", "centre")
OUTSIDE = ("error", "drop")
POINTS, TYPES = "inst_centroid", "inst_type"        # the two variables of a table
PNG = b"\x89PNG\r\n\x1a\n"
TIFFS = (b"II*\x00", b"MM\x00*")
PREFIX = 1 << 16        # bytes of a tile read for its header; a TIFF whose tags lie further in is read whole
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
SHOWN = 12              # names listed in an error before it is cut
MAX_TABLE = 1 << 26     # a .mat file longer than this (inflated) is not a table of points
UNITS_NM = {"nm": 1.0, "um": 1e3, "micron": 1e3, "microns": 1e3, "\u00b5m": 1e3, "\\u00b5m": 1e3, "mm": 1e6}

MAT = b"MATLAB 5.0 MAT-file"
MAT_HEADER = 128        # descriptive text, subsystem offset, version, then the endian indicator
MI_INT8, MI_INT32, MI_UINT32, MI_MATRIX, MI_COMPRESSED = 1, 5, 6, 14, 15
STORED = {1: "i1", 2: "u1", 3: "<i2", 4: "<u2", 5: "<i4", 6: "<u4", 7: "<f4", 9: "<f8", 12: "<i8", 13: "<u8"}
NUMERIC = range(6, 16)  # the array classes double, single and the eight integer types
CLASSES = {1: "cell", 2: "struct", 3: "object", 4: "char", 5: "sparse", 6: "double", 7: "single", 8: "int8",
           9: "uint8", 10: "int16", 11: "uint16", 12: "int32", 13: "uint32", 14: "int64", 15: "uint64",
           16: "function handle", 17: "opaque"}
OPAQUE = 17             # the one class whose element has no dimensions before its name
COMPLEX = 0x08          # bit of the array flags' second byte

Size = tuple[int, int]                              # (height, width)
Header = tuple[int, int, float | None]              # height, width, nm per pixel when the file states it
Var = tuple[str, int, tuple[int, ...], np.ndarray | None]   # name, class, dimensions, values of a real numeric one
Table = tuple[np.ndarray, np.ndarray]               # (N, 2) float64 x, y and (N,) uint8 ids, in file order


class _Short(Exception):
    """A header that lies beyond the bytes read so far."""


def _stem(member: str) -> str:
    """A member's file name without its folders and its extension."""
    leaf = member.rpartition("/")[2]
    return leaf.rpartition(".")[0] or leaf


def _folders(names: list[str]) -> str:
    """What a zip offers a pattern: its folders, each with its file counts by extension and one file name."""
    count: dict[str, Counter] = {}
    first: dict[str, str] = {}
    for n in sorted(names):
        folder, _, leaf = n.rpartition("/")
        folder = folder + "/" if folder else "(top level)"
        count.setdefault(folder, Counter())["." + leaf.rpartition(".")[2] if "." in leaf else "no extension"] += 1
        first.setdefault(folder, leaf)
    shown = [f"{folder} ({', '.join(f'{k} {ext}' for ext, k in sorted(exts.items()))}, e.g. {first[folder]})"
             for folder, exts in sorted(count.items())]
    return "; ".join(shown[:40]) + (f"; ... ({len(shown)} folders)" if len(shown) > 40 else "")


def _some(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


# ---- tiles

def _tiff_header(buf: bytes, name: str) -> Header:
    """Height, width and pixel size of the first page of a classic TIFF, from its tags. Raises `_Short` when a tag
    lies beyond `buf`. The pixel size is what an ImageJ TIFF states: XResolution in pixels per `unit`."""
    def need(end: int) -> None:
        if end > len(buf):
            raise _Short

    order = "<" if buf[:2] == b"II" else ">"
    need(8)
    first, = struct.unpack_from(order + "I", buf, 4)
    need(first + 2)
    count, = struct.unpack_from(order + "H", buf, first)
    need(first + 2 + 12 * count)
    tags = {}
    for i in range(count):
        at = first + 2 + 12 * i
        code, kind, n = struct.unpack_from(order + "HHI", buf, at)
        tags[code] = (kind, n, at + 8)

    def whole(code: int, what: str) -> int:
        kind, n, at = tags.get(code, (0, 0, 0))
        if n != 1 or kind not in (3, 4):
            raise ValueError(f"{name}: a TIFF without one whole number as its {what} (tag {code})")
        return struct.unpack_from(order + ("H" if kind == 3 else "I"), buf, at)[0]

    def rational(code: int) -> float | None:
        kind, n, at = tags.get(code, (0, 0, 0))
        if kind != 5 or n != 1:
            return None
        at, = struct.unpack_from(order + "I", buf, at)
        need(at + 8)
        num, den = struct.unpack_from(order + "II", buf, at)
        return num / den if num and den else None

    def text(code: int) -> str:
        kind, n, at = tags.get(code, (0, 0, 0))
        if kind != 2:
            return ""
        if n > 4:
            at, = struct.unpack_from(order + "I", buf, at)
            need(at + n)
        return buf[at:at + n].split(b"\0")[0].decode("latin-1")

    height, width = whole(257, "ImageLength"), whole(256, "ImageWidth")
    described = text(270)
    unit = next((line[5:].strip().lower() for line in described.splitlines() if line.startswith("unit=")), None)
    x, y = rational(282), rational(283)
    nm = None
    if described.startswith("ImageJ=") and unit in UNITS_NM and x is not None and x == y:
        nm = UNITS_NM[unit] / x
    return height, width, nm


def _header(z: ZipFile, url: str, member: str, data: bytes | None = None) -> Header:
    """Height, width and stated pixel size of one tile, from the member's first bytes (or from `data`, all of
    it). Raises for a file that is neither a TIFF nor a PNG and for a kind of either that is not read here."""
    name = f"{url}::{member}"
    if data is None:
        with z.open(member) as fh:
            head = fh.read(PREFIX)
    else:
        head = data
    if head[:8] == PNG:
        if len(head) < 29 or head[12:16] != b"IHDR":
            raise ValueError(f"{name}: a PNG without a complete IHDR chunk in its first {len(head)} bytes")
        width, height, depth, kind = struct.unpack_from(">IIBB", head, 16)
        if depth != 8 or kind not in (2, 6):
            raise ValueError(f"{name}: a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG; {NAME} reads 8 "
                             "bit RGB PNGs, with or without alpha")
        return height, width, None
    if head[:4] in TIFFS:
        try:
            return _tiff_header(head, name)
        except _Short:
            if data is not None:
                raise ValueError(f"{name}: a TIFF whose tags point beyond its {len(data)} bytes") from None
            return _header(z, url, member, z.read(member))
    raise ValueError(f"{name} is neither a TIFF nor a PNG (starts {head[:8]!r}; a BigTIFF is not read here); "
                     "params.images must choose the tiles only")


def _tile(z: ZipFile, url: str, member: str) -> np.ndarray:
    """The tile of one member as (3, height, width) uint8: R, G, B as stored, without a fourth sample."""
    name = f"{url}::{member}"
    data = z.read(member)                   # zipfile inflates the member and checks its CRC
    height, width, _ = _header(z, url, member, data)
    if data[:8] == PNG:
        a = np.asarray(imagecodecs.png_decode(data))
    else:
        with tifffile.TiffFile(BytesIO(data)) as tif:
            page = tif.pages[0]
            if len(tif.pages) != 1 or page.photometric != 2 or page.dtype != np.uint8:
                raise ValueError(f"{name}: a TIFF of {len(tif.pages)} pages, the first {page.dtype} "
                                 f"{list(page.shape)} with photometric {page.photometric!r}; {NAME} reads "
                                 "single-page 8 bit RGB TIFFs")
            a = page.asarray()
    if a.ndim != 3 or a.shape[:2] != (height, width) or a.shape[2] not in (3, 4) or a.dtype != np.uint8:
        raise ValueError(f"{name}: decoded as {a.dtype} {list(a.shape)}, not uint8 [{height}, {width}, 3 or 4] "
                         "as its header says")
    return np.moveaxis(a[:, :, :3], 2, 0)


# ---- MAT-file tables

def _tag(buf: bytes, pos: int) -> tuple[int, int, int, int]:
    """(type, byte count, data offset, next element's offset) of the sub-element whose tag is at `pos`. A small
    element (1 to 4 data bytes) packs type and count into the first word and the data into the second."""
    word, = struct.unpack_from("<I", buf, pos)
    if word >> 16:
        if word >> 16 > 4:
            raise ValueError(f"a small data element of {word >> 16} bytes")
        return word & 0xFFFF, word >> 16, pos + 4, pos + 8
    n, = struct.unpack_from("<I", buf, pos + 4)
    return word, n, pos + 8, pos + 8 + n + (-n % 8)


def _matrix(buf: bytes) -> Var | None:
    """The variable of one miMATRIX element (its bytes after the tag): name, class, dimensions, and the values
    when it is a real numeric array. None for an element without a name (an empty one, or an opaque object)."""
    if not buf:
        return None
    t, count, start, pos = _tag(buf, 0)
    if t != MI_UINT32 or count != 8:
        raise ValueError(f"array flags of type {t} and {count} bytes, not miUINT32 and 8")
    word, = struct.unpack_from("<I", buf, start)
    mclass, flags = word & 0xFF, (word >> 8) & 0xFF
    if mclass == OPAQUE:
        return None
    t, count, start, pos = _tag(buf, pos)
    if t != MI_INT32 or count % 4:
        raise ValueError(f"dimensions of type {t} and {count} bytes, not miINT32")
    dims = struct.unpack_from(f"<{count // 4}i", buf, start)
    t, count, start, pos = _tag(buf, pos)
    if t != MI_INT8 or start + count > len(buf):
        raise ValueError(f"a name of type {t} and {count} bytes, not miINT8 within the element")
    name = buf[start:start + count].decode("latin-1")
    if mclass not in NUMERIC or flags & COMPLEX:
        return name, mclass, dims, None
    t, count, start, _ = _tag(buf, pos)
    if t not in STORED:
        raise ValueError(f"variable {name!r}: its data is of type {t}, not a numeric type")
    stored = np.dtype(STORED[t])        # MATLAB stores an array in a narrower type when the values fit
    n = int(np.prod(dims, dtype=np.int64))
    if count != n * stored.itemsize or start + count > len(buf):
        raise ValueError(f"variable {name!r}: its data is {count} bytes of {stored}, not {n} values")
    return name, mclass, dims, np.frombuffer(buf, stored, n, start).reshape(dims, order="F")


def _variables(data: bytes, name: str) -> list[Var]:
    """The named variables of a MAT-file, in file order."""
    if len(data) < MAT_HEADER or data[:len(MAT)] != MAT:
        raise ValueError(f"{name}: not a MATLAB v5 MAT-file: it starts {data[:20]!r} (a v7.3 file is HDF5)")
    if data[126:128] != b"IM":
        raise ValueError(f"{name}: endian indicator {data[126:128]!r}, not b'IM': a big-endian (b'MI') or damaged "
                         "MAT-file, which this snippet does not read")
    found, pos = [], MAT_HEADER
    while pos < len(data):
        try:
            mtype, n = struct.unpack_from("<II", data, pos)
            body = data[pos + 8:pos + 8 + n]
            if mtype == MI_COMPRESSED:
                body = zlib.decompress(body)
                inner, size = struct.unpack_from("<II", body, 0)
                if inner != MI_MATRIX:
                    raise ValueError(f"an element of type {inner} where a miMATRIX ({MI_MATRIX}) belongs")
                body = body[8:8 + size]
            elif mtype != MI_MATRIX:
                raise ValueError(f"type {mtype}, neither miMATRIX ({MI_MATRIX}) nor miCOMPRESSED ({MI_COMPRESSED})")
            var = _matrix(body)
        except (ValueError, struct.error, zlib.error) as e:
            raise ValueError(f"{name}: the element at byte {pos} is not a MAT v5 variable: {e}") from None
        if var is not None:
            found.append(var)
        pos += 8 + n                    # top-level elements follow each other without padding
    return found


def _raw_table(z: ZipFile, url: str, member: str) -> tuple[np.ndarray, np.ndarray]:
    """One .mat member as its points, (N, 2) float64 x, y, and their inst_type values, (N,) int64."""
    name = f"{url}::{member}"
    if z.getinfo(member).file_size > MAX_TABLE:
        raise ValueError(f"{name} is {z.getinfo(member).file_size} bytes: not a table of points")
    found = {v[0]: v for v in _variables(z.read(member), name)}
    holds = ", ".join(f"{v[0]!r} ({CLASSES.get(v[1], f'class {v[1]}')} {list(v[2])})" for v in found.values())
    holds = f"The file holds (class [rows, columns]): {holds or 'no variables'}"
    for key in (POINTS, TYPES):
        if key not in found:
            raise ValueError(f"{name}: no variable {key!r}. A table has {POINTS!r} (N rows of x, y) and {TYPES!r} "
                             f"(N class numbers). {holds}")
        if found[key][3] is None:
            raise ValueError(f"{name}: variable {key!r} is not a real numeric array. {holds}")
    xy, types = found[POINTS][3], found[TYPES][3]
    if xy.size == 0 and types.size == 0:        # a tile without nuclei: scipy writes an empty list as [0, 0]
        return np.empty((0, 2), np.float64), np.empty(0, np.int64)
    if xy.ndim != 2 or xy.shape[1] != 2 or types.size != xy.shape[0] or max(types.shape) != types.size:
        raise ValueError(f"{name}: {POINTS!r} must have N rows and 2 columns (x, y) and {TYPES!r} N values in "
                         f"one row or column. {holds}")
    xy = xy.astype(np.float64)
    if not np.isfinite(xy).all():
        bad = int(np.flatnonzero(~np.isfinite(xy).all(1))[0])
        raise ValueError(f"{name}: row {bad + 1} of {POINTS!r} is {xy[bad].tolist()}, not a position")
    types = types.ravel()
    if types.dtype.kind == "f":
        if not (np.isfinite(types).all() and (types == np.floor(types)).all()):
            raise ValueError(f"{name}: {TYPES!r} holds values that are not whole numbers")
    return xy, types.astype(np.int64)


def _tables(z: ZipFile, url: str, planes: list[tuple[str, str | None]], classes: list[int] | None) -> list[Table]:
    """The table of every plane, its inst_type values as ids: the 1-based position in `classes`. Raises when
    `classes` is missing or lacks a value, with every value the array's tables hold and its number of rows."""
    raw = [_raw_table(z, url, table) for _, table in planes]
    values = np.concatenate([t for _, t in raw]) if raw else np.empty(0, np.int64)
    found, counts = np.unique(values, return_counts=True)
    listing = (f"The {len(raw)} tables of this array hold {values.size} points with these {TYPES} values (value: "
               f"points): {', '.join(f'{v}: {k}' for v, k in zip(found.tolist(), counts.tolist())) or 'none'}")
    if classes is None:
        raise ValueError(f"params.classes is needed by array 'points': the {TYPES} values of the tables in the "
                         f"order of their label ids, e.g. [0, 1, 2] (a point of the first value is painted 1, of "
                         f"the second 2, ...). {listing}")
    missing = [v for v in found.tolist() if v not in classes]
    if missing:
        raise ValueError(f"params.classes {classes} lacks the {TYPES} values {missing}, which the tables hold: "
                         f"no point is dropped or renamed, so the list must hold every value. {listing}")
    lookup = {v: i for i, v in enumerate(classes, 1)}
    return [(xy, np.array([lookup[v] for v in t.tolist()], np.uint8)) for xy, t in raw]


# ---- the array

class _Planes:
    """One tile per z plane, in the centre of a canvas: its red, green and blue samples (`zcyx`), or its table's
    points painted on its grid as class ids (`zyx`). The last plane made is kept, so the patches and c planes of
    one tile cost one decoding."""
    access = "plane"            # one file per z plane: any y/x region costs inflating and decoding that whole tile

    def __init__(self, z: ZipFile, url: str, planes: list[tuple[str, str | None]], canvas: Size, nm: float | None,
                 tables: list[Table] | None, corner: bool, drop: bool):
        self._z, self._url, self._planes, self._canvas = z, url, planes, canvas
        self._tables, self._corner, self._drop = tables, corner, drop
        self.voxel_size_nm = None if nm is None else {"y": nm, "x": nm}
        if tables is None:
            self.axes, self.shape, self.dtype = "zcyx", (len(planes), 3, *canvas), np.dtype("uint8")
        else:
            self.axes, self.shape, self.dtype = "zyx", (len(planes), *canvas), np.dtype("uint8")
        self._sizes: dict[int, Size] = {}
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._planes))[z])[idx].copy()    # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._planes))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._picture(k) if self._tables is None else self._marks(k))
        return self._last[1]

    def size(self, k: int, known: Size | None = None) -> Size:
        """Height and width of plane k's tile, from its header, checked against the canvas."""
        if k not in self._sizes:
            member = self._planes[k][0]
            h, w = known or _header(self._z, self._url, member)[:2]
            if h > self._canvas[0] or w > self._canvas[1]:
                raise ValueError(f"{self._url}::{member} is {h}x{w} (height x width), larger than params.canvas "
                                 f"{list(self._canvas)}: nothing is cropped or resampled. Leave params.canvas out "
                                 "once and open lists the sizes of the array's tiles and the canvas that holds them")
            self._sizes[k] = (h, w)
        return self._sizes[k]

    def _corner_of(self, k: int) -> Size:
        """Row and column of the canvas at which plane k's tile begins."""
        h, w = self.size(k)
        return (self._canvas[0] - h) // 2, (self._canvas[1] - w) // 2

    def _picture(self, k: int) -> np.ndarray:
        a = _tile(self._z, self._url, self._planes[k][0])
        h, w = self.size(k, a.shape[1:])
        if (h, w) == self._canvas:
            return np.ascontiguousarray(a)
        top, left = self._corner_of(k)
        out = np.zeros((3, *self._canvas), np.uint8)
        out[:, top:top + h, left:left + w] = a
        return out

    def pixels(self, k: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Row and column, within its tile, of the pixel each point of plane k's table lies in, and which of
        them lie in the tile."""
        xy = self._tables[k][0]
        (h, w), shift = self.size(k), 0.0 if self._corner else 0.5
        cols, rows = np.floor(xy[:, 0] + shift), np.floor(xy[:, 1] + shift)
        return rows, cols, (rows >= 0) & (rows < h) & (cols >= 0) & (cols < w)

    def _marks(self, k: int) -> np.ndarray:
        rows, cols, inside = self.pixels(k)
        if not inside.all() and not self._drop:
            (h, w), xy, out = self.size(k), self._tables[k][0], np.flatnonzero(~inside)
            far = out[np.argmax(np.maximum.reduce([-rows[out], rows[out] - (h - 1), -cols[out], cols[out] - (w - 1)]))]
            raise ValueError(f"{self._url}::{self._planes[k][1]}: {out.size} of the {len(xy)} points lie outside "
                             f"the {h}x{w} (height x width) tile {self._planes[k][0]}, the farthest is row "
                             f"{far + 1}: x={xy[far, 0]:g} y={xy[far, 1]:g}. params.outside 'drop' leaves such "
                             "points out; leave params.canvas out once and open counts them over the whole array")
        top, left = self._corner_of(k)
        rows, cols, ids = rows[inside].astype(np.int64), cols[inside].astype(np.int64), self._tables[k][1][inside]
        out = np.zeros(self._canvas, np.uint8)
        out[top + rows[::-1], left + cols[::-1]] = ids[::-1]      # of two points in one pixel the earlier row stays
        return out

    def measure(self) -> str:
        """What a binding without params.canvas is told: the sizes of the array's tiles, the canvas that holds
        them, and for a label the points outside their tiles."""
        self._canvas = (1 << 62, 1 << 62)
        sizes = Counter(self.size(k) for k in range(len(self._planes)))
        said = (f"params.canvas is needed: [height, width] of every plane. The {len(self._planes)} tiles of this "
                f"array are (height x width: tiles) "
                + ", ".join(f"{h}x{w}: {n}" for (h, w), n in sorted(sizes.items())[:40])
                + (f", ... ({len(sizes)} sizes)" if len(sizes) > 40 else "")
                + f"; the canvas that holds them all is [{max(h for h, _ in sizes)}, {max(w for _, w in sizes)}]. "
                "A smaller tile sits unchanged in the centre of its plane, 0 around it")
        if self._tables is None:
            return said
        total, lost, where, worst = 0, 0, [], (0.0, "")
        for k, (_, table) in enumerate(self._planes):
            rows, cols, inside = self.pixels(k)
            total += len(inside)
            if not inside.all():
                (h, w), out = self.size(k), np.flatnonzero(~inside)
                lost += out.size
                where.append(f"{table} ({out.size})")
                far = float(np.max(np.maximum.reduce([-rows[out], rows[out] - (h - 1), -cols[out], cols[out] - (w - 1)])))
                worst = max(worst, (far, table))
        if not lost:
            return f"{said}. None of the {total} points of its tables lies outside its tile"
        return (f"{said}. {lost} of the {total} points of its tables lie outside their tile, read with "
                f"params.coordinates {'corner' if self._corner else 'centre'!r}, up to {worst[0]:g} pixels past "
                f"the edge (in {worst[1]}): params.outside 'drop' leaves them out. They are in {_some(where)}")


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when the server allows it, else staged whole."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _choice(params: dict, key: str, choices: tuple[str, ...], default: str | None, why: str) -> str:
    value = params.get(key, default)
    if value not in choices:
        raise ValueError(f"params.{key} must be one of {', '.join(map(repr, choices))}, got {value!r}. {why}")
    return value


def _number(params: dict, key: str) -> int:
    value = params.get(key, 0)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"params.{key} must be a whole number >= 0, got {value!r}")
    return value


def _table_of(image: str, template: str) -> str:
    """The member `template` names from the folder of `image`: '..' steps up a folder, {stem} is the image's
    file name without its extension."""
    parts = image.split("/")[:-1]
    for part in template.replace("{stem}", _stem(image)).split("/"):
        if part == "..":
            if not parts:
                raise ValueError(f"params.tables {template!r} steps above the zip's root from the image {image}")
            parts.pop()
        elif part not in ("", "."):
            parts.append(part)
    return "/".join(parts)


def _choose(names: list[str], url: str, params: dict) -> list[tuple[str, str | None]]:
    """The array's planes, (image member, its table member or None), in the order of the image member names."""
    images, tables, given = params.get("images"), params.get("tables"), params.get("tables_of") or {}
    if not isinstance(images, str) or not images:
        raise ValueError("params.images is needed: the member name pattern of the tiles (fnmatch, `*` also "
                         f"crosses `/`), such as 'Pancreas/Val/images/*.tif', got {images!r}; {url} has "
                         f"{_folders(names)}")
    chosen = sorted(n for n in names if fnmatchcase(n, images))
    if not chosen:
        raise ValueError(f"no member of {url} matches params.images {images!r}; the zip has {_folders(names)}")
    if tables is None:
        if given or params.get("unpaired_images") or params.get("unpaired_tables"):
            raise ValueError("params.tables_of, params.unpaired_images and params.unpaired_tables belong to "
                             "params.tables, which names the table of a tile")
        return [(member, None) for member in chosen]
    leaf = tables.rpartition("/")[2] if isinstance(tables, str) else ""
    if leaf.count("{stem}") != 1 or tables.count("{stem}") != 1 or any(ch in tables for ch in "*?["):
        raise ValueError("params.tables must be the member name of a tile's table from the tile's folder, with "
                         "{stem} once, in the file name, for the tile's file name without its extension, and no "
                         f"wildcard, such as '../centroids/{{stem}}.mat', got {tables!r}; {url} has {_folders(names)}")
    if not isinstance(given, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in given.items()):
        raise ValueError("params.tables_of must map member names of tiles to member names of their tables, got "
                         f"{given!r}")
    have = set(names)
    for image, table in given.items():
        if image not in chosen or table not in have:
            raise ValueError(f"params.tables_of gives the tile {image!r} the table {table!r}: the first must be a "
                             f"member that params.images {images!r} chooses and the second a member of the zip")
    wanted = {image: given.get(image, _table_of(image, tables)) for image in chosen}
    used = Counter(wanted.values())
    twice = [t for t, n in used.items() if n > 1 and t in have]
    if twice:
        raise ValueError(f"{twice[0]} is the table of {used[twice[0]]} tiles, "
                         f"{_some([i for i, t in wanted.items() if t == twice[0]])}: params.images must choose "
                         "tiles that each have a table of their own")
    planes = [(image, table) for image, table in wanted.items() if table in have]
    alone = [image for image, table in wanted.items() if table not in have]
    folders = {t.rpartition("/")[0] for t in wanted.values()}
    claimed = set(used)                 # every table a file outside the tables' folders has by the pattern
    for n in names:
        if n.rpartition("/")[0] not in folders:
            try:
                claimed.add(_table_of(n, tables))
            except ValueError:
                pass
    spare = sorted(n for n in names if n.rpartition("/")[0] in folders and n not in claimed and n not in wanted)
    if not planes:
        raise ValueError(f"none of the {len(chosen)} tiles of params.images {images!r} has a table: params.tables "
                         f"{tables!r} names {wanted[chosen[0]]} for {chosen[0]}, which is not in the zip. "
                         + (f"That folder holds {_some(spare)}" if spare else f"{url} has {_folders(names)}"))
    if (len(alone), len(spare)) != (_number(params, "unpaired_images"), _number(params, "unpaired_tables")):
        raise ValueError(f"{len(alone)} of the {len(chosen)} tiles of params.images {images!r} have no table under "
                         f"params.tables {tables!r}" + (f": {_some(alone)}" if alone else "")
                         + f"; {len(spare)} files of the tables' folders are the table of no file of the zip"
                         + (f": {_some(spare)}" if spare else "")
                         + ". A tile without a table is no plane, and a table without a tile is not read. If a "
                         "listed file is the table of a listed tile under another name, say so with "
                         "params.tables_of {tile: table}; else state the numbers: params.unpaired_images "
                         f"{len(alone)}, params.unpaired_tables {len(spare)} (now "
                         f"{_number(params, 'unpaired_images')} and {_number(params, 'unpaired_tables')})")
    return planes


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one zip, got {len(src.urls)} urls; the patterns for the files inside it go "
                         "in params.images and params.tables")
    url = src.urls[0]
    if "::" in url[max(url.find("/", url.find("://") + 3), 0):]:
        raise ValueError(f"{url}: the url names the zip and nothing inside it; the patterns for the files inside "
                         "it go in params.images and params.tables")
    array = _choice(params, "array", ARRAYS, None, "'tiles' is the raw (zcyx, c being R, G, B) and 'points' the "
                    "label, the class of each centroid at its pixel (zyx); the other params are the same on both")
    label = array == "points"
    for key in ("classes", "coordinates", "outside"):
        if not label and params.get(key) is not None:
            raise ValueError(f"params.{key} belongs to array 'points', the label")
    classes, corner, drop = params.get("classes"), True, False
    if label:
        if params.get("tables") is None:
            raise ValueError("array 'points' needs params.tables: the member name of a tile's table from the "
                             "tile's folder, such as '../centroids/{stem}.mat'")
        if classes is not None and (not isinstance(classes, list) or not classes or len(classes) > 255
                                    or len(set(classes)) != len(classes)
                                    or not all(isinstance(c, int) and not isinstance(c, bool) for c in classes)):
            raise ValueError(f"params.classes must list each {TYPES} value once, as whole numbers in the order "
                             f"of their label ids (at most 255), e.g. [0, 1, 2], got {classes!r}")
        corner = _choice(params, "coordinates", COORDINATES, None, "The files do not say where a whole coordinate "
                         "lies. 'corner': at the top left corner of a pixel, so x, y is in the pixel of column "
                         "floor(x), row floor(y), as QuPath and ImageJ count (points exported from them). "
                         "'centre': at the centre of a pixel, so the pixel is floor(x + 0.5), floor(y + 0.5), as "
                         "numpy and scikit-image count (centroids computed from a mask). Both count from 0"
                         ) == "corner"
        drop = _choice(params, "outside", OUTSIDE, "error", "'error' raises when a point lies outside its tile, "
                       "'drop' leaves such points out") == "drop"
    canvas = params.get("canvas")
    if canvas is not None and (not isinstance(canvas, list) or len(canvas) != 2 or not all(
            isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in canvas)):
        raise ValueError(f"params.canvas must be [height, width] in pixels, got {canvas!r}")
    z = _open_zip(url, io)
    try:
        planes = _choose([n for n in z.namelist() if not n.endswith("/")], url, params)
        tables = _tables(z, url, planes, classes) if label else None
        height, width, nm = _header(z, url, planes[0][0])
        out = _Planes(z, url, planes, tuple(canvas or (0, 0)), nm, tables, corner, drop)
        if canvas is None:
            raise ValueError(out.measure())
        out.size(0, (height, width))        # the first tile against the canvas now, the others when read
        if label:
            out.read({"z": 0, "y": slice(0, 1), "x": slice(0, 1)})     # and the first table against its tile
        return out
    except BaseException:
        z.close()
        raise
