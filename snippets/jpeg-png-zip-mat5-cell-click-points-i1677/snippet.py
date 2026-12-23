"""Colour photographs chosen by pattern from the members of one zip, each an 8-bit RGB or RGBA PNG or a
three-component JPEG (told apart by the first bytes), one image per z plane with R, G, B as the c axis (`zcyx`,
uint8); or, with `params.points`, the clicks that a MATLAB v5 MAT-file holds for each of those images, marked on
its grid (`zyx`, uint16).

A click table is one variable of a .mat file, a cell array with one cell per gameplay: a cell is empty or a real
numeric table of n rows and 3 columns, x, y and a code. This is how the TuberSpot crowdsourcing game's clicks
are deposited (zenodo 6407153, variable `clicks_analisis`). Nothing in the deposit says what the code is or
where x and y are counted from, so the binding says both: `codes` lists the values of column 3 whose rows are
marked, and `origin` the corner the coordinates start at. A wrong or missing choice raises with what the files
hold. The label is 0 where there is no click and, at the pixel of a kept click, the number of its row in its
file, counting the rows of every cell in file order from 1: one id per click, the same id whatever `codes`
keeps. These are single clicks of many players, several on one object; the files hold no consensus positions.

An image and a .mat file belong together when the names of their folders and their file names without extension
are equal (`images/+10/Im_49.png`, `clicks/+10/Im_49.mat`); `params.pairs` names the table of an image where they
are not. A raw and its label with the same `images` and `size` hold the same images in the same order.

The MAT-file is parsed here (level 5: a 128-byte header, then one element per variable, usually
zlib-compressed) with numpy and the standard library. `open_array` reads the zip's directory, the header of
every matched image and, for a label, the tables of the array's images (a few KB each); `read` decodes the
images of the planes it is asked for.
"""
import struct
import zlib
from collections import Counter
from fnmatch import fnmatchcase
from typing import NamedTuple
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "jpeg-png-zip-mat5-cell-click-points-i1677"
PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
PNG_KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
HEAD = 1 << 16          # bytes of a JPEG read first when only its header is wanted
SHOWN = 12              # folders, sizes, files or variables an error lists before it is cut
MAX_TABLE = 1 << 26     # bytes of a .mat file, stored or inflated: a click table is a few KB
MAX_CLICKS = 65535      # ids are uint16
ORIGINS = ("bottom-left", "top-left")
LABEL_ONLY = ("tables", "pairs", "codes", "origin", "outside")

MAT = b"MATLAB 5.0 MAT-file"
MAT_HEADER = 128        # descriptive text, subsystem offset, version, then the endian indicator
MI_INT8, MI_INT32, MI_UINT32, MI_MATRIX, MI_COMPRESSED = 1, 5, 6, 14, 15
STORED = {1: "i1", 2: "u1", 3: "<i2", 4: "<u2", 5: "<i4", 6: "<u4", 7: "<f4", 9: "<f8", 12: "<i8", 13: "<u8"}
CELL, OPAQUE = 1, 17    # OPAQUE is the one class whose element has no dimensions before its name
NUMERIC = range(6, 16)  # the array classes double, single and the eight integer types
CLASSES = {1: "cell", 2: "struct", 3: "object", 4: "char", 5: "sparse", 6: "double", 7: "single", 8: "int8",
           9: "uint8", 10: "int16", 11: "uint16", 12: "int32", 13: "uint32", 14: "int64", 15: "uint64",
           16: "function handle", 17: "opaque"}
COMPLEX = 0x08          # bit of the array flags' second byte

Size = tuple[int, int]                              # (height, width)
Marks = tuple[np.ndarray, np.ndarray, np.ndarray]   # (row, column, id) of every kept click of one image


def _cut(items: list[str], total: int | None = None) -> str:
    total = len(items) if total is None else total
    return "; ".join(items[:SHOWN]) + (f"; and {total - SHOWN} more" if total > SHOWN else "")


