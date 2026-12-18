"""Class masks stored as one 2-D variable (`params.key`) of a MATLAB v5 MAT-file each, chosen by glob from the
members of a zip, one file per z plane in member name order (`zyx`, uint8).

Such masks are usually written from MATLAB as `double`, and a label is of an integer type: every value is
checked to be a whole number from 0 to 255 (to `params.max_id` where the binding gives it) and returned as
uint8; anything else raises, naming the file and the values.

The masks may differ in height and width, as the pictures they belong to do. With `params.canvas`
[height, width] every mask sits unchanged in the centre of a plane of that size, at row (height - h) // 2 and
column (width - w) // 2, with 0 around it: the rule by which jpeg-png-zip-sizes-glob-i565 places the pictures,
so plane k of both is the same file stem at the same place. Without it the masks must have one size.

`params.pictures`, a glob over the same zip, names the pictures the masks belong to. Open then checks from the
zip's directory that picture k and mask k have the same file stem, for every k, and `read` checks that each mask
has the height and width its picture's header states.

The MAT-file is parsed here (level 5: a 128-byte header, then one element per variable, usually zlib-compressed)
with numpy and the standard library. With `canvas`, `open_array` reads the zip's directory only.
"""
import re
import struct
import zlib
from collections import Counter
from fnmatch import fnmatchcase
from typing import Iterator, NamedTuple
from zipfile import ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MAGIC = b"MATLAB 5.0 MAT-file"
HEADER = 128                        # descriptive text, subsystem offset, version, then the endian indicator
MI_INT8, MI_INT32, MI_UINT32, MI_MATRIX, MI_COMPRESSED = 1, 5, 6, 14, 15
STORED = {1: "i1", 2: "u1", 3: "<i2", 4: "<u2", 5: "<i4", 6: "<u4", 7: "<f4", 9: "<f8", 12: "<i8", 13: "<u8"}
NUMERIC = range(6, 16)              # double, single, int8 ... uint64: the classes a mask is read from
NAMES = {1: "cell", 2: "struct", 3: "object", 4: "char", 5: "sparse", 6: "double", 7: "single", 8: "int8",
         9: "uint8", 10: "int16", 11: "uint16", 12: "int32", 13: "uint32", 14: "int64", 15: "uint64",
         16: "function handle", 17: "opaque"}
OPAQUE = 17                         # the one class whose element has no dimensions before its name
COMPLEX = 0x08                      # bit of the array flags' second byte
HEAD = 4096                         # bytes of a variable inflated to learn its name, class and dimensions

PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
JPEG_HEAD = 1 << 16                 # bytes of a JPEG read first for its frame header
LISTED = 12                         # folders, sizes, names or values an error lists
NUMBER = re.compile(r"\d+")

File = tuple[ZipFile, str, str]     # (open zip, its url, member name)
Size = tuple[int, int]              # (height, width)


class _Var(NamedTuple):
    name: str
    mclass: int
    flags: int
    dims: tuple[int, ...]
    data: int           # offset of the real part's tag, from the start of the variable's miMATRIX element
    at: int             # offset in the file of the top-level element's body (after its 8-byte tag)
    nbytes: int         # that body's length
    compressed: bool    # the body is a zlib stream holding the miMATRIX element

    def describe(self) -> str:
        return f"{self.name!r} ({NAMES.get(self.mclass, f'class {self.mclass}')} {list(self.dims)})"


def _name(f: File) -> str:
    return f"{f[1]}::{f[2]}"


def _stem(member: str) -> str:
    """A member's file name without its folders and its last extension: what pairs a mask with its picture."""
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
    """Variable `key` of the file, checked to be one this snippet reads: real, numeric, 2-D and not empty."""
    seen = []
    for var in _variables(data, name):
        if var.name == key:
            break
        seen.append(var.describe())
    else:
        offered = ", ".join(seen) or "no variables"
        if key is None:
            raise ValueError("params.key is required: the name of the MAT-file variable that holds the mask. "
                             f"{name} holds {offered}")
        raise ValueError(f"{name}: no variable {key!r}; the file holds {offered}")
    if var.mclass not in NUMERIC:
        raise ValueError(f"{name}: variable {var.describe()} is not a numeric array")
    if var.flags & COMPLEX:
        raise ValueError(f"{name}: variable {var.describe()} is complex; a mask is a real array")
    if len(var.dims) != 2 or min(var.dims) < 1:
        raise ValueError(f"{name}: variable {var.describe()} is not a 2-D array of at least one row and one "
                         "column; this snippet reads one (rows, columns) mask per file")
    return var


