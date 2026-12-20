"""One numeric array inside a struct of each MATLAB v5 MAT-file (`path`, e.g. 'HAC_Image.imageStruct.data'),
and the binary mask PNG that lies beside each of those files (`masks`, e.g. 'mask/{stem}.png'), from zip members
or directory files chosen by glob (or listed one by one).

The planes of both arrays are the .mat files of the urls, in the urls' order (a glob's matches sorted by name):
`path` gives the image, its rows y, its columns x and its third dimension c (`zcyx`; `zyx` for a 2-D array), and
`masks` gives the mask of each .mat file, True where the PNG is not 0 (`zyx`, bool), found by the .mat file's own
name, so plane k of the masks is the mask of plane k of the image.

The MAT-file is parsed here (level 5 format: a 128-byte header, then one element per variable, each usually
zlib-compressed), with numpy and the standard library only. A struct stores its fields one after the other, so
the array is found by walking the fields before it by their headers; its values and its MATLAB class's dtype are
returned unchanged. `open_array` reads the headers on the way to the first file's array and no value. `read`
gets the files it needs, and of each only what the region needs: a MAT-file stores an array column by column,
sample after sample, so a compressed variable is inflated from its start up to the last column asked for of the
last sample asked for, and an uncompressed one is read by the byte ranges of those columns.
"""
import struct
import zlib
from typing import BinaryIO, Callable, Iterator, NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MAGIC = b"MATLAB 5.0 MAT-file"
HEADER = 128                        # descriptive text, subsystem offset, version, then the endian indicator
MI_INT8, MI_INT32, MI_UINT32, MI_MATRIX, MI_COMPRESSED = 1, 5, 6, 14, 15
STORED = {1: "i1", 2: "u1", 3: "<i2", 4: "<u2", 5: "<i4", 6: "<u4", 7: "<f4", 9: "<f8", 12: "<i8", 13: "<u8"}
CLASSES = {6: "f8", 7: "f4", 8: "i1", 9: "u1", 10: "i2", 11: "u2", 12: "i4", 13: "u4", 14: "i8", 15: "u8"}
NAMES = {0: "empty", 1: "cell", 2: "struct", 3: "object", 4: "char", 5: "sparse", 6: "double", 7: "single",
         8: "int8", 9: "uint8", 10: "int16", 11: "uint16", 12: "int32", 13: "uint32", 14: "int64", 15: "uint64",
         16: "function handle", 17: "opaque"}
STRUCT, OPAQUE = 2, 17              # opaque: the one class whose element has no dimensions before its name
COMPLEX = 0x08                      # bit of the array flags' second byte
PIECE = 1 << 20                     # compressed bytes handed to zlib at a time
WINDOW = 4 << 20                    # most that is inflated at a time on the way to what a read asks for
SMALL = 1 << 16                     # longest dimensions, name or field names element that is believed
LISTED = 8                          # entries of a list in an error; a struct's fields: five times as many
PNG = b"\x89PNG\r\n\x1a\n"
COLOURS = {0: "grey", 2: "RGB", 4: "grey with alpha", 6: "RGB with alpha"}      # the PNG colour types read
MASKS = ("this snippet reads binary masks stored as grey PNGs, or as RGB PNGs whose three samples are equal, with "
         "or without an alpha sample that is opaque everywhere; a pixel that is not 0 is in the mask")
READS = ("this snippet reads a real numeric array of (rows, columns, samples) or (rows, columns) that is a "
         "variable of the file or a field of 1 x 1 structs below one")


# ------------------------------------------------------------------------------------------------ the MAT-file

def _at(fh: BinaryIO, pos: int, n: int) -> bytes:
    fh.seek(pos)
    return fh.read(n) if n > 0 else b""