def _folders(names: list[str]) -> str:
    """What a zip offers a pattern: its folders, with the number and the extensions of the files directly in each."""
    count: dict[str, Counter] = {}
    for n in names:
        folder, _, leaf = n.rpartition("/")
        count.setdefault(folder + "/" if folder else "(top level)", Counter())[
            "." + leaf.rpartition(".")[2] if "." in leaf.strip(".") else "(no extension)"] += 1
    return _cut([f"{folder} ({', '.join(f'{k} {ext}' for ext, k in sorted(exts.items()))})"
                 for folder, exts in sorted(count.items())])


def _key(member: str) -> tuple[str, str]:
    """What joins an image to its table: the name of the member's folder and its file name without extension."""
    folder, _, leaf = member.rpartition("/")
    return folder.rpartition("/")[2], leaf.rpartition(".")[0] or leaf


# ---- images

def _jpeg_frame(data: bytes) -> tuple[int, int, int, int] | None:
    """(precision, height, width, components) from the frame header (SOFn) of the JPEG whose first bytes are
    `data`, or None when the frame header lies past them."""
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            raise ValueError("no marker where one is due")
        marker = data[i + 1]
        if marker == 0xFF:                                      # a fill byte before a marker
            i += 1
        elif marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:  # markers without a segment
            i += 2
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):   # SOFn: length, precision, Y, X, Nf
            if i + 10 > len(data):
                return None
            return struct.unpack(">BHHB", data[i + 4:i + 10])
        elif marker in (0xD9, 0xDA):
            raise ValueError("image data before any frame header")
        else:
            i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return None


def _size(head: bytes, name: str, more: bytes = b"") -> Size | None:
    """(height, width) of the image whose first bytes are `head` (+ `more`), or None for a JPEG whose frame
    header lies past them. Raises for a file that is neither format or of a kind this snippet does not read."""
    if head[:8] == PNG:
        if len(head) < 29 or head[12:16] != b"IHDR":
            raise ValueError(f"{name}: a PNG cut short or without an IHDR chunk")
        width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
        if depth != 8 or kind not in (2, 6):
            raise ValueError(f"{name}: a {depth}-bit {PNG_KINDS.get(kind, f'colour type {kind}')} PNG; {NAME} "
                             "reads 8-bit RGB PNGs, with or without alpha")
        return height, width
    if head[:3] != JPEG:
        raise ValueError(f"{name} is neither a JPEG nor a PNG (starts {head[:8]!r})")
    try:
        frame = _jpeg_frame(head + more)
    except (ValueError, struct.error) as e:
        raise ValueError(f"{name}: not a readable JPEG header ({e})") from None
    if frame is None:
        return None
    precision, height, width, components = frame
    if precision != 8 or components != 3:
        raise ValueError(f"{name}: a JPEG of {precision} bits and {components} component(s); {NAME} reads 8-bit "
                         "three-component (colour) JPEGs")
    return height, width


def _header(z: ZipFile, member: str, name: str) -> Size:
    """(height, width) of an image member from its header: its first bytes are inflated, not the member."""
    with z.open(member) as fh:
        head = fh.read(32)                      # a PNG's signature and IHDR
        size = _size(head, name)
        if size is None:                        # a JPEG: its frame header follows its metadata segments
            more = fh.read(HEAD)
            size = _size(head, name, more)
            if size is None:                    # metadata (EXIF, a thumbnail) longer than HEAD
                size = _size(head, name, more + fh.read())
    if size is None:
        raise ValueError(f"{name}: a JPEG without a frame header")
    return size


def _image(z: ZipFile, member: str, name: str, size: Size) -> np.ndarray:
    """The image of one member as (3, height, width) uint8: R, G, B as stored, without a PNG's alpha sample."""
    data = z.read(member)                       # zipfile inflates the member and checks its CRC
    if _size(data[:32], name, data[32:]) != size:
        raise ValueError(f"{name}: the member's header no longer states {size[0]}x{size[1]} (height x width)")
    a = np.asarray(imagecodecs.png_decode(data) if data[:8] == PNG else imagecodecs.jpeg_decode(data))
    if a.dtype != np.uint8 or a.ndim != 3 or a.shape[:2] != size or a.shape[2] not in (3, 4):
        raise ValueError(f"{name}: decoded as {a.dtype} {list(a.shape)}, not uint8 [{size[0]}, {size[1]}, 3 or 4] "
                         "as its header says")
    return np.ascontiguousarray(np.moveaxis(a[:, :, :3], 2, 0))


