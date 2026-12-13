"""RGB images chosen from the members of one zip, each an 8-bit RGB or RGBA PNG or an uncompressed 24 or 32 bit
BMP (told apart by the first bytes), one image per z plane with R, G, B as the c axis (`zcyx`, uint8); or, with
`params.points`, the control points that a MATLAB v5 MAT-file holds for each of those images, marked on its grid
(`zyx`, uint16).

A table is one variable of a .mat file, a real numeric array of N rows and 2 columns as MATLAB's Control Point
Selection tool (cpselect) saves it: column 1 is x and column 2 is y, in pixels counted from 1 with whole numbers at
pixel centres, so a point lies in the pixel of row floor(y - 0.5), column floor(x - 0.5) counted from 0. The label
is 0 where there is no point and the point's row number in its table, from 1, at its pixel (or in a disc of
`radius` pixels). cpselect saves two tables per image pair, row i of one being the same landmark as row i of the
other, so the same id marks the same landmark in the two images of a pair.

An image and a .mat file belong together when their file names (without folders and extension) are equal, or,
with `params.pair_by`, when that regular expression finds the same text in both. With `params.tables` an array
holds the images that have a table (or, with `unpaired`, those that have none), so a raw and its label with the
same `images`, `tables` and `pair_by` pair plane for plane.

The MAT-file is parsed here (level 5: a 128-byte header, then one element per variable, usually zlib-compressed)
with numpy and the standard library. `open_array` reads the zip's directory, the header of the first image, and
for a label the tables of at most EAGER bytes (and the first one whatever its size); a longer .mat file, which
holds more than points, is read when `read` reaches its plane. `read` decodes the images of the planes it is asked
for.
"""
import re
import struct
import zlib
from collections import Counter
from fnmatch import fnmatchcase
from typing import BinaryIO, NamedTuple
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "png-bmp-zip-mat5-control-points-krokicki-245"
PNG = b"\x89PNG\r\n\x1a\n"
BMP = b"BM"
HEADER = 54             # the bytes that state either format's kind and size: a PNG's IHDR ends at 33, a BMP's at 54
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
SHOWN = 40              # folders or variables listed in an error before it is cut
EAGER = 1 << 16         # a .mat file up to this many bytes is read at open: a file of two point tables is under 1 KB
MAX_POINTS = 65535      # ids are uint16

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
HEAD = 4096             # bytes of a variable read (and inflated) to learn its name, class and dimensions

Key = tuple[str, ...]                       # what joins an image to its table
Marks = tuple[np.ndarray, np.ndarray]       # (row, column) of every point of one image, in table order


def _stem(member: str) -> str:
    """A member's file name without its folders and its extension."""
    leaf = member.rpartition("/")[2]
    return leaf.rpartition(".")[0] or leaf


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


# ---- images

def _header(head: bytes, name: str) -> tuple[str, int, int]:
    """(format, height, width) from a file's first HEADER bytes. Raises for a file that is neither format, and for
    a PNG or BMP of a kind this snippet does not read."""
    if head[:8] == PNG:
        if len(head) < 29 or head[12:16] != b"IHDR":
            raise ValueError(f"{name}: a PNG without a complete IHDR chunk in its first {len(head)} bytes")
        width, height, depth, kind = struct.unpack_from(">IIBB", head, 16)
        if depth != 8 or kind not in (2, 6):
            raise ValueError(f"{name}: a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG; {NAME} reads 8 "
                             "bit RGB PNGs, with or without alpha")
        return "PNG", height, width
    if head[:2] == BMP:
        if len(head) < HEADER:
            raise ValueError(f"{name}: a BMP of {len(head)} bytes has no complete header")
        size, width, height, planes, bits, compression = struct.unpack_from("<IiiHHI", head, 14)
        if size < 40 or planes != 1 or bits not in (24, 32) or compression != 0 or width <= 0 or height == 0:
            raise ValueError(f"{name}: a BMP with header size {size}, {width}x{height} (width x height), {bits} "
                             f"bits per pixel, compression {compression}; {NAME} reads uncompressed 24 and 32 bit "
                             "BMP (BITMAPINFOHEADER or later, BI_RGB) only")
        return "BMP", abs(height), width
    raise ValueError(f"{name} is neither a PNG nor a BMP (starts {head[:8]!r})")


