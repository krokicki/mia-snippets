"""Instance id maps stored as one 2-D integer variable (`params.key`) of a MATLAB v5 MAT-file each, chosen by
glob from the members of a zip, one file per z plane in member name order (`zyx`).

The ids are returned as the variable holds them, in the variable's own integer class (int32 for an `inst_map`
written from numpy): nothing is converted, renumbered or checked against a range, so a map of thousands of
objects is read as it is. A variable of a floating-point class is not read.

The maps may differ in height and width, as the pictures they belong to do. With `params.canvas`
[height, width] every map sits unchanged in the centre of a plane of that size, at row (height - h) // 2 and
column (width - w) // 2, with 0 around it: the rule by which jpeg-png-zip-sizes-glob-i565 places the pictures,
so plane k of both is the same file stem at the same place. Without it the maps must have one size.

`params.pictures`, a glob over the same zip, names the pictures the maps belong to. Open then checks from the
zip's directory that picture k and map k have the same file stem, for every k, and `read` checks that each map
has the height and width its picture's header states.

The MAT-file is parsed here (level 5: a 128-byte header, then one element per variable, zlib-compressed or not)
with numpy and the standard library. With `canvas` and `dtype`, `open_array` reads the zip's directory only; a
read of a plane takes the blocks of the zip that hold its map and the start of its picture.
"""
import re
import struct
import zlib
from collections import Counter
from fnmatch import fnmatchcase
from typing import BinaryIO, Iterator, NamedTuple
from zipfile import ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MAGIC = b"MATLAB 5.0 MAT-file"
HEADER = 128                        # descriptive text, subsystem offset, version, then the endian indicator
MI_INT8, MI_INT32, MI_UINT32, MI_MATRIX, MI_COMPRESSED = 1, 5, 6, 14, 15
STORED = {1: "i1", 2: "u1", 3: "<i2", 4: "<u2", 5: "<i4", 6: "<u4", 12: "<i8", 13: "<u8"}   # integer data types
FLOATS = {7: "single", 9: "double"}                                                         # the other data types
CLASSES = {8: "int8", 9: "uint8", 10: "int16", 11: "uint16", 12: "int32", 13: "uint32", 14: "int64", 15: "uint64"}
NAMES = {1: "cell", 2: "struct", 3: "object", 4: "char", 5: "sparse", 6: "double", 7: "single", **CLASSES,
         16: "function handle", 17: "opaque"}
OPAQUE = 17                         # the one class whose element has no dimensions before its name
COMPLEX = 0x08                      # bit of the array flags' second byte
HEAD = 4096                         # bytes of a variable inflated to learn its name, class and dimensions

PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
JPEG_HEAD = 1 << 16                 # bytes of a JPEG read first for its frame header
PICTURE_HEAD = 1 << 17              # bytes of a picture asked for at once: its header lies within them
LOCAL_HEADER = 30 + 1024            # a member's local header before its name: 30 bytes, and room for its extra field
LISTED = 12                         # folders, sizes or names an error lists
NUMBER = re.compile(r"\d+")

Size = tuple[int, int]              # (height, width)


class File(NamedTuple):
    zip: ZipFile
    ranges: BinaryIO | None     # the zip as a file of range reads, or None where the zip is a local file
    url: str                    # the zip's
    member: str


class _Var(NamedTuple):
    name: str
    mclass: int
    flags: int
    dims: tuple[int, ...]
    data: int           # offset of the real part's tag, from the start of the variable's miMATRIX element
    at: int             # offset in the file of the top-level element's body (after its 8-byte tag)
    nbytes: int         # that body's length
    compressed: bool    # the body is a zlib stream holding the miMATRIX element

    @property
    def kind(self) -> str:
        return NAMES.get(self.mclass, f"class {self.mclass}")

    def describe(self) -> str:
        return f"{self.name!r} ({self.kind} {list(self.dims)})"


def _name(f: File) -> str:
    return f"{f.url}::{f.member}"


def _ask(f: File, length: int | None = None) -> None:
    """Has the zip's range file take the member's local header and the first `length` bytes of its data (all of
    it when None) in one read. zipfile reads the header and the data one after the other, which are two requests
    where they lie in different blocks; after this read the job holds the blocks of both, and a member is one
    request, or none when another read brought its blocks."""
    if f.ranges is not None:
        info = f.zip.getinfo(f.member)
        size = info.compress_size if length is None else min(info.compress_size, length)
        f.ranges.seek(info.header_offset)
        f.ranges.read(LOCAL_HEADER + len(info.filename.encode()) + len(info.extra) + size)