class _Element:
    """One variable of a MAT-file as the bytes of its miMATRIX element, from the element's tag on. A compressed
    variable is inflated only as far as the last byte asked for, and of what it inflates on the way there it
    keeps no more than WINDOW bytes: the bytes come in rising order, and a span before the last one asked for
    inflates the variable again from its start."""

    def __init__(self, fh: BinaryIO, at: int, nbytes: int, compressed: bool, url: str):
        self._fh, self._file_at, self._nbytes, self.compressed, self.url = fh, at, nbytes, compressed, url
        self.at = at - 8            # of the variable's tag in the file: what an error names it by
        self.inflated = 0           # bytes inflated since the file was opened, for the record
        self._start()

    def _start(self) -> None:
        self._z = zlib.decompressobj() if self.compressed else None
        self._buf = bytearray()     # the element's bytes from _base on
        self._base = 0
        self._fed = 0               # bytes of the zlib stream read from the file
        self._tail = b""            # of those, the ones zlib has not taken yet

    def span(self, lo: int, hi: int) -> bytes:
        """Bytes [lo, hi) of the element; fewer when it ends sooner."""
        if self._z is None:         # the element lies in the file as it is, its tag 8 bytes before its body
            return _at(self._fh, self.at + lo, min(hi, 8 + self._nbytes) - lo)
        if lo < self._base:
            self._start()
        try:
            while self._base + len(self._buf) < hi and not self._z.eof:
                drop = min(lo - self._base, len(self._buf))
                if drop > 0:        # what lies before the span is not kept
                    del self._buf[:drop]
                    self._base += drop
                piece = self._tail
                if not piece:
                    want = min(max(hi - self._base - len(self._buf), 4096), PIECE)  # deflate never needs much more
                    piece = _at(self._fh, self._file_at + self._fed, min(want, self._nbytes - self._fed))
                    if not piece:
                        break
                    self._fed += len(piece)
                more = self._z.decompress(piece, min(hi - self._base - len(self._buf), WINDOW))
                self._tail = self._z.unconsumed_tail
                self._buf += more
                self.inflated += len(more)
        except zlib.error as e:
            raise ValueError(f"{self.url}: the compressed variable at byte {self.at} is damaged: {e}") from None
        with memoryview(self._buf) as m:    # a copy: nothing keeps hold of the buffer, which grows and shrinks
            return bytes(m[max(lo - self._base, 0):max(hi - self._base, 0)])


class _Node(NamedTuple):
    path: str               # the variable's name, then the names of the fields that lead here, joined by '.'
    mclass: int             # 0 for an element without content
    flags: int
    dims: tuple[int, ...]
    body: int               # offset in its _Element of what follows the name: a numeric array's data tag
    end: int                # offset of the end of this array's element

    def describe(self) -> str:
        return f"{self.path!r} ({NAMES.get(self.mclass, f'class {self.mclass}')} {list(self.dims)})"

    def fits(self) -> bool:
        return (self.mclass in CLASSES and not self.flags & COMPLEX and len(self.dims) in (2, 3)
                and min(self.dims) > 0)

    def values(self) -> int:
        return int(np.prod(self.dims, dtype=np.int64)) if self.dims else 0


def _sub(el: _Element, pos: int) -> tuple[int, int, int, int]:
    """(type, byte count, data offset, next sub-element's offset) of the sub-element whose tag is at `pos`. A
    small element (1 to 4 data bytes) packs type and count into the first word and the data into the second."""
    word, n = struct.unpack("<II", el.span(pos, pos + 8))
    if word >> 16:
        if word >> 16 > 4:
            raise ValueError(f"a small data element of {word >> 16} bytes")
        return word & 0xFFFF, word >> 16, pos + 4, pos + 8
    return word, n, pos + 8, pos + 8 + n + (-n % 8)


def _node(el: _Element, pos: int, path: str | None) -> _Node:
    """What the miMATRIX element at `pos` says before its content. A variable is named by itself (`path` None),
    a struct's field by its struct."""
    mtype, size = struct.unpack("<II", el.span(pos, pos + 8))
    if mtype != MI_MATRIX:
        raise ValueError(f"an element of type {mtype} where a miMATRIX ({MI_MATRIX}) belongs")
    end = pos + 8 + size
    if size == 0:
        return _Node(path or "", 0, 0, (0, 0), end, end)
    t, n, start, p = _sub(el, pos + 8)
    if t != MI_UINT32 or n != 8:
        raise ValueError(f"array flags of type {t} and {n} bytes, not miUINT32 and 8")
    word, = struct.unpack("<I", el.span(start, start + 4))
    mclass, flags = word & 0xFF, (word >> 8) & 0xFF
    if mclass == OPAQUE:
        return _Node(path or "", mclass, flags, (), end, end)
    t, n, start, p = _sub(el, p)
    if t != MI_INT32 or n % 4 or n > SMALL:
        raise ValueError(f"dimensions of type {t} and {n} bytes, not miINT32")
    dims = struct.unpack(f"<{n // 4}i", el.span(start, start + n))
    t, n, start, p = _sub(el, p)
    if t != MI_INT8 or n > SMALL:
        raise ValueError(f"a name of type {t} and {n} bytes, not miINT8")
    name = el.span(start, start + n).decode("latin-1")
    return _Node(name if path is None else path, mclass, flags, dims, p, end)