def _bmp(data: bytes, name: str) -> np.ndarray:
    """An uncompressed 24 or 32 bit BMP, its header already checked by `_header`, as (Y, X, 3): R, G, B, row 0 the
    top of the picture.

    The file stores B, G, R (and, at 32 bits, a fourth byte that BI_RGB leaves unused) per pixel, in rows padded
    to a multiple of 4 bytes, the bottom row first when the header's height is positive."""
    offset = struct.unpack_from("<I", data, 10)[0]
    size, width, height, _, bits = struct.unpack_from("<IiiHH", data, 14)
    rows, step, stride = abs(height), bits // 8, (width * bits + 31) // 32 * 4
    if offset < 14 + size or offset + rows * stride > len(data):
        raise ValueError(f"{name}: BMP pixel data at byte {offset} ({rows} rows of {stride} bytes) does not fit "
                         f"the file's {len(data)} bytes after its {14 + size}-byte header")
    a = np.frombuffer(data, np.uint8, rows * stride, offset).reshape(rows, stride)[:, :width * step]
    a = a.reshape(rows, width, step)[:, :, 2::-1]       # B, G, R[, unused] as stored -> R, G, B
    return a[::-1] if height > 0 else a                 # positive height: the file's first row is the bottom one


def _image(z: ZipFile, name: str, member: str, size: tuple[int, int]) -> np.ndarray:
    """The image of one member as (3, height, width) uint8: R, G, B as stored, without a PNG's alpha sample."""
    data = z.read(member)                   # zipfile inflates the member and checks its CRC
    kind, height, width = _header(data[:HEADER], name)
    if (height, width) != size:
        raise ValueError(f"{name} is {height}x{width} (height x width), but the array's first image is "
                         f"{size[0]}x{size[1]}; the images of one array must agree (nothing is padded or "
                         "resampled), so params.images must choose images of one size")
    a = np.asarray(imagecodecs.png_decode(data)) if kind == "PNG" else _bmp(data, name)
    if a.ndim != 3 or a.shape[:2] != size or a.shape[2] not in (3, 4) or a.dtype != np.uint8:
        raise ValueError(f"{name}: the {kind} decoded as {a.dtype} {list(a.shape)}, not uint8 "
                         f"[{height}, {width}, 3 or 4] as its header says")
    return np.ascontiguousarray(np.moveaxis(a[:, :, :3], 2, 0))


# ---- MAT-file tables

class _Var(NamedTuple):
    name: str
    mclass: int
    flags: int
    dims: tuple[int, ...]
    xy: np.ndarray | None       # the values of a variable that is a point table, (N, 2) float64; None of any other
    why: str                    # why it is not a point table

    def describe(self) -> str:
        what = f"{self.name!r} ({CLASSES.get(self.mclass, f'class {self.mclass}')} {list(self.dims)}"
        if self.xy is not None and len(self.xy):
            (x0, y0), (x1, y1) = self.xy.min(0).tolist(), self.xy.max(0).tolist()
            what += f": column 1 (x) from {x0:g} to {x1:g}, column 2 (y) from {y0:g} to {y1:g}"
        return what + ")"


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


def _variable(fh: BinaryIO, mtype: int, n: int) -> _Var | None:
    """The variable whose top-level element (type `mtype`, `n` bytes after its tag) starts at the file's position:
    its name, class and dimensions from the element's first HEAD bytes, and all of it only when it is a point
    table. None for an element without a name (an empty one, or an opaque object)."""
    first = fh.read(min(n, HEAD))
    if mtype == MI_COMPRESSED:
        inflate = zlib.decompressobj()
        buf = inflate.decompress(first, HEAD)
    elif mtype == MI_MATRIX:
        buf = struct.pack("<II", mtype, n) + first
    else:
        raise ValueError(f"type {mtype}, neither miMATRIX ({MI_MATRIX}) nor miCOMPRESSED ({MI_COMPRESSED})")
    inner, size = struct.unpack_from("<II", buf, 0)
    if inner != MI_MATRIX:
        raise ValueError(f"an element of type {inner} where a miMATRIX ({MI_MATRIX}) belongs")
    if size == 0:
        return None
    t, count, start, pos = _tag(buf, 8)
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
        raise ValueError(f"a name of type {t} and {count} bytes, not miINT8 within the first {len(buf)} bytes")
    name = buf[start:start + count].decode("latin-1")
    why = ("not a numeric array" if mclass not in NUMERIC else "complex" if flags & COMPLEX else
           "not of N rows and 2 columns" if len(dims) != 2 or dims[1] != 2 else
           f"of more than {MAX_POINTS} rows" if dims[0] > MAX_POINTS else "")
    if why:
        return _Var(name, mclass, flags, dims, None, why)
    rest = fh.read(n - len(first))          # a point table is small: all of its element
    if mtype == MI_COMPRESSED:
        buf += inflate.decompress(inflate.unconsumed_tail + rest) + inflate.flush()
    else:
        buf += rest
    t, count, start, _ = _tag(buf, pos)
    if t not in STORED:
        raise ValueError(f"variable {name!r}: its data is of type {t}, not a numeric type")
    stored = np.dtype(STORED[t])        # MATLAB stores a double array in a narrower type when the values fit
    if count != dims[0] * 2 * stored.itemsize or start + count > len(buf):
        raise ValueError(f"variable {name!r}: its data is {count} bytes of {stored}, of which {len(buf) - start} "
                         f"are there, not {dims[0] * 2} values")
    xy = np.frombuffer(buf, stored, dims[0] * 2, start).reshape((dims[0], 2), order="F").astype(np.float64)
    return _Var(name, mclass, flags, dims, xy, "")