def _bytes(f: File) -> bytes:
    """The member whole: zipfile inflates it and checks its CRC."""
    _ask(f)
    return f.zip.read(f.member)


def _stem(member: str) -> str:
    """A member's file name without its folders and its last extension: what pairs a map with its picture."""
    file = member.rpartition("/")[2]
    return file.rpartition(".")[0] if "." in file.strip(".") else file


# ---- the MAT-file ------------------------------------------------------------------------------------------

def _tag(buf: bytes | memoryview, pos: int) -> tuple[int, int, int, int]:
    """(type, byte count, data offset, next element's offset) of the sub-element whose tag is at `pos`. A small
    element (1 to 4 data bytes) packs type and count into the first word and the data into the second."""
    word, = struct.unpack_from("<I", buf, pos)
    if word >> 16:
        if word >> 16 > 4:
            raise ValueError(f"a small data element of {word >> 16} bytes")
        return word & 0xFFFF, word >> 16, pos + 4, pos + 8
    n, = struct.unpack_from("<I", buf, pos + 4)
    return word, n, pos + 8, pos + 8 + n + (-n % 8)


def _var_header(buf: bytes | memoryview, at: int, nbytes: int, compressed: bool) -> _Var | None:
    """What a miMATRIX element says before its data: `buf` starts at its tag and need not hold all of it. None
    for an element without a name (an empty one, or an opaque object)."""
    mtype, n = struct.unpack_from("<II", buf, 0)
    if mtype != MI_MATRIX:
        raise ValueError(f"an element of type {mtype} where a miMATRIX ({MI_MATRIX}) belongs")
    if n == 0:
        return None
    t, n, start, pos = _tag(buf, 8)
    if t != MI_UINT32 or n != 8:
        raise ValueError(f"array flags of type {t} and {n} bytes, not miUINT32 and 8")
    word, = struct.unpack_from("<I", buf, start)
    mclass, flags = word & 0xFF, (word >> 8) & 0xFF
    if mclass == OPAQUE:
        return None
    t, n, start, pos = _tag(buf, pos)
    if t != MI_INT32 or n % 4:
        raise ValueError(f"dimensions of type {t} and {n} bytes, not miINT32")
    dims = struct.unpack_from(f"<{n // 4}i", buf, start)
    t, n, start, pos = _tag(buf, pos)
    if t != MI_INT8 or start + n > len(buf):
        raise ValueError(f"a name of type {t} and {n} bytes, not miINT8 within the first {len(buf)} bytes")
    return _Var(bytes(buf[start:start + n]).decode("latin-1"), mclass, flags, dims, pos, at, nbytes, compressed)


def _variables(data: bytes, name: str) -> Iterator[_Var]:
    """The named variables of a MAT-file, in file order; only the first HEAD bytes of each are inflated."""
    if len(data) < HEADER or data[:len(MAGIC)] != MAGIC:
        raise ValueError(f"{name}: not a MATLAB v5 MAT-file: it starts {data[:20]!r} (a v7.3 MAT-file is HDF5 "
                         "and starts 'MATLAB 7.3 MAT-file'; this snippet does not read it)")
    if data[126:128] != b"IM":
        raise ValueError(f"{name}: endian indicator {data[126:128]!r}, not b'IM': a big-endian (b'MI') or damaged "
                         "MAT-file, which this snippet does not read")
    view, pos = memoryview(data), HEADER
    while pos < len(data):
        try:
            mtype, n = struct.unpack_from("<II", data, pos)
            if pos + 8 + n > len(data):
                raise ValueError(f"its {n} bytes run past the end of the file ({len(data)} bytes)")
            if mtype == MI_COMPRESSED:
                var = _var_header(zlib.decompressobj().decompress(view[pos + 8:pos + 8 + n], HEAD), pos + 8, n, True)
            elif mtype == MI_MATRIX:
                var = _var_header(view[pos:pos + min(8 + n, HEAD)], pos + 8, n, False)
            else:
                raise ValueError(f"type {mtype}, neither miMATRIX ({MI_MATRIX}) nor miCOMPRESSED ({MI_COMPRESSED})")
        except (ValueError, struct.error, zlib.error) as e:
            raise ValueError(f"{name}: the element at byte {pos} is not a MAT v5 variable: {e}") from None
        if var is not None:
            yield var
        pos += 8 + n        # top-level elements follow each other without padding