def _walk(el: _Element, pos: int, path: str | None, into: Callable[[str], bool]) -> Iterator[_Node]:
    """The array whose element is at `pos`, then, where it is a 1 x 1 struct that `into` wants entered, its
    fields in file order, each walked the same way. What is not entered is passed over by its length."""
    node = _node(el, pos, path)
    yield node
    if node.mclass != STRUCT or node.values() != 1 or not into(node.path):
        return
    t, n, start, p = _sub(el, node.body)
    if t != MI_INT32 or n != 4:
        raise ValueError(f"a struct's field name length of type {t} and {n} bytes, not miINT32 and 4")
    width, = struct.unpack("<i", el.span(start, start + 4))
    t, n, start, p = _sub(el, p)
    if t != MI_INT8 or width <= 0 or n % width or n > SMALL:
        raise ValueError(f"a struct's field names of type {t} and {n} bytes, not miINT8 in names of {width}")
    names = el.span(start, start + n)
    for i in range(0, n, width):
        _, size = struct.unpack("<II", el.span(p, p + 8))
        if p + 8 + size > node.end:
            raise ValueError(f"a field of {node.path!r} runs past the end of its struct")
        yield from _walk(el, p, f"{node.path}.{names[i:i + width].split(bytes(1))[0].decode('latin-1')}", into)
        p += 8 + size


def _elements(fh: BinaryIO, url: str) -> Iterator[_Element]:
    """The variables of a MAT-file, in file order."""
    size, head = fh.seek(0, 2), _at(fh, 0, HEADER)
    if len(head) < HEADER or head[:len(MAGIC)] != MAGIC:
        raise ValueError(f"{url}: not a MATLAB v5 MAT-file: header={head[:20]!r} (a v7.3 file is HDF5, which "
                         "this snippet does not read)")
    if head[126:128] != b"IM":
        raise ValueError(f"{url}: endian indicator {head[126:128]!r}, not b'IM': a big-endian (b'MI') or damaged "
                         "MAT-file, which this snippet does not read")
    pos = HEADER
    while pos < size:
        tag = _at(fh, pos, 8)
        mtype, n = struct.unpack("<II", tag) if len(tag) == 8 else (0, 0)
        if mtype not in (MI_MATRIX, MI_COMPRESSED) or pos + 8 + n > size:
            raise ValueError(f"{url}: the element at byte {pos} of the file's {size} is not a MAT v5 variable "
                             f"(type {mtype}, {n} bytes)")
        yield _Element(fh, pos + 8, n, mtype == MI_COMPRESSED, url)
        pos += 8 + n        # top-level elements follow each other without padding


def _short(items: list[str], most: int = LISTED) -> str:
    more = len(items) - most
    return ", ".join(items[:most]) + (f" and {more} more" if more > 0 else "") if items else "none"


def _why(path: str | None, nodes: list[_Node]) -> str:
    """Why `path` is not an array this snippet reads, and what the file offers instead."""
    by_path = {n.path: n for n in reversed(nodes)}
    inside = None           # the struct whose fields the error lists
    if path is None:
        what = ("params.path is required to read the image: the name of a variable and of the struct fields "
                "that lead to the array, joined by '.' (params.masks, to read the masks beside these files)")
    elif path in by_path:
        found = by_path[path]
        if found.mclass == STRUCT and found.values() == 1:
            what, inside = f"{found.describe()} is a struct: the path has to go on to one of its fields", found
        elif found.mclass not in CLASSES:
            what = f"{found.describe()} is not a numeric array"
        elif found.flags & COMPLEX:
            what = f"{found.describe()} is complex"
        else:
            what = f"{found.describe()} is not (rows, columns) or (rows, columns, samples), each at least 1"
    else:
        parts = path.split(".")
        what = f"no variable {parts[0]!r}"
        for i in range(len(parts) - 1, 0, -1):
            if (parent := by_path.get(".".join(parts[:i]))) is not None:
                if parent.mclass == STRUCT and parent.values() == 1:
                    what, inside = f"{parent.describe()} has no field {parts[i]!r}", parent
                else:
                    what = (f"{parent.describe()} is not a 1 x 1 struct, so {'.'.join(parts[i:])!r} is not "
                            "looked for inside it")
                break
    text = f"{what}. The file's variables (class [dimensions]): " + _short(
        [n.describe() for n in nodes if "." not in n.path])
    if inside is not None:
        cut = len(inside.path) + 1
        below = [n._replace(path=n.path[cut:]) for n in nodes
                 if n.path.startswith(inside.path + ".") and "." not in n.path[cut:]]
        text += f". The fields of {inside.path!r}: " + _short([n.describe() for n in below], 5 * LISTED)
    largest = sorted((n for n in nodes if n.fits()), key=lambda n: -n.values())
    return (f"{text}. The largest arrays of the file that params.path can name (of {len(largest)}): "
            f"{_short([n.describe() for n in largest])}; {READS}")