def _values(data: bytes, var: _Var, name: str) -> np.ndarray:
    """The variable as a (rows, columns) array of the type its values are stored in, which MATLAB chooses as the
    narrowest that holds them whatever the variable's class."""
    count = var.dims[0] * var.dims[1]
    try:
        if var.compressed:
            limit = var.data + 16 + 8 * count       # a tag and `count` values of the widest type, padded
            buf = zlib.decompressobj().decompress(memoryview(data)[var.at:var.at + var.nbytes], limit + 1)
            if len(buf) > limit:
                raise ValueError(f"it inflates to more than the {limit} bytes its dimensions allow")
        else:
            buf = memoryview(data)[var.at - 8:var.at + var.nbytes]
        t, n, start, _ = _tag(buf, var.data)
        if t not in STORED:
            raise ValueError(f"its data is of type {t}, not a numeric type")
        stored = np.dtype(STORED[t])
        if n != count * stored.itemsize or start + n > len(buf):
            raise ValueError(f"its data is {n} bytes of {stored} ({len(buf) - start} present), not {count} values")
        return np.frombuffer(buf, stored, count, start).reshape(var.dims, order="F")    # MATLAB: columns first
    except (struct.error, zlib.error) as e:
        raise ValueError(f"{name}: variable {var.describe()} is damaged: {e}") from None
    except ValueError as e:
        raise ValueError(f"{name}: variable {var.describe()}: {e}") from None


def _ids(a: np.ndarray, max_id: int, var: _Var, name: str) -> np.ndarray:
    """The mask as uint8 class ids, C-ordered: every value must be a whole number from 0 to `max_id`."""
    if a.dtype.kind == "f":
        whole = a == np.floor(a)        # False for NaN; an infinity fails the range below
        if not whole.all():
            found = np.unique(a[~whole])
            raise ValueError(f"{name}: variable {var.describe()} holds {int((~whole).sum())} values that are not "
                             f"whole numbers ({_listed(found)}): not a mask of class ids")
    low, high = a.min(), a.max()
    if low < 0 or high > max_id:
        found = np.unique(a)
        raise ValueError(f"{name}: variable {var.describe()} holds the values {_listed(found)}; this array's "
                         f"class ids are 0 to {max_id}"
                         + (" (params.max_id)" if max_id != 255 else ", what uint8 holds"))
    return np.ascontiguousarray(a, np.uint8)


def _listed(values: np.ndarray) -> str:
    shown = ", ".join(f"{v:g}" for v in values[:LISTED].tolist())
    return shown + (f" and {len(values) - LISTED} more" if len(values) > LISTED else "")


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
    with f[0].open(f[2]) as member:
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