def _variables(fh: BinaryIO, name: str) -> list[_Var]:
    """The named variables of a MAT-file, in file order. `fh` need only read forwards (a zip member's stream)."""
    head = fh.read(MAT_HEADER)
    if len(head) < MAT_HEADER or head[:len(MAT)] != MAT:
        raise ValueError(f"{name}: not a MATLAB v5 MAT-file: it starts {head[:20]!r} (a v7.3 file is HDF5)")
    if head[126:128] != b"IM":
        raise ValueError(f"{name}: endian indicator {head[126:128]!r}, not b'IM': a big-endian (b'MI') or damaged "
                         "MAT-file, which this snippet does not read")
    found, pos = [], MAT_HEADER
    while True:
        tag = fh.read(8)
        if not tag:
            return found
        try:
            if len(tag) < 8:
                raise ValueError("the file ends inside its tag")
            mtype, n = struct.unpack("<II", tag)
            var = _variable(fh, mtype, n)
        except (ValueError, struct.error, zlib.error) as e:
            raise ValueError(f"{name}: the element at byte {pos} is not a MAT v5 variable: {e}") from None
        if var is not None:
            found.append(var)
        pos += 8 + n                    # top-level elements follow each other without padding
        fh.seek(pos)                    # forwards: a zip member's stream inflates and drops what lies between


def _marks(z: ZipFile, url: str, member: str, key: str, size: tuple[int, int], image: str) -> Marks:
    """The points of table `key` of one .mat member as (row, column) of the image `image`, counted from 0."""
    name, (h, w) = f"{url}::{member}", size
    with z.open(member) as fh:
        found = _variables(fh, name)
    holds = ", ".join(v.describe() for v in found[:SHOWN]) or "no variables"
    holds = (f"The file holds (class [rows, columns]): {holds}{', ...' if len(found) > SHOWN else ''}. Its image "
             f"{image} is {h}x{w} pixels (height x width): a table marked on it has x from 0.5 to {w + 0.5:g} and "
             f"y from 0.5 to {h + 0.5:g}")
    var = next((v for v in found if v.name == key), None)
    if var is None:
        raise ValueError(f"{name}: no variable {key!r} for params.points. {holds}")
    if var.xy is None:
        raise ValueError(f"{name}: variable {var.describe()} is {var.why}; params.points names a point table, a "
                         f"real numeric variable of N rows and 2 columns (x, y). {holds}")
    x, y = var.xy[:, 0], var.xy[:, 1]
    outside = np.flatnonzero(~((x >= 0.5) & (x <= w + 0.5) & (y >= 0.5) & (y <= h + 0.5)))     # NaN is outside
    if outside.size:
        k = int(outside[0])
        raise ValueError(f"{name}: {outside.size} of the {len(x)} points of {key!r} lie outside the image, the "
                         f"first is row {k + 1}: x={x[k]:g} y={y[k]:g}. The table was not marked on this image "
                         f"(the pair's other image has the other table). {holds}")
    # MATLAB's pixel k (from 1) spans [k - 0.5, k + 0.5); a point on the image's far edge goes to the last pixel
    return (np.minimum(np.floor(y - 0.5).astype(np.int64), h - 1),
            np.minimum(np.floor(x - 0.5).astype(np.int64), w - 1))