def _find(fh: BinaryIO, path: str | None, url: str) -> tuple[_Element, _Node]:
    """The array at `path` and the variable it lies in, checked to be one this snippet reads. Only the structs
    on the path are entered, and the walk stops at the array; an error walks the whole file to say what it
    holds."""
    try:
        if path is not None:
            for el in _elements(fh, url):
                for node in _walk(el, 0, None, lambda p: path.startswith(p + ".")):
                    if node.path == path and node.fits():
                        return el, node
        nodes = [n for el in _elements(fh, url) for n in _walk(el, 0, None, lambda p: True)]
    except struct.error:
        raise ValueError(f"{url}: a variable of the file ends inside one of its headers: not a whole MAT v5 "
                         "file") from None
    raise ValueError(f"{url}: {_why(path, nodes)}")


class _Image:
    """One file's array: whole columns of one sample at a time, as (rows, columns) of the class's dtype."""

    def __init__(self, fh: BinaryIO, el: _Element, node: _Node, url: str):
        self.fh, self.el, self.node, self._url = fh, el, node, url
        self.dtype = np.dtype(CLASSES[node.mclass])
        try:                        # the data's tag: no values
            t, n, start, _ = _sub(el, node.body)
        except struct.error:
            raise self._error("ends before its data") from None
        if t not in STORED:
            raise self._error(f"has data of type {t}, not a numeric type")
        self._stored, self._data = np.dtype(STORED[t]), start
        if n != node.values() * self._stored.itemsize:
            raise self._error(f"has {n} bytes of {self._stored} as data, not {node.values()} values")

    def _error(self, what: str) -> ValueError:
        return ValueError(f"{self._url}: {self.node.describe()} {what}")

    def columns(self, c: int, lo: int, hi: int) -> np.ndarray:
        """Columns [lo, hi) of sample c as a C-ordered (rows, hi - lo) array."""
        rows, cols = self.node.dims[:2]
        nbytes = (hi - lo) * rows * self._stored.itemsize
        first = self._data + (c * cols + lo) * rows * self._stored.itemsize     # columns first, samples slowest
        buf = self.el.span(first, first + nbytes)
        if len(buf) != nbytes:
            raise self._error(f"is damaged: it ends {nbytes - len(buf)} bytes before the end of columns "
                              f"{lo}..{hi - 1} of sample {c}")
        a = np.frombuffer(buf, self._stored).reshape((rows, hi - lo), order="F")
        out = a.astype(self.dtype, order="C")   # MATLAB may store a class in a narrower type when the values fit
        if not np.can_cast(self._stored, self.dtype, "safe") and not np.array_equal(out, a):
            raise self._error(f"is stored as {self._stored} with values its class cannot hold")
        return out


def _picks(sel: int | slice, n: int) -> tuple[range | list[int], bool]:
    """The indices `sel` takes of an axis of length n, and whether the axis stays in the result."""
    if isinstance(sel, slice):
        return range(n)[sel], True
    return [range(n)[sel]], False       # IndexError when out of range, like numpy


def _open(io: IO, url: str) -> BinaryIO:
    try:
        fh = io.open(url)           # a stored member or a plain url: read by range
        fh.read(1)                  # a server that ignores Range says so at the first read
        return fh
    except NeedsFetch:              # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url).open("rb")