class _Masks:
    access = "plane"            # one file per z plane: any y/x region costs inflating that file's variable
    voxel_size_nm = None        # a MAT-file variable states no pixel size
    axes = "zyx"
    dtype = np.dtype(np.uint8)

    def __init__(self, files: list[File], pictures: list[File] | None, key: str, max_id: int, plane: Size,
                 padded: bool):
        self._files, self._pictures, self._key, self._max_id = files, pictures, key, max_id
        self._plane_shape = plane
        self._padded = padded       # True: a canvas, masks centred in 0. False: every mask is the plane
        self.shape = (len(files), *plane)
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: patches of one plane follow

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "yx")       # within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self._plane_shape, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k as (Y, X): mask k itself, or with a canvas mask k in the centre of zeros."""
        if self._last is None or self._last[0] != k:
            f = self._files[k]
            data = f[0].read(f[2])      # zipfile inflates the member and checks its CRC
            var = _find(data, self._key, _name(f))
            (h, w), (H, W) = (int(var.dims[0]), int(var.dims[1])), self._plane_shape
            if self._pictures is not None:      # before the mask is inflated: a mask of another size is not read
                p = self._pictures[k]
                size = _picture_size(p)
                if size != (h, w):
                    raise ValueError(f"{_name(f)}: variable {var.describe()} is {h}x{w} (height x width) and its "
                                     f"picture {p[2]} is {size[0]}x{size[1]}: the mask does not lie on the "
                                     "picture pixel for pixel, and this snippet does not resize or transpose it")
            if self._padded and (h > H or w > W):
                raise ValueError(f"{_name(f)}: variable {var.describe()} is {h}x{w} (height x width), larger than "
                                 f"params.canvas {H}x{W}; nothing is cropped, so give a canvas that holds the "
                                 "largest mask of the array (leave params.canvas out and open reads every "
                                 "file's header and names it)")
            if not self._padded and (h, w) != (H, W):   # cannot happen while open reads every header
                raise ValueError(f"{_name(f)}: variable {var.describe()} is {h}x{w}, not the {H}x{W} of the array")
            ids = _ids(_values(data, var, _name(f)), self._max_id, var, _name(f))
            if self._padded:
                y, x = (H - h) // 2, (W - w) // 2
                plane = np.zeros(self._plane_shape, self.dtype)
                plane[y:y + h, x:x + w] = ids
            else:
                plane = ids
            self._last = (k, plane)
        return self._last[1]