def _paint(marks: Marks, h: int, w: int, radius: int) -> np.ndarray:
    """The plane of one image: 0, and a point's row number (from 1) at its pixel, or on every pixel within `radius`
    of it that has no nearer point. Of two points equally near (so also of two in one pixel) the one earlier in
    the table is kept."""
    rows, cols = marks
    out = np.zeros((h, w), np.uint16)
    if radius == 0:
        flat, first = np.unique(rows * w + cols, return_index=True)
        out.flat[flat] = first + 1
        return out
    best = np.full((h, w), radius * radius + 1, np.int64)       # squared distance to the nearest point so far
    for i, (r, c) in enumerate(zip(rows.tolist(), cols.tolist()), 1):       # in table order: only a nearer replaces
        ya, yb, xa, xb = max(r - radius, 0), min(r + radius + 1, h), max(c - radius, 0), min(c + radius + 1, w)
        d2 = (np.arange(ya, yb)[:, None] - r) ** 2 + (np.arange(xa, xb)[None, :] - c) ** 2
        nearer = d2 < best[ya:yb, xa:xb]
        best[ya:yb, xa:xb][nearer] = d2[nearer]
        out[ya:yb, xa:xb][nearer] = i
    return out


# ---- the array

class _Planes:
    """One image per z plane: its red, green and blue samples (`zcyx`), or its table's points painted on its grid
    (`zyx`). The last plane made is kept, so the patches and c planes of one image cost one decoding."""
    access = "plane"            # one file per z plane: any y/x region costs inflating and decoding that whole image
    voxel_size_nm = None        # nothing in the files is a pixel size (README: Voxel size)

    def __init__(self, z: ZipFile, url: str, pairs: list[tuple[str, str | None]], size: tuple[int, int],
                 points: str | None, radius: int):
        self._z, self._url, self._pairs, self._size, self._points, self._radius = z, url, pairs, size, points, radius
        if points is None:
            self.axes, self.shape, self.dtype = "zcyx", (len(pairs), 3, *size), np.dtype("uint8")
        else:
            self.axes, self.shape, self.dtype = "zyx", (len(pairs), *size), np.dtype("uint16")
        self._marks: dict[int, Marks] = {}
        self._last: tuple[int, np.ndarray] | None = None
        if points is not None:      # the short tables now, so that a wrong params.points or a point outside its
            for k, (_, table) in enumerate(pairs):      # image is an error of open; the first whatever its size
                if k == 0 or z.getinfo(table).file_size <= EAGER:
                    self._table(k)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._pairs))[z])[idx].copy()     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._pairs))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            member = self._pairs[k][0]
            self._last = (k, _image(self._z, f"{self._url}::{member}", member, self._size) if self._points is None
                          else _paint(self._table(k), *self._size, self._radius))
        return self._last[1]

    def _table(self, k: int) -> Marks:
        if k not in self._marks:
            image, table = self._pairs[k]
            self._marks[k] = _marks(self._z, self._url, table, self._points, self._size, image)
        return self._marks[k]


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when the server allows it, else staged whole."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _pattern(params: dict, key: str, example: str) -> str | None:
    value = params.get(key)
    if value is not None and (not isinstance(value, str) or not value):
        raise ValueError(f"params.{key} must be a member name pattern such as {example!r}, got {value!r}")
    return value


def _keys(members: list[str], pair_by: re.Pattern | None, what: str) -> dict[Key, str]:
    """Each member under the text that joins an image to its table: the whole file name (without folders and
    extension), or what params.pair_by finds in it (its groups, when it has any)."""
    out: dict[Key, str] = {}
    for member in members:
        key: Key = (_stem(member),)
        if pair_by is not None:
            m = pair_by.search(key[0])
            if m is None:
                raise ValueError(f"params.pair_by {pair_by.pattern!r} finds nothing in the file name {key[0]!r} of "
                                 f"the {what} {member}; it must find, in every image and table chosen, the part "
                                 "of the name that an image and its table share")
            key = tuple(g or "" for g in m.groups()) if m.groups() else (m.group(0),)
        other = out.setdefault(key, member)
        if other != member:
            raise ValueError(f"two {what}s have the same name to pair by, {' '.join(map(repr, key))}: {other} and "
                             f"{member}; " + ("params.pair_by must find a text that only one of them has"
                                              if pair_by is not None else
                                              f"the pattern must choose the {what}s of one folder"))
    return out