# ---- MAT-file click tables

class _Element(NamedTuple):
    name: str
    mclass: int
    dims: tuple[int, ...]
    complex: bool
    value: np.ndarray | list | None     # a numeric array's real part, a cell array's elements, None of any other

    def empty(self) -> bool:
        return 0 in self.dims or not self.dims

    def kind(self) -> str:
        return f"{'complex ' if self.complex else ''}{CLASSES.get(self.mclass, f'class {self.mclass}')}"

    def describe(self) -> str:
        what = f"{self.name!r} ({self.kind()} {list(self.dims)}"
        if isinstance(self.value, list):
            cells = Counter("empty" if c.empty() else
                            f"n x {c.dims[1]} {c.kind()}" if len(c.dims) == 2 else f"{c.kind()} {list(c.dims)}"
                            for c in self.value)
            what += ": " + ", ".join(f"{k} cells {shape}" for shape, k in cells.most_common(4))
        return what + ")"


def _tag(buf: bytes, pos: int) -> tuple[int, int, int, int]:
    """(type, byte count, data offset, next element's offset) of the element whose tag is at `pos`. A small
    element (1 to 4 data bytes) packs type and count into the first word and the data into the second."""
    word, = struct.unpack_from("<I", buf, pos)
    if word >> 16:
        if word >> 16 > 4:
            raise ValueError(f"a small data element of {word >> 16} bytes")
        return word & 0xFFFF, word >> 16, pos + 4, pos + 8
    n, = struct.unpack_from("<I", buf, pos + 4)
    if pos + 8 + n > len(buf):
        raise ValueError(f"an element of {n} bytes at byte {pos} of {len(buf)}")
    return word, n, pos + 8, pos + 8 + n + (-n % 8)


def _matrix(buf: bytes, pos: int) -> tuple[_Element, int]:
    """The array whose miMATRIX element starts at `pos`, and the offset of what follows it."""
    t, n, start, after = _tag(buf, pos)
    if t != MI_MATRIX:
        raise ValueError(f"an element of type {t} where a miMATRIX ({MI_MATRIX}) belongs")
    if n == 0:                                  # an array written as nothing at all
        return _Element("", 0, (0, 0), False, None), after
    t, count, at, pos = _tag(buf, start)
    if t != MI_UINT32 or count != 8:
        raise ValueError(f"array flags of type {t} and {count} bytes, not miUINT32 and 8")
    word, = struct.unpack_from("<I", buf, at)
    mclass, flags = word & 0xFF, (word >> 8) & 0xFF
    if mclass == OPAQUE:
        return _Element("", mclass, (), False, None), after
    t, count, at, pos = _tag(buf, pos)
    if t != MI_INT32 or count % 4:
        raise ValueError(f"dimensions of type {t} and {count} bytes, not miINT32")
    dims = struct.unpack_from(f"<{count // 4}i", buf, at)
    t, count, at, pos = _tag(buf, pos)
    if t != MI_INT8:
        raise ValueError(f"a name of type {t}, not miINT8")
    name = buf[at:at + count].decode("latin-1")
    total = int(np.prod(dims, dtype=np.int64)) if dims and min(dims) >= 0 else -1
    value: np.ndarray | list | None = None
    if mclass == CELL:
        value = []
        for _ in range(max(total, 0)):
            if pos >= start + n:
                raise ValueError(f"cell array {name!r} {list(dims)} ends after {len(value)} cells")
            cell, pos = _matrix(buf, pos)
            value.append(cell)
    elif mclass in NUMERIC:
        t, count, at, _ = _tag(buf, pos)
        if t not in STORED:
            raise ValueError(f"data of type {t}, not a numeric type")
        stored = np.dtype(STORED[t])            # MATLAB stores an array in a narrower type when the values fit
        if total < 0 or count != total * stored.itemsize:
            raise ValueError(f"{count} bytes of {stored} for an array of dimensions {list(dims)}")
        value = np.frombuffer(buf, stored, total, at).reshape(dims, order="F")
    return _Element(name, mclass, dims, bool(flags & COMPLEX), value), after