def _find(data: bytes, key: str | None, name: str) -> _Var:
    """Variable `key` of the file, checked to be one this snippet reads: real, of an integer class, 2-D and not
    empty."""
    seen = []
    for var in _variables(data, name):
        if var.name == key:
            break
        seen.append(var.describe())
    else:
        offered = ", ".join(seen) or "no variables"
        if key is None:
            raise ValueError("params.key is required: the name of the MAT-file variable that holds the id map. "
                             f"{name} holds {offered}")
        raise ValueError(f"{name}: no variable {key!r}; the file holds {offered}")
    if var.mclass not in CLASSES:
        raise ValueError(f"{name}: variable {var.describe()} is not of an integer class "
                         f"({', '.join(CLASSES.values())}); this snippet returns ids in the variable's own integer "
                         "type and converts no value")
    if var.flags & COMPLEX:
        raise ValueError(f"{name}: variable {var.describe()} is complex; an id map is a real array")
    if len(var.dims) != 2 or min(var.dims) < 1:
        raise ValueError(f"{name}: variable {var.describe()} is not a 2-D array of at least one row and one "
                         "column; this snippet reads one (rows, columns) id map per file")
    return var


def _values(data: bytes, var: _Var, name: str) -> np.ndarray:
    """The variable as a C-ordered (rows, columns) array of its class. The values are stored in the class's type,
    or in a narrower integer type where the writer found that they fit (MATLAB does that); they are the same
    numbers either way."""
    count = var.dims[0] * var.dims[1]
    kind = np.dtype(CLASSES[var.mclass])
    try:
        if var.compressed:
            limit = var.data + 16 + 8 * count       # a tag and `count` values of the widest type, padded
            buf = zlib.decompressobj().decompress(memoryview(data)[var.at:var.at + var.nbytes], limit + 1)
            if len(buf) > limit:
                raise ValueError(f"it inflates to more than the {limit} bytes its dimensions allow")
        else:
            buf = memoryview(data)[var.at - 8:var.at + var.nbytes]
        t, n, start, _ = _tag(buf, var.data)
        if t in FLOATS:
            raise ValueError(f"its values are stored as {FLOATS[t]}, which an array of an integer class does not hold")
        if t not in STORED:
            raise ValueError(f"its data is of type {t}, not an integer type")
        stored = np.dtype(STORED[t])
        if n != count * stored.itemsize or start + n > len(buf):
            raise ValueError(f"its data is {n} bytes of {stored} ({len(buf) - start} present), not {count} values")
        a = np.frombuffer(buf, stored, count, start).reshape(var.dims, order="F")       # MATLAB: columns first
        if not np.can_cast(stored, kind):           # e.g. int8 data under a uint16 class: the same numbers, or damage
            low, high, held = int(a.min()), int(a.max()), np.iinfo(kind)
            if low < held.min or high > held.max:
                raise ValueError(f"its values, stored as {stored.name}, run from {low} to {high}, which {kind.name} "
                                 "does not hold")
        return np.ascontiguousarray(a, kind)
    except (struct.error, zlib.error) as e:
        raise ValueError(f"{name}: variable {var.describe()} is damaged: {e}") from None
    except ValueError as e:
        raise ValueError(f"{name}: variable {var.describe()}: {e}") from None


# ---- the pictures' headers ---------------------------------------------------------------------------------

def _jpeg_size(data: bytes) -> Size | None:
    """(height, width) from the frame header (SOFn) of the JPEG whose first bytes are `data`, or None when the
    frame header lies past them."""
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            raise ValueError("no marker where one is due")
        marker = data[i + 1]
        if marker == 0xFF:                                      # a fill byte before a marker
            i += 1
        elif marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:  # markers without a segment
            i += 2
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):   # SOFn: length, precision, Y, X
            if i + 9 > len(data):
                return None
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return height, width
        elif marker in (0xD9, 0xDA):
            raise ValueError("image data before any frame header")
        else:
            i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return None