class _Images:
    def __init__(self, io: IO, urls: list[str], path: str | None):
        self._io, self._urls, self._path = io, urls, path
        fh = _open(io, urls[0])
        first = _Image(fh, *_find(fh, path, urls[0]), urls[0])   # headers only: no value is read or inflated
        self._dims, self._class = tuple(int(d) for d in first.node.dims), first.node.mclass
        self.dtype = first.dtype
        self.axes = "zcyx" if len(self._dims) == 3 else "zyx"
        self.shape = (len(urls),) + self._dims[2:] + self._dims[:2]
        self.access = "plane"           # one file per z plane: a region costs its file (a deflated member whole)
        self.voxel_size_nm = None       # the snippet reads no calibration from a MAT-file
        self._last: tuple[int, _Image] = (0, first)     # the last file read: patches of one plane follow

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        rows, cols = self._dims[:2]
        zs, keep_z = _picks(region.get("z", slice(None)), len(self._urls))
        cs, keep_c = _picks(region.get("c", slice(None)), self._dims[2]) if "c" in self.axes else ([0], False)
        xs, keep_x = _picks(region.get("x", slice(None)), cols)
        ysel = region.get("y", slice(None))
        lo, hi = (min(xs[0], xs[-1]), max(xs[0], xs[-1]) + 1) if len(xs) else (0, 0)
        step = xs.step if isinstance(xs, range) else 1
        tail = np.empty((rows, 0), bool)[ysel].shape[:-1] + ((len(xs),) if keep_x else ())
        out = np.empty((len(zs), len(cs)) + tail, self.dtype)
        if out.size:
            for i, k in enumerate(zs):
                for j in sorted(range(len(cs)), key=cs.__getitem__):    # in file order: nothing inflated twice
                    block = self._file(k).columns(cs[j], lo, hi)[ysel]  # (Y, hi - lo), or (hi - lo,) of one row
                    if step < 0:
                        block = block[..., ::-1]
                    out[i, j] = block[..., ::abs(step)] if keep_x else block[..., 0]
        return out[slice(None) if keep_z else 0, slice(None) if keep_c else 0]

    def _file(self, k: int) -> _Image:
        """File k's array, checked against file 0's."""
        if self._last[0] != k:
            url, fh = self._urls[k], _open(self._io, self._urls[k])
            el, node = _find(fh, self._path, url)
            if tuple(node.dims) != self._dims or node.mclass != self._class:
                raise ValueError(f"{url}: {node.describe()} differs from the first file's "
                                 f"({NAMES[self._class]} {list(self._dims)}); all files of one array must agree")
            self._last[1].fh.close()
            self._last = (k, _Image(fh, el, node, url))
        return self._last[1]


# ------------------------------------------------------------------------------------------------ the masks

def _folder(url: str) -> tuple[str, str]:
    """A file's url as its folder (the zip and the member's folders, or a plain url's path, with the separator
    that ends it) and its file name."""
    cut = max(url.rfind("/"), url.rfind("::") + 1)
    return url[:cut + 1], url[cut + 1:]


def _paired(mats: list[str], pngs: list[str], masks: str) -> list[str]:
    """The mask's url of each .mat file, in the .mat files' order: every .mat file has one among `pngs`, and no
    .png is left over."""
    if masks.count("{stem}") != 1 or any(ch in masks for ch in "*?[]") or masks.startswith(("/", ".")):
        raise ValueError(f"params.masks {masks!r} is not the name of a .mat file's mask from the .mat file's "
                         "folder, with {stem} once for the .mat file's name without '.mat' and no wildcard, e.g. "
                         "'mask/{stem}.png'")
    want = []
    for url in mats:
        folder, name = _folder(url)
        want.append(folder + masks.replace("{stem}", name[:-len(".mat")]))
    have = set(pngs)
    without = [f"{_folder(m)[1]!r} (no {w.rpartition('::')[2]!r})" for m, w in zip(mats, want) if w not in have]
    stray = sorted(have - set(want))
    if without or stray:
        raise ValueError(
            f"params.masks {masks!r} gives {len(mats) - len(without)} of the {len(mats)} .mat files of the urls a "
            f".png of the urls. .mat files without their mask ({len(without)}): {_short(without)}. .png files "
            f"that are no .mat file's mask ({len(stray)}): {_short([repr(u.rpartition('::')[2]) for u in stray])}. "
            "The mask of <folder>/<stem>.mat is <folder>/<params.masks with the stem>, and the urls must name "
            "it: every .mat file needs its mask and every .png its .mat file, so that the planes are those of "
            "the image read from the same .mat urls. Add the masks' glob to the urls, or narrow the globs to "
            "the files that pair")
    return want