def _choose(names: list[str], url: str, params: dict) -> list[tuple[str, str | None]]:
    """The array's planes, (image member, its table member or None), in the order of the image member names."""
    images = _pattern(params, "images", "HeLa/lmd63x/*.BMP")
    tables = _pattern(params, "tables", "HeLa/annotations/*.mat")
    pair_by, unpaired, count = params.get("pair_by"), params.get("unpaired", False), params.get("count")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if not isinstance(unpaired, bool):
        raise ValueError(f"params.unpaired must be true or false, got {unpaired!r}")
    if pair_by is not None:
        try:
            pair_by = re.compile(pair_by) if isinstance(pair_by, str) and pair_by else None
        except re.error as e:
            raise ValueError(f"params.pair_by {params['pair_by']!r} is not a regular expression: {e}") from None
        if pair_by is None:
            raise ValueError("params.pair_by must be a regular expression such as '_m\\d+_', got "
                             f"{params['pair_by']!r}")
    if images is None:
        raise ValueError("params.images is required: the member name pattern of the images, such as "
                         f"'HeLa/lmd63x/*.BMP'; {url} has {_folders(names)}")
    chosen = sorted(n for n in names if fnmatchcase(n, images))
    if not chosen:
        raise ValueError(f"no member of {url} matches params.images {images!r}; the zip has {_folders(names)}")
    if tables is None:
        if pair_by is not None or unpaired or params.get("points") is not None:
            raise ValueError("params.points, params.pair_by and params.unpaired need params.tables: the member "
                             f"name pattern of the .mat files, such as 'HeLa/annotations/*.mat'; {url} has "
                             f"{_folders(names)}")
        pairs: list[tuple[str, str | None]] = [(m, None) for m in chosen]
    else:
        found = sorted(n for n in names if fnmatchcase(n, tables))
        if not found:
            raise ValueError(f"no member of {url} matches params.tables {tables!r}; the zip has {_folders(names)}")
        by_image, by_table = _keys(chosen, pair_by, "image"), _keys(found, pair_by, "table")
        both = [(member, by_table[key]) for key, member in by_image.items() if key in by_table]
        if not both:
            (ki, mi), (kt, mt) = next(iter(by_image.items())), next(iter(by_table.items()))
            raise ValueError(f"none of the {len(found)} tables of params.tables {tables!r} belongs to any of the "
                             f"{len(chosen)} images of params.images {images!r}: they are paired by "
                             + ("what params.pair_by finds in the file name" if pair_by is not None else
                                "the file name without folders and extension")
                             + f", which is {' '.join(map(repr, ki))} for the image {mi} and "
                             f"{' '.join(map(repr, kt))} for the table {mt}. Set params.pair_by to a regular "
                             "expression that finds the part of the name the two share, e.g. '_m\\d+_'")
        pairs = [(m, None) for k, m in by_image.items() if k not in by_table] if unpaired else both
        if not pairs:
            raise ValueError(f"params.unpaired chooses the images without a table, and each of the {len(chosen)} "
                             f"images of params.images {images!r} has one under params.tables {tables!r}")
    if count is not None and count != len(pairs):
        which = "" if tables is None else (f", of which {len(pairs)} have "
                                           f"{'no' if unpaired else 'a'} table among the {len(found)} of "
                                           f"params.tables {tables!r}")
        raise ValueError(f"params.count is {count}, but the array has {len(pairs)} planes: params.images "
                         f"{images!r} matches {len(chosen)} members{which}")
    return pairs


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one zip, got {len(src.urls)} urls; the patterns for the files inside it go "
                         "in params.images and params.tables")
    url = src.urls[0]
    if "::" in url[max(url.find("/", url.find("://") + 3), 0):]:
        raise ValueError(f"{url}: the url names the zip and nothing inside it; the patterns for the files inside "
                         "it go in params.images and params.tables")
    points, radius = params.get("points"), params.get("radius", 0)
    if points is not None and (not isinstance(points, str) or not points):
        raise ValueError(f"params.points must be the name of a variable of the .mat files, got {points!r}")
    if isinstance(radius, bool) or not isinstance(radius, int) or radius < 0:
        raise ValueError(f"params.radius must be a whole number of pixels >= 0, got {radius!r}")
    if points is None and radius:
        raise ValueError("params.radius belongs to a label, which params.points selects: the name of the point "
                         "table to read from each .mat file")
    if points is not None and params.get("unpaired"):
        raise ValueError("params.unpaired chooses the images without a table, which have no points: it is for a "
                         "raw, without params.points")
    z = _open_zip(url, io)
    try:
        pairs = _choose([n for n in z.namelist() if not n.endswith("/")], url, params)
        with z.open(pairs[0][0]) as fh:
            _, height, width = _header(fh.read(HEADER), f"{url}::{pairs[0][0]}")
        return _Planes(z, url, pairs, (height, width), points, radius)
    except BaseException:
        z.close()
        raise