def _picture_size(f: File) -> Size:
    """(height, width) a picture's header states: a PNG's IHDR or a JPEG's frame header, told apart by the first
    bytes. The member's first bytes are inflated, not the picture."""
    _ask(f, PICTURE_HEAD)
    with f.zip.open(f.member) as member:
        data = member.read(32)      # a PNG's signature and IHDR
        if data[:8] == PNG:
            if len(data) < 24 or data[12:16] != b"IHDR":
                raise ValueError(f"{_name(f)}: a PNG cut short or without an IHDR chunk")
            width, height = struct.unpack(">II", data[16:24])
            return height, width
        if data[:3] != JPEG:
            raise ValueError(f"{_name(f)} is neither a JPEG nor a PNG (starts {data[:8]!r}); params.pictures "
                             "names pictures of those two formats, whose headers this snippet reads")
        data += member.read(JPEG_HEAD)
        try:
            size = _jpeg_size(data)
            if size is None:        # metadata (EXIF, a colour profile, a thumbnail) longer than JPEG_HEAD
                size = _jpeg_size(data + member.read())
        except (ValueError, struct.error) as e:
            raise ValueError(f"{_name(f)}: not a readable JPEG header ({e})") from None
    if size is None:
        raise ValueError(f"{_name(f)}: a JPEG without a frame header")
    return size


# ---- the array ---------------------------------------------------------------------------------------------

class _Maps:
    access = "plane"            # one file per z plane: any y/x region costs inflating that file's variable
    voxel_size_nm = None        # a MAT-file variable states no pixel size
    axes = "zyx"

    def __init__(self, files: list[File], pictures: list[File] | None, key: str, kind: str, chosen: str,
                 plane: Size, padded: bool):
        self._files, self._pictures, self._key = files, pictures, key
        self._chosen = chosen       # where the array's type comes from, for the error of a file of another class
        self._plane = plane
        self._padded = padded       # True: a canvas, maps centred in 0. False: every map is the plane
        self.dtype = np.dtype(kind)
        self.shape = (len(files), *plane)
        self._last: tuple[int, np.ndarray] | None = None    # the last map read: the boxes of one plane follow

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        H, W = self._plane
        rows = np.arange(H)[region.get("y", slice(None))]       # IndexError when out of range, like numpy
        cols = np.arange(W)[region.get("x", slice(None))]
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._box(range(len(self._files))[z], rows, cols)
        boxes = [self._box(k, rows, cols) for k in range(len(self._files))[z]]
        if not boxes:       # an empty z range, as numpy
            return np.empty((0, *rows.shape, *cols.shape), self.dtype)
        return np.stack(boxes)

    def _box(self, k: int, rows: np.ndarray, cols: np.ndarray) -> np.ndarray:
        """Rows `rows` and columns `cols` (each an index or an array of them) of plane k: map k where it lies,
        0 beside it. Only the box is built, not the plane."""
        ids = self._map(k)
        (h, w), (H, W) = ids.shape, self._plane
        r, c = np.atleast_1d(rows) - (H - h) // 2, np.atleast_1d(cols) - (W - w) // 2    # the map's own indices
        inside_r, inside_c = (r >= 0) & (r < h), (c >= 0) & (c < w)
        box = np.zeros((len(r), len(c)), self.dtype)
        box[np.ix_(inside_r, inside_c)] = ids[np.ix_(r[inside_r], c[inside_c])]
        return box[0 if rows.ndim == 0 else slice(None), 0 if cols.ndim == 0 else slice(None)]

    def _map(self, k: int) -> np.ndarray:
        """Map k as the file holds it, (h, w), checked against the array and its picture."""
        if self._last is None or self._last[0] != k:
            f = self._files[k]
            data = _bytes(f)
            var = _find(data, self._key, _name(f))
            (h, w), (H, W) = (int(var.dims[0]), int(var.dims[1])), self._plane
            if var.kind != self.dtype.name:
                raise ValueError(f"{_name(f)}: variable {var.describe()} is of class {var.kind} and the array is "
                                 f"{self.dtype.name} ({self._chosen}): the files of one array hold their ids in one "
                                 "integer class, and no value is converted")
            if self._pictures is not None:      # before the map is inflated: a map of another size is not read
                p = self._pictures[k]
                size = _picture_size(p)
                if size != (h, w):
                    raise ValueError(f"{_name(f)}: variable {var.describe()} is {h}x{w} (height x width) and its "
                                     f"picture {p.member} is {size[0]}x{size[1]}: the map does not lie on the "
                                     "picture pixel for pixel, and this snippet does not resize or transpose it")
            if self._padded and (h > H or w > W):
                raise ValueError(f"{_name(f)}: variable {var.describe()} is {h}x{w} (height x width), larger than "
                                 f"params.canvas {H}x{W}; nothing is cropped, so give a canvas that holds the "
                                 "largest map of the array (leave params.canvas out and open reads every "
                                 "file's header and names it)")
            if not self._padded and (h, w) != (H, W):   # cannot happen while open reads every header
                raise ValueError(f"{_name(f)}: variable {var.describe()} is {h}x{w}, not the {H}x{W} of the array")
            self._last = (k, _values(data, var, _name(f)))
        return self._last[1]