def _variables(data: bytes, name: str) -> list[_Element]:
    """The named variables of a MAT-file, in file order."""
    if len(data) < MAT_HEADER or data[:len(MAT)] != MAT:
        raise ValueError(f"{name}: not a MATLAB v5 MAT-file: it starts {data[:20]!r} (a v7.3 file is HDF5)")
    if data[126:128] != b"IM":
        raise ValueError(f"{name}: endian indicator {data[126:128]!r}, not b'IM': a big-endian (b'MI') or "
                         f"damaged MAT-file, which {NAME} does not read")
    found, pos = [], MAT_HEADER
    while pos < len(data):
        try:
            mtype, n = struct.unpack_from("<II", data, pos)
            if pos + 8 + n > len(data):
                raise ValueError(f"{n} bytes are stated and {len(data) - pos - 8} are there")
            if mtype == MI_COMPRESSED:
                inflate = zlib.decompressobj()
                buf = inflate.decompress(data[pos + 8:pos + 8 + n], MAX_TABLE)
                if inflate.unconsumed_tail:
                    raise ValueError(f"it inflates to more than {MAX_TABLE} bytes")
            elif mtype == MI_MATRIX:
                buf = data[pos:pos + 8 + n]
            else:
                raise ValueError(f"type {mtype}, neither miMATRIX ({MI_MATRIX}) nor miCOMPRESSED ({MI_COMPRESSED})")
            var = _matrix(buf, 0)[0]
        except (ValueError, struct.error, zlib.error) as e:
            raise ValueError(f"{name}: the element at byte {pos} is not a MAT v5 variable: {e}") from None
        if var.name:
            found.append(var)
        pos += 8 + n                            # top-level elements follow each other without padding
    return found


class _Table(NamedTuple):
    """Every row of every cell of one click table, in file order."""
    xy: np.ndarray          # (N, 2) float64: columns 1 and 2
    code: np.ndarray        # (N,) float64: column 3
    cell: np.ndarray        # (N,) the row's cell, from 1
    row: np.ndarray         # (N,) the row's number within its cell, from 1
    repeats: np.ndarray     # (N,) bool: the row has the x and y of the row after it in its cell


def _table(z: ZipFile, member: str, name: str, key: str) -> _Table:
    """The click table `key` of one .mat member."""
    if z.getinfo(member).file_size > MAX_TABLE:
        raise ValueError(f"{name}: {z.getinfo(member).file_size} bytes, more than a click table has; {NAME} reads "
                         f".mat files up to {MAX_TABLE} bytes")
    found = _variables(z.read(member), name)
    holds = "The file holds: " + (_cut([v.describe() for v in found]) or "no variables")
    var = next((v for v in found if v.name == key), None)
    if var is None:
        raise ValueError(f"{name}: no variable {key!r} for params.points. {holds}")
    if not isinstance(var.value, list):
        raise ValueError(f"{name}: variable {var.describe()} is not a cell array; params.points names a cell array "
                         f"with one cell per gameplay, each empty or a real table of n rows and 3 columns (x, y, "
                         f"code). {holds}")
    parts = []
    for k, c in enumerate(var.value, 1):
        if c.empty():
            continue
        if not isinstance(c.value, np.ndarray) or c.complex or len(c.dims) != 2 or c.dims[1] != 3:
            raise ValueError(f"{name}: cell {k} of {key!r} is {c.kind()} {list(c.dims)}, not a real numeric table "
                             f"of n rows and 3 columns (x, y, code). {holds}")
        a = c.value.astype(np.float64)
        repeats = np.append((a[1:, :2] == a[:-1, :2]).all(1), False)
        parts.append((a[:, :2], a[:, 2], np.full(len(a), k), np.arange(1, len(a) + 1), repeats))
    if not parts:
        return _Table(np.zeros((0, 2)), np.zeros(0), np.zeros(0, np.int64), np.zeros(0, np.int64), np.zeros(0, bool))
    table = _Table(*(np.concatenate(p) for p in zip(*parts)))
    if len(table.code) > MAX_CLICKS:
        raise ValueError(f"{name}: {key!r} has {len(table.code)} rows, more than the {MAX_CLICKS} ids of a uint16 "
                         "label")
    return table