def _size(head: bytes, url: str) -> tuple[int, int]:
    """(height, width) of a PNG this snippet reads as a mask, from its first bytes."""
    if len(head) < 29 or head[:8] != PNG or head[12:16] != b"IHDR":
        raise ValueError(f"{url}: not a PNG file: it starts with {head[:16]!r}")
    width, height, depth, colour = struct.unpack(">IIBB", head[16:26])
    if colour not in COLOURS:
        raise ValueError(f"{url}: a {'palette' if colour == 3 else f'colour type {colour}'} PNG of {depth} bit, "
                         f"{width} x {height}; {MASKS}")
    return height, width


class _Masks:
    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        with _open(io, urls[0]) as fh:      # the first mask's header: a mask is a few kB, staged whole
            height, width = _size(_at(fh, 0, 29), urls[0])
        self.axes, self.shape, self.dtype = "zyx", (len(urls), height, width), np.dtype(bool)
        self.access = "plane"           # one file per z plane, decoded whole
        self.voxel_size_nm = None
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        zs, keep_z = _picks(region.get("z", slice(None)), len(self._urls))
        box = (region.get("y", slice(None)), region.get("x", slice(None)))
        out = np.empty((len(zs),) + np.empty(self.shape[1:], bool)[box].shape, self.dtype)
        for i, k in enumerate(zs):
            out[i] = self._plane(k)[box]
        return out if keep_z else out[0]

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            url = self._urls[k]
            with _open(self._io, url) as fh:
                data = _at(fh, 0, fh.seek(0, 2))
            if _size(data, url) != self.shape[1:]:
                raise ValueError(f"{url}: a mask of {_size(data, url)} (height, width), not the first mask's "
                                 f"{self.shape[1:]}; all masks of one array must agree")
            try:
                a = imagecodecs.png_decode(data)
            except Exception as e:      # imagecodecs raises its own error types
                raise ValueError(f"{url}: the PNG does not decode: {e}") from None
            a = a[..., None] if a.ndim == 2 else a      # (height, width, samples): grey or R, G, B, then alpha
            if a.shape[:2] != self.shape[1:] or a.shape[2] > 4:
                raise ValueError(f"{url}: the PNG decodes to an array of shape {a.shape}, not {self.shape[1:]} "
                                 "pixels of 1 to 4 samples")
            if a.shape[2] in (2, 4):    # an alpha sample, stored or made by the decoder from a tRNS chunk
                clear = int((a[..., -1] != np.iinfo(a.dtype).max).sum())
                if clear:
                    raise ValueError(f"{url}: {clear} pixels of the mask are not opaque (alpha "
                                     f"{int(a[..., -1].min())}..{int(a[..., -1].max())}); {MASKS}")
                a = a[..., :-1]
            grey = a[..., 0]
            if a.shape[2] == 3 and (differ := int(((grey != a[..., 1]) | (grey != a[..., 2])).sum())):
                raise ValueError(f"{url}: R, G and B differ on {differ} pixels of the mask: a colour picture; "
                                 f"{MASKS}")
            self._last = (k, grey != 0)      # the decoder scales a 1-bit 1 to 255: only whether it is 0 is kept
        return self._last[1]


# ------------------------------------------------------------------------------------------------ the binding

def _expand(urls: tuple[str, ...], io: IO) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching files, sorted by name; other urls
    pass through. Binding order is kept across urls."""
    out = [u for url in urls for u in io.expand(url)]
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return out


def open_array(src: Source, io: IO) -> Array:
    path, masks = src.params.get("path"), src.params.get("masks")
    for name, value in (("path", path), ("masks", masks)):
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"params.{name} {value!r} is not a non-empty string")
    if path is not None and masks is not None:
        raise ValueError("params.path and params.masks are both set: an entry of the binding is one array, the "
                         "image (path) or the masks of the same .mat files (masks)")
    urls = _expand(src.urls, io)
    mats = [u for u in urls if u.lower().endswith(".mat")]
    pngs = [u for u in urls if u.lower().endswith(".png")]
    if len(mats) + len(pngs) != len(urls) or not mats:
        other = [repr(_folder(u)[1]) for u in urls if not u.lower().endswith((".mat", ".png"))]
        raise ValueError(f"the urls name {len(mats)} .mat files, {len(pngs)} .png files and {len(other)} others "
                         f"({_short(other)}): the planes of both arrays are the .mat files, so the urls name "
                         "at least one, and besides them only their mask PNGs")
    if masks is not None:
        return _Masks(io, _paired(mats, pngs, masks))
    return _Images(io, mats, path)