def _open_zip(url: str, io: IO, staged: bool) -> tuple[ZipFile, BinaryIO | None]:
    """The zip at `url`: staged whole when the binding asks for it, else read by range when it can be (a plain
    URL, a stored member of an outer zip) and staged whole when it cannot (a deflated member of an outer zip, a
    server without Range). With a zip read by range comes a second file of the same ranges, for `_ask`: zipfile
    keeps the place of its own."""
    if not staged:
        try:
            return ZipFile(io.open(url)), io.open(url)
        except NeedsFetch:
            pass
    return ZipFile(io.fetch(url)), None


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob: its folders with the number of files of each extension, largest first. Folders
    that differ only in their numbers are one line, each number written `#` (`set#/labels/`)."""
    found: dict[str, Counter] = {}
    folders: dict[str, set[str]] = {}
    for n in z.namelist():
        if not n.endswith("/"):
            folder, _, file = n.rpartition("/")
            line = NUMBER.sub("#", folder) + "/" if folder else "(top level)"
            folders.setdefault(line, set()).add(folder)
            found.setdefault(line, Counter())[
                "." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"] += 1
    # macOS sidecar folders last: their files have the maps' names and are not MAT-files
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), -sum(found[d].values()), d))
    lines = [f"{d} ({', '.join(f'{c} {e}' for e, c in found[d].most_common(4))}"
             + (f" in {len(folders[d])} folders)" if len(folders[d]) > 1 else ")") for d in order[:LISTED]]
    return "; ".join(lines) + (f"; and {len(order) - LISTED} more folders" if len(order) > LISTED else "")


def _matches(z: ZipFile, ranges: BinaryIO | None, url: str, glob: str | None, param: str,
             what: str) -> list[File]:
    """The members of `z` that `glob` matches, sorted by name as strings; raises with the zip's folders when
    there are none."""
    names = sorted(n for n in z.namelist() if not n.endswith("/") and fnmatchcase(n, glob or ""))
    if not names:
        missing = f"no member of {url} matches params.{param} {glob!r}" if glob else f"params.{param} is missing"
        raise ValueError(f"{missing}; give params.{param} a pattern over the member names, anchored at the folder "
                         f"of the {what}, such as '<folder>/*'. {url} holds: {_folders(z)}")
    return [File(z, ranges, url, n) for n in names]


def _some(names: list[str]) -> str:
    return f" ({', '.join(names[:LISTED])}{' ...' if len(names) > LISTED else ''})" if names else ""


def _paired(maps: list[File], pictures: list[File], url: str) -> None:
    """Raises unless picture k and map k have the same file stem for every k: then plane k of this array and
    plane k of an array of those pictures in member name order are one file stem."""
    m, p = [_stem(f.member) for f in maps], [_stem(f.member) for f in pictures]
    if m == p:
        return
    for stems, what in ((m, "maps"), (p, "pictures")):
        twice = [s for s, c in Counter(stems).items() if c > 1]
        if twice:
            raise ValueError(f"{url}: {len(twice)} file stems are the name of more than one of the {what} "
                             f"matched{_some(twice)}, so a stem does not pair one map with one picture")
    lone_m, lone_p = sorted(set(m) - set(p)), sorted(set(p) - set(m))
    if lone_m or lone_p:
        raise ValueError(f"{url}: params.glob matches {len(m)} maps and params.pictures {len(p)} pictures, and "
                         f"they do not pair by file stem: {len(lone_m)} maps have no picture{_some(lone_m)} and "
                         f"{len(lone_p)} pictures have no map{_some(lone_p)}. A plane of this array is one map "
                         "and plane k must be picture k: choose the two patterns so that they match the same stems")
    k = next(i for i, (a, b) in enumerate(zip(m, p)) if a != b)
    raise ValueError(f"{url}: the maps and the pictures have the same {len(m)} file stems but sort differently by "
                     f"member name: plane {k} is map {maps[k].member} and picture {pictures[k].member}. Plane k of "
                     "this array would not be plane k of the pictures")


def _counted(files: list[File], values: list, show) -> str:
    """Each distinct value with its number of files and the first of them, the most frequent first."""
    count = Counter(values)
    first: dict = {}
    for f, v in zip(files, values):
        first.setdefault(v, f.member)
    order = sorted(count, key=lambda v: (-count[v], v))
    listed = "; ".join(f"{show(v)} has {count[v]} (the first is {first[v]})" for v in order[:LISTED])
    return listed + (f"; and {len(order) - LISTED} more" if len(order) > LISTED else "")


def _offered(files: list[File], sizes: list[Size]) -> str:
    """What the files offer `canvas`: each size with its number of files, and the canvas that holds them all
    with the share of it that would be fill."""
    H, W = max(s[0] for s in sizes), max(s[1] for s in sizes)
    fill = 1 - sum(h * w for h, w in sizes) / (len(sizes) * H * W)
    return (f"the {len(files)} files matched have {len(set(sizes))} different sizes [height, width]: "
            f"{_counted(files, sizes, lambda s: f'[{s[0]}, {s[1]}]')}. The canvas that holds them all is "
            f"[{H}, {W}], of which {fill:.0%} would be fill")


def _whole(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    key, glob, pictures, canvas = params.get("key"), params.get("glob"), params.get("pictures"), params.get("canvas")
    dtype, staged = params.get("dtype"), params.get("staged", False)
    if key is not None and (not isinstance(key, str) or not key):
        raise ValueError(f"params.key must be the name of a MAT-file variable, got {key!r}")
    for name, value in (("glob", glob), ("pictures", pictures)):
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"params.{name} must be a member name pattern such as 'set/labels/*.mat', got {value!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v, 1) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if dtype is not None and dtype not in CLASSES.values():
        raise ValueError("params.dtype must be the integer class of the variable, one of "
                         f"{', '.join(CLASSES.values())}, got {dtype!r}; left out, open reads it from the first file")
    if not isinstance(staged, bool):
        raise ValueError(f"params.staged must be true or false, got {staged!r}")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the maps (at most one '::'); the pattern for "
                             "the maps inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls:
        raise ValueError("the binding names no zip")
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    files: list[File] = []
    paired: list[File] | None = None if pictures is None else []
    for url in urls:
        z, ranges = _open_zip(url, io, staged)
        maps = _matches(z, ranges, url, glob, "glob", "id maps")
        files += maps
        if paired is not None:
            found = _matches(z, ranges, url, pictures, "pictures", "pictures the maps belong to")
            _paired(maps, found, url)
            paired += found
    first = files[0]
    if key is None:     # raises with the variables of the first file
        _find(_bytes(first), None, _name(first))
    if canvas is not None:
        if dtype is not None:       # nothing but the zips' directories has been read
            return _Maps(files, paired, key, dtype, "params.dtype", (canvas[0], canvas[1]), padded=True)
        kind = _find(_bytes(first), key, _name(first)).kind
        return _Maps(files, paired, key, kind, f"the class of the first file's variable, {first.member}; params.dtype "
                     "was not given", (canvas[0], canvas[1]), padded=True)
    sizes: list[Size] = []
    kinds: list[str] = []
    for f in files:     # the maps are small files; each one's variable headers are inflated, not its values
        var = _find(_bytes(f), key, _name(f))
        sizes.append((int(var.dims[0]), int(var.dims[1])))
        kinds.append(var.kind)
    if len(set(kinds)) > 1:
        raise ValueError(f"variable {key!r} is not of one class in the {len(files)} files matched, and an array has "
                         f"one type: {_counted(files, kinds, str)}. No value is converted: choose params.glob so "
                         "that one array holds the files of one class")
    if dtype is not None and dtype != kinds[0]:
        raise ValueError(f"params.dtype is {dtype!r} and variable {key!r} is of class {kinds[0]} in all "
                         f"{len(files)} files matched; give that, or leave params.dtype out")
    if len(set(sizes)) > 1:
        raise ValueError(f"the maps differ in size and an array has one shape: {_offered(files, sizes)}. Give "
                         "that canvas as params.canvas, which puts 0 around every smaller map, the same canvas as "
                         "the array of their pictures has")
    return _Maps(files, paired, key, kinds[0], "the class of the variable in every file", sizes[0], padded=False)