def _codes(tables: list[_Table]) -> str:
    """What column 3 holds over the tables of an array: each value with the number of its rows, of the files it
    is in, and of its rows that only repeat the position of the row after them."""
    rows: Counter = Counter()
    files: Counter = Counter()
    repeats: Counter = Counter()
    for t in tables:
        values, counts = np.unique(t.code, return_counts=True)
        for v, k in zip(values.tolist(), counts.tolist()):
            rows[v] += k
            files[v] += 1
            repeats[v] += int(t.repeats[t.code == v].sum())
    return ", ".join(f"{v:g} ({rows[v]} rows in {files[v]} files"
                     + (f", {repeats[v]} of them at the x, y of the row after them" if repeats[v] else "") + ")"
                     for v in sorted(rows, key=lambda v: (-rows[v], v)))


# ---- the array

class _Planes:
    """One image per z plane: its red, green and blue samples (`zcyx`), or its kept clicks on its grid (`zyx`).
    The last plane made is kept, so the patches and c planes of one image cost one decoding."""
    access = "plane"            # one file per z plane: any y/x region costs inflating and decoding that whole image
    voxel_size_nm = None        # nothing in the files is a pixel size (README: Voxel size)

    def __init__(self, z: ZipFile, url: str, members: list[str], size: Size, marks: list[Marks] | None):
        self._z, self._url, self._members, self._size, self._marks = z, url, members, size, marks
        if marks is None:
            self.axes, self.shape, self.dtype = "zcyx", (len(members), 3, *size), np.dtype("uint8")
        else:
            self.axes, self.shape, self.dtype = "zyx", (len(members), *size), np.dtype("uint16")
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._members))[z])[idx].copy()    # IndexError when out of range, as numpy
        planes = [self._plane(k)[idx] for k in range(len(self._members))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            if self._marks is None:
                member = self._members[k]
                plane = _image(self._z, member, f"{self._url}::{member}", self._size)
            else:
                rows, cols, ids = self._marks[k]
                plane = np.zeros(self._size, np.uint16)
                flat, first = np.unique(rows * self._size[1] + cols, return_index=True)
                plane.flat[flat] = ids[first]       # of several clicks in one pixel the earliest row is kept
            self._last = (k, plane)
        return self._last[1]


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


def _choose(z: ZipFile, names: list[str], url: str, params: dict) -> tuple[list[str], list[str], Size]:
    """(every image `images` matches, those of them the array holds, their size), in member name order."""
    images, size = _pattern(params, "images", "dataset/images/*/*"), params.get("size")
    if size is not None and not (isinstance(size, list) and len(size) == 2 and all(
            isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in size)):
        raise ValueError(f"params.size must be [height, width], two positive whole numbers, got {size!r}")
    if images is None:
        raise ValueError("params.images is missing: the member name pattern of the images, anchored at their "
                         f"folder, such as 'dataset/images/*/*'. {url} holds: {_folders(names)}")
    matched = sorted(n for n in names if fnmatchcase(n, images))
    if not matched:
        raise ValueError(f"no member of {url} matches params.images {images!r}. It holds: {_folders(names)}")
    sizes = [_header(z, n, f"{url}::{n}") for n in matched]
    count = Counter(sizes)
    first: dict[Size, str] = {}
    for n, s in zip(matched, sizes):
        first.setdefault(s, n)
    offered = (f"the {len(matched)} images matched have {len(count)} sizes [height, width]: "
               + _cut([f"[{s[0]}, {s[1]}] has {k} (the first is {first[s]})" for s, k in count.most_common()]))
    if size is None and len(count) > 1:
        raise ValueError(f"the images differ in size and an array has one shape: {offered}. Bind one array per "
                         "size with params.size; nothing is padded or resampled")
    want = sizes[0] if size is None else (size[0], size[1])
    kept = [n for n, s in zip(matched, sizes) if s == want]
    if not kept:
        raise ValueError(f"no matched image has params.size {size}: {offered}")
    return matched, kept, want


def _pair(names: list[str], matched: list[str], kept: list[str], url: str, params: dict) -> list[str]:
    """The table member of every image the array holds, in the images' order."""
    tables, pairs = _pattern(params, "tables", "dataset/clicks/*/*.mat"), params.get("pairs") or {}
    if tables is None:
        raise ValueError("params.tables is missing: the member name pattern of the .mat files, such as "
                         f"'dataset/clicks/*/*.mat'. {url} holds: {_folders(names)}")
    if not isinstance(pairs, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in pairs.items()):
        raise ValueError("params.pairs must map image member names to table member names, e.g. "
                         f"{{'images/a/x.jpg': 'clicks/a/y.mat'}}, got {params.get('pairs')!r}")
    found = sorted(n for n in names if fnmatchcase(n, tables))
    if not found:
        raise ValueError(f"no member of {url} matches params.tables {tables!r}. It holds: {_folders(names)}")
    for image, table in pairs.items():
        if image not in matched or table not in names:
            raise ValueError(f"params.pairs names {image!r}: {table!r}, but "
                             + (f"{table!r} is not a member of {url}" if image in matched else
                                f"{image!r} is not an image that params.images matches")
                             + f". The zip holds: {_folders(names)}")
    by_key: dict[tuple[str, str], str] = {}
    for n in found:
        other = by_key.setdefault(_key(n), n)
        if other != n:
            raise ValueError(f"two tables have the same folder name and file name, {other} and {n}; params.tables "
                             "must choose the tables of one set of folders")
    table_of = {n: pairs.get(n) or by_key.get(_key(n)) for n in matched}
    taken = Counter(t for t in table_of.values() if t is not None)
    twice = [t for t, k in taken.items() if k > 1]
    if twice:
        raise ValueError(f"the table {twice[0]} belongs to {taken[twice[0]]} images: "
                         f"{[n for n in matched if table_of[n] == twice[0]]}; an image and its table share the "
                         "name of their folder and the file name without extension, or params.pairs names them")
    without = [n for n in kept if table_of[n] is None]
    if without:
        unused = [n for n in found if n not in taken]
        raise ValueError(f"{len(without)} of the array's {len(kept)} images have no table among the {len(found)} "
                         f"of params.tables {tables!r} (an image and its table share the name of their folder and "
                         f"the file name without extension): {_cut(without)}. Tables that no image takes: "
                         f"{_cut(unused) or 'none'}. Name an image's table in params.pairs, "
                         "{image member: table member}")
    return [table_of[n] for n in kept]


def _label(z: ZipFile, url: str, names: list[str], matched: list[str], kept: list[str], size: Size,
           params: dict) -> list[Marks]:
    """The kept clicks of every image of the array as pixels of its grid."""
    points, codes, origin, outside = (params.get(k) for k in ("points", "codes", "origin", "outside"))
    if not isinstance(points, str) or not points:
        raise ValueError(f"params.points must be the name of a variable of the .mat files, got {points!r}")
    paired = _pair(names, matched, kept, url, params)
    tables = [_table(z, t, f"{url}::{t}", points) for t in paired]
    held = (f"Column 3 of {points!r} in the {len(tables)} tables of this array holds: {_codes(tables)}. The files "
            f"do not say what the values mean; the README of {NAME} says what was measured on zenodo 6407153")
    if (not isinstance(codes, list) or not codes
            or not all(isinstance(c, (int, float)) and not isinstance(c, bool) for c in codes)):
        raise ValueError(f"params.codes must list the values of column 3 whose rows are marked, e.g. [77], got "
                         f"{codes!r}. {held}")
    present = set().union(*(set(np.unique(t.code).tolist()) for t in tables))
    absent = [c for c in codes if float(c) not in present]
    if absent:
        raise ValueError(f"params.codes names {absent}, which no table of this array holds. {held}")
    keep = [np.isin(t.code, np.asarray(codes, np.float64)) for t in tables]
    h, w = size
    spans = [np.concatenate([t.xy[k][:, i] for t, k in zip(tables, keep)]) for i in (0, 1)]
    if origin not in ORIGINS:
        span = ("no rows" if not len(spans[0]) else
                f"x from {np.nanmin(spans[0]):g} to {np.nanmax(spans[0]):g} and y from {np.nanmin(spans[1]):g} to "
                f"{np.nanmax(spans[1]):g}")
        raise ValueError(f"params.origin must say where the tables count x and y from, one of {list(ORIGINS)}, got "
                         f"{origin!r}: 'bottom-left' takes y upwards from the image's bottom edge (a click is in "
                         "row floor(height - y), column floor(x)), 'top-left' downwards from its top edge (row "
                         f"floor(y)). The files do not say which; the kept rows have {span} in images of {h}x{w} "
                         f"(height x width), and the README of {NAME} says how zenodo 6407153 was settled "
                         "(bottom-left)")
    if outside not in (None, "drop"):
        raise ValueError(f"params.outside must be 'drop' or left out, got {outside!r}")
    marks: list[Marks] = []
    lost: list[str] = []
    lost_rows = lost_files = 0
    for t, k, member in zip(tables, keep, paired):
        x, y = t.xy[:, 0], t.xy[:, 1]
        with np.errstate(invalid="ignore"):
            col = np.floor(x)
            row = np.floor(h - y) if origin == "bottom-left" else np.floor(y)
            inside = (col >= 0) & (col < w) & (row >= 0) & (row < h)        # NaN is outside
        off = np.flatnonzero(k & ~inside)
        if off.size:
            lost_rows, lost_files = lost_rows + off.size, lost_files + 1
            i = int(off[0])
            lost.append(f"{member} cell {t.cell[i]} row {t.row[i]}: x={x[i]:g} y={y[i]:g} code={t.code[i]:g}")
        on = np.flatnonzero(k & inside)
        marks.append((row[on].astype(np.int64), col[on].astype(np.int64), (on + 1).astype(np.uint16)))
    if lost and outside != "drop":
        raise ValueError(f"{lost_rows} of the {sum(int(k.sum()) for k in keep)} kept clicks, in {lost_files} of "
                         f"the {len(tables)} tables, lie outside their image of {h}x{w} (height x width) with "
                         f"params.origin {origin!r}; the first of each table: {_cut(lost)}. Where these are stray "
                         "clicks, params.outside 'drop' leaves them out; where they are many, the origin, the "
                         "pairing or the size is wrong")
    return marks


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one zip, got {len(src.urls)} urls; the patterns for the files inside it go "
                         "in params.images and params.tables")
    url = src.urls[0]
    if "::" in url[max(url.find("/", url.find("://") + 3), 0):]:
        raise ValueError(f"{url}: the url names the zip and nothing inside it; the patterns for the files inside "
                         "it go in params.images and params.tables")
    label = params.get("points") is not None or params.get("tables") is not None
    if not label and any(params.get(k) is not None for k in LABEL_ONLY):
        raise ValueError(f"params {[k for k in LABEL_ONLY if params.get(k) is not None]} belong to a label, which "
                         "params.tables (the .mat files) and params.points (their variable) select")
    z = _open_zip(url, io)
    try:
        names = [n for n in z.namelist() if not n.endswith("/")]
        matched, kept, size = _choose(z, names, url, params)
        if not label:
            return _Planes(z, url, kept, size, None)
        if params.get("points") is None:        # tables without a variable: say what the first table holds
            first = _pair(names, matched, kept, url, params)[0]
            found = _variables(z.read(first), f"{url}::{first}")
            raise ValueError("params.points is missing: the name of the cell array of click tables, the same in "
                             f"every .mat. {first} holds: {_cut([v.describe() for v in found]) or 'no variables'}")
        return _Planes(z, url, kept, size, _label(z, url, names, matched, kept, size, params))
    except BaseException:
        z.close()
        raise