def _open_zip(url: str, io: IO, staged: bool) -> ZipFile:
    """The zip at `url`: staged whole when the binding asks for it, else read by range when it can be (a plain
    URL, a stored member of an outer zip) and staged whole when it cannot (a deflated member of an outer zip, a
    server without Range)."""
    if staged:
        return ZipFile(io.fetch(url))
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob: its folders with the number of files of each extension, largest first. Folders
    that differ only in their numbers are one line, each number written `#` (`set#/mask/`)."""
    found: dict[str, Counter] = {}
    folders: dict[str, set[str]] = {}
    for n in z.namelist():
        if not n.endswith("/"):
            folder, _, file = n.rpartition("/")
            line = NUMBER.sub("#", folder) + "/" if folder else "(top level)"
            folders.setdefault(line, set()).add(folder)
            found.setdefault(line, Counter())[
                "." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"] += 1
    # macOS sidecar folders last: their files have the masks' names and are not MAT-files
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), -sum(found[d].values()), d))
    lines = [f"{d} ({', '.join(f'{c} {e}' for e, c in found[d].most_common(4))}"
             + (f" in {len(folders[d])} folders)" if len(folders[d]) > 1 else ")") for d in order[:LISTED]]
    return "; ".join(lines) + (f"; and {len(order) - LISTED} more folders" if len(order) > LISTED else "")


def _matches(z: ZipFile, url: str, glob: str | None, param: str, what: str) -> list[File]:
    """The members of `z` that `glob` matches, sorted by name as strings; raises with the zip's folders when
    there are none."""
    names = sorted(n for n in z.namelist() if not n.endswith("/") and fnmatchcase(n, glob or ""))
    if not names:
        missing = f"no member of {url} matches params.{param} {glob!r}" if glob else f"params.{param} is missing"
        raise ValueError(f"{missing}; give params.{param} a pattern over the member names, anchored at the folder "
                         f"of the {what}, such as '<folder>/*'. {url} holds: {_folders(z)}")
    return [(z, url, n) for n in names]


def _paired(masks: list[File], pictures: list[File], url: str) -> None:
    """Raises unless picture k and mask k have the same file stem for every k: then plane k of this array and
    plane k of an array of those pictures in member name order are one file stem."""
    m, p = [_stem(f[2]) for f in masks], [_stem(f[2]) for f in pictures]
    if m == p:
        return
    for stems, what in ((m, "masks"), (p, "pictures")):
        twice = [s for s, c in Counter(stems).items() if c > 1]
        if twice:
            raise ValueError(f"{url}: {len(twice)} file stems are the name of more than one of the {what} matched "
                             f"({', '.join(twice[:LISTED])}{' ...' if len(twice) > LISTED else ''}), so a stem does not pair one mask with one picture")
    lone_m, lone_p = sorted(set(m) - set(p)), sorted(set(p) - set(m))
    if lone_m or lone_p:
        raise ValueError(f"{url}: params.glob matches {len(m)} masks and params.pictures {len(p)} pictures, and "
                         f"they do not pair by file stem: {len(lone_m)} masks have no picture"
                         + (f" ({', '.join(lone_m[:LISTED])}{' ...' if len(lone_m) > LISTED else ''})" if lone_m else "")
                         + f" and {len(lone_p)} pictures have no mask"
                         + (f" ({', '.join(lone_p[:LISTED])}{' ...' if len(lone_p) > LISTED else ''})" if lone_p else "")
                         + ". A plane of this array is one mask and plane k must be picture k: choose the two "
                         "patterns so that they match the same stems")
    k = next(i for i, (a, b) in enumerate(zip(m, p)) if a != b)
    raise ValueError(f"{url}: the masks and the pictures have the same {len(m)} file stems but sort differently by "
                     f"member name: plane {k} is mask {masks[k][2]} and picture {pictures[k][2]}. Plane k of this "
                     "array would not be plane k of the pictures")


def _offered(files: list[File], sizes: list[Size]) -> str:
    """What the files offer `canvas`: each size with its number of files, the most frequent first, and the
    canvas that holds them all with the share of it that would be fill."""
    count = Counter(sizes)
    first: dict[Size, str] = {}
    for f, s in zip(files, sizes):
        first.setdefault(s, f[2])
    order = sorted(count, key=lambda s: (-count[s], s))
    listed = "; ".join(f"[{s[0]}, {s[1]}] has {count[s]} (the first is {first[s]})" for s in order[:LISTED])
    if len(order) > LISTED:
        listed += f"; and {len(order) - LISTED} more sizes"
    H, W = max(s[0] for s in sizes), max(s[1] for s in sizes)
    fill = 1 - sum(h * w for h, w in sizes) / (len(sizes) * H * W)
    return (f"the {len(files)} files matched have {len(order)} different sizes [height, width]: {listed}. The "
            f"canvas that holds them all is [{H}, {W}], of which {fill:.0%} would be fill")


def _whole(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    key, glob, pictures, canvas = params.get("key"), params.get("glob"), params.get("pictures"), params.get("canvas")
    max_id, staged = params.get("max_id", 255), params.get("staged", False)
    if key is not None and (not isinstance(key, str) or not key):
        raise ValueError(f"params.key must be the name of a MAT-file variable, got {key!r}")
    for name, value in (("glob", glob), ("pictures", pictures)):
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"params.{name} must be a member name pattern such as 'set/mask/*.mat', got {value!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v, 1) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if not _whole(max_id, 1) or max_id > 255:
        raise ValueError(f"params.max_id must be a whole number from 1 to 255 (the array is uint8), got {max_id!r}")
    if not isinstance(staged, bool):
        raise ValueError(f"params.staged must be true or false, got {staged!r}")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the masks (at most one '::'); the pattern for "
                             "the masks inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls:
        raise ValueError("the binding names no zip")
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    files: list[File] = []
    paired: list[File] | None = None if pictures is None else []
    for url in urls:
        z = _open_zip(url, io, staged)
        masks = _matches(z, url, glob, "glob", "masks")
        files += masks
        if paired is not None:
            found = _matches(z, url, pictures, "pictures", "pictures the masks belong to")
            _paired(masks, found, url)
            paired += found
    if key is None:     # raises with the variables of the first file
        _find(files[0][0].read(files[0][2]), None, _name(files[0]))
    if canvas is not None:
        return _Masks(files, paired, key, max_id, (canvas[0], canvas[1]), padded=True)
    sizes: list[Size] = []
    for f in files:     # the masks are small files; each one's variable headers are inflated, not its values
        var = _find(f[0].read(f[2]), key, _name(f))
        sizes.append((int(var.dims[0]), int(var.dims[1])))
    if len(set(sizes)) > 1:
        raise ValueError(f"the masks differ in size and an array has one shape: {_offered(files, sizes)}. Give "
                         "that canvas as params.canvas, which puts 0 around every smaller mask, the same canvas as "
                         "the array of their pictures has")
    return _Masks(files, paired, key, max_id, sizes[0], padded=False)
