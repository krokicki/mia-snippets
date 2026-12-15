"""A numbered series of Gatan DigitalMicrograph 4 files (.dm4), one grey 2D image per file, over HTTP as zyx.

Each url is a plain file url or a glob over an HTTP directory index (`<dir url>/::<glob>`); `io.expand` resolves
it. The files of one glob are ordered by the numbers in their names, the urls are concatenated in binding order,
and z is the position in that list. A file's number is the last run of digits of its name before the extension
(`5N_012.dm4` is 12; the 4 of `.dm4` is not a counter).

A DM4 file is a tree of named tags, parsed here with `struct` and numpy only:

    00000004                  version 4, big-endian like every number of the tree's structure
    <u8 length of the tree>   file size - 24
    00000001                  byte order of the tag *data*: 1 little-endian, 0 big-endian
    directory: u1 sorted, u1 closed, u8 number of entries, then per entry
        u1 kind (20 directory, 21 tag, 0 end), u2 name length, name, u8 length of what follows
        tag:  "%%%%", u8 n, n x u8 type info, data.  type info: [t] a number, [15, 0, k, (0, t) x k] a struct,
              [20, t, count] an array, [20, 15, 0, k, (0, t) x k, count] an array of structs
    8 zero bytes

Every entry states its length, so the parser steps over what it does not need: the pixel arrays and anything of
a type it does not know. The image is in /ImageList/[i]/ImageData: `Data` (the pixels, rows from the top, x
fastest), `Dimensions` (x, y), `DataType`, `PixelDepth` and `Calibrations/Dimension/[0..1]` (Scale, Units).
A file usually holds two images, the one it shows and an RGB thumbnail of it; the one read is the one the
document shows (/DocumentObjectList/[0]/ImageSource -> /ImageSourceList/[k]/ImageRef), or `params.image`.
"""
import re
import struct
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "dm4-series-glob-i531"
DIGITS = re.compile(r"(\d+)")
ESCAPE = re.compile(r"%([0-9A-Fa-f]{2})")
WINDOW = 1 << 16                 # the tag tree is read in windows of this size
SMALL = 4096                     # an array of up to this many values is decoded; a longer one is kept as a place
DEPTH = 64                       # nesting of directories accepted
LISTED = 40                      # file names or images named in an error

# the types of tag data, and the grey image types of ImageData/DataType (complex, RGB and packed types are not read)
TAG_TYPES = {2: "i2", 3: "i4", 4: "u2", 5: "u4", 6: "f4", 7: "f8", 8: "u1", 9: "i1", 10: "u1", 11: "i8", 12: "u8"}
IMAGE_TYPES = {1: "i2", 2: "f4", 6: "u1", 7: "i4", 9: "i1", 10: "u2", 11: "u4", 12: "f8"}
UNIT_NM = {"nm": 1.0, "µm": 1e3, "μm": 1e3, "um": 1e3, "micron": 1e3, "microns": 1e3, "mm": 1e6,
           "cm": 1e7, "m": 1e9, "pm": 1e-3, "Å": 0.1, "Å": 0.1, "a": 0.1, "angstrom": 0.1}

Dir = list[tuple[str, object]]   # a directory's entries in file order; unnamed entries have the name ""


class _Blob:
    """An array too long to decode: where its values lie in the file."""

    def __init__(self, offset: int, kind: int, count: int) -> None:
        self.offset, self.kind, self.count = offset, kind, count


class _Tree:
    """The tag tree of one DM4 file, read through `fh` in windows."""

    def __init__(self, fh: BinaryIO, url: str) -> None:
        self._fh, self._url, self._pos, self._start, self._buf = fh, url, 0, 0, b""
        self.size = fh.seek(0, 2)
        head = self._read(16) if self.size >= 16 else b""
        version, length, order = struct.unpack(">IQI", head) if head else (0, 0, 0)
        if version != 4 or order not in (0, 1):
            what = "a DigitalMicrograph 3 file (.dm3), which this snippet does not read" if version == 3 and head \
                else "not a DigitalMicrograph 4 file"
            raise ValueError(f"{url}: {what}: it starts with {head.hex() or 'nothing'} and has {self.size} bytes; "
                             "a DM4 file starts with 00000004, the 8-byte length of its tag tree and 00000000 or "
                             "00000001")
        self._order = "<" if order == 1 else ">"
        self.root: Dir = self._directory(0)

    def _read(self, n: int) -> bytes:
        at = self._pos - self._start
        if at < 0 or at + n > len(self._buf):
            self._fh.seek(self._pos)
            self._buf, self._start, at = self._fh.read(max(n, WINDOW)), self._pos, 0
        out = self._buf[at:at + n]
        if len(out) != n:
            raise ValueError(f"{self._url}: the file ends inside its tag tree, at byte {self._pos + len(out)}")
        self._pos += n
        return out

    def _directory(self, depth: int) -> Dir:
        if depth > DEPTH:
            raise ValueError(f"{self._url}: tag directories nested deeper than {DEPTH}")
        _, _, n = struct.unpack(">BBQ", self._read(10))
        entries: Dir = []
        for _ in range(n):
            kind, name_len = struct.unpack(">BH", self._read(3))
            name = self._read(name_len).decode("latin-1")
            (length,) = struct.unpack(">Q", self._read(8))
            end = self._pos + length
            if kind not in (20, 21) or end > self.size:
                raise ValueError(f"{self._url}: tag {name!r} at byte {self._pos} has kind {kind} and length "
                                 f"{length}; the tag tree is damaged or not DM4")
            entries.append((name, self._directory(depth + 1) if kind == 20 else self._tag(name == "Data")))
            self._pos = end         # also steps over what was not decoded
        return entries

    def _tag(self, pixels: bool) -> object:
        """A tag's value: a number, a tuple (a struct or a short array), a str (a short array of 16-bit
        characters), a _Blob (a long array, and any array of `pixels`), or None for a type that is not decoded."""
        if self._read(4) != b"%%%%":
            return None
        (n,) = struct.unpack(">Q", self._read(8))
        if not 1 <= n <= 1024:
            return None
        info = struct.unpack(f">{n}Q", self._read(8 * n))
        if info[0] in TAG_TYPES and n == 1:
            return self._values(info[0], 1)[0]
        if info[0] == 15 and n >= 3 and n == 3 + 2 * info[2] and all(t in TAG_TYPES for t in info[4::2]):
            return tuple(self._values(t, 1)[0] for t in info[4::2])
        if info[0] == 20 and n == 3 and info[1] in TAG_TYPES:
            if info[2] > SMALL or pixels:
                return _Blob(self._pos, info[1], info[2])
            values = self._values(info[1], info[2])
            if info[1] == 4:        # 16-bit characters: a name, a unit
                return values.astype("<u2").tobytes().decode("utf-16-le", "replace")
            return tuple(values.tolist())
        return None

    def _values(self, kind: int, count: int) -> np.ndarray:
        dtype = np.dtype(self._order + TAG_TYPES[kind])
        return np.frombuffer(self._read(dtype.itemsize * count), dtype).astype(dtype.newbyteorder("="))

    @property
    def order(self) -> str:
        return self._order


def _get(d: object, *path: str | int) -> object:
    """The entry at `path` below directory `d`: a name, or the position of an entry in its directory. None when
    there is none."""
    for step in path:
        if not isinstance(d, list):
            return None
        if isinstance(step, int):
            d = d[step][1] if 0 <= step < len(d) else None
        else:
            d = next((v for k, v in d if k == step), None)
    return d


def _number(v: object) -> float | None:
    return float(v) if isinstance(v, (int, float, np.integer, np.floating)) and not isinstance(v, bool) else None


def _nm(calibration: object) -> float | None:
    """A calibration directory's Scale in nm, or None when it states no positive scale in a unit known here."""
    scale, unit = _number(_get(calibration, "Scale")), _get(calibration, "Units")
    factor = UNIT_NM.get(unit.strip().lower()) if isinstance(unit, str) else None
    return scale * factor if scale is not None and factor is not None and 0 < scale < float("inf") else None


class _Image:
    """What one entry of /ImageList says: its pixels' place, size, type and calibration; `why` says why it is
    not a grey 2D image this snippet reads, if it is not."""

    def __init__(self, entry: object, order: str) -> None:
        data = _get(entry, "ImageData")
        name = _get(entry, "Name")
        self.name = name if isinstance(name, str) else ""
        dims = _get(data, "Dimensions")
        self.dims: tuple[int, ...] = tuple(int(v) for _, v in dims if _number(v) is not None) \
            if isinstance(dims, list) else ()
        code, depth = _number(_get(data, "DataType")), _number(_get(data, "PixelDepth"))
        self.code = int(code) if code is not None else None
        blob = _get(data, "Data")
        self.why: str | None = None
        self.offset, self.dtype, self.stored = 0, np.dtype("u1"), np.dtype("u1")
        if not isinstance(blob, _Blob):
            self.why = "no pixel array"
        elif self.code not in IMAGE_TYPES:
            self.why = f"data type {self.code} is not a grey type ({', '.join(map(str, IMAGE_TYPES))})"
        elif len(self.dims) != 2 or min(self.dims) < 1:
            self.why = f"{len(self.dims)} dimensions, not 2"
        else:
            self.stored = np.dtype(order + IMAGE_TYPES[self.code])
            self.dtype = self.stored.newbyteorder("=")
            if (np.dtype(TAG_TYPES[blob.kind]).itemsize != self.stored.itemsize or depth != self.stored.itemsize
                    or blob.count != self.dims[0] * self.dims[1]):
                self.why = (f"its Data holds {blob.count} values of tag type {blob.kind}, which is not "
                            f"{self.dims[0]} x {self.dims[1]} pixels of {self.dtype} (PixelDepth {depth})")
            self.offset = blob.offset
        self.nx, self.ny = (self.dims + (0, 0))[:2]
        # voxel size: Calibrations/Dimension [0] is x and [1] is y; the section thickness of a serial block-face
        # series is in the image's tags, as the calibration of the dimension (2) that a single section lacks
        size = {"z": _nm(_get(entry, "ImageTags", "Meta Data", "Dimension info", "2")),
                "y": _nm(_get(data, "Calibrations", "Dimension", 1)),
                "x": _nm(_get(data, "Calibrations", "Dimension", 0))}
        self.voxel_size_nm: dict[str, float] = {a: v for a, v in size.items() if v is not None}

    def describe(self) -> str:
        size = " x ".join(map(str, self.dims)) or "no size"
        kind = IMAGE_TYPES.get(self.code, "RGB" if self.code == 23 else f"data type {self.code}")
        return f"{self.name!r} {size} (x, y) {np.dtype(kind).name if self.code in IMAGE_TYPES else kind}"


def _image(tree: _Tree, url: str, wanted: int | None) -> _Image:
    """The image of the file that is read: `wanted`, else the one its document shows, else its only one."""
    entries = _get(tree.root, "ImageList")
    images = [_Image(v, tree.order) for _, v in entries] if isinstance(entries, list) else []
    source = _number(_get(tree.root, "DocumentObjectList", 0, "ImageSource"))
    shown = _number(_get(tree.root, "ImageSourceList", int(source), "ImageRef")) if source is not None else None
    if shown is None and len(images) == 1:
        shown = 0
    listing = "; ".join(f"{i}: {im.describe()}" + (", the one the document shows" if i == shown else "")
                        for i, im in enumerate(images[:LISTED])) or "none"
    if wanted is None and (shown is None or not 0 <= shown < len(images)):
        raise ValueError(f"{url}: the file does not say which of its images it shows; name one with params.image. "
                         f"Its images: {listing}")
    index = int(shown) if wanted is None else wanted
    if not 0 <= index < len(images):
        raise ValueError(f"{url}: params.image is {index}, and the file has {len(images)} image(s): {listing}")
    if images[index].why:
        raise ValueError(f"{url}: image {index} is not a grey 2D image this snippet reads ({images[index].why}). "
                         f"The file's images: {listing}")
    return images[index]


class _Series:
    def __init__(self, io: IO, urls: list[str], wanted: int | None) -> None:
        self._io, self._urls, self._wanted = io, urls, wanted
        self._images: dict[int, _Image] = {}
        first = self._file(0)
        self._ny, self._nx = first.ny, first.nx
        self.dtype: np.dtype = first.dtype
        self.axes: str = "zyx" if len(urls) > 1 else "yx"
        self.shape: tuple[int, ...] = (len(urls), self._ny, self._nx)[3 - len(self.axes):]
        # the first file's calibration stands for the series; z only where there is a z
        size = {a: v for a, v in first.voxel_size_nm.items() if a in self.axes}
        self.voxel_size_nm: dict[str, float] | None = size if {"y", "x"} <= set(size) else None
        self.access = "chunk"       # the pixels are stored raw: a range of rows is a range of bytes

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if "z" not in self.axes:
            return self._plane(0, y, x)
        sel = region.get("z", slice(None))
        if isinstance(sel, slice):
            planes = [self._plane(k, y, x) for k in range(self.shape[0])[sel]]
            return np.stack(planes) if planes else np.empty((0, self._ny, self._nx), self.dtype)[:, y, x]
        return self._plane(range(self.shape[0])[sel], y, x)     # IndexError when out of range, like numpy

    def _open(self, k: int) -> BinaryIO:
        try:
            return self._io.open(self._urls[k])
        except NeedsFetch:          # a server without Range: stage the whole file
            return open(self._io.fetch(self._urls[k]), "rb")

    def _file(self, k: int) -> _Image:
        """The image of file k, its tag tree parsed once."""
        if k not in self._images:
            url = self._urls[k]
            with self._open(k) as fh:
                image = _image(_Tree(fh, url), url, self._wanted)
            if k > 0 and ((image.ny, image.nx) != (self._ny, self._nx) or image.dtype != self.dtype):
                raise ValueError(f"{url}: {image.dtype} {image.ny} x {image.nx} (y, x) differs from the first "
                                 f"file's {self.dtype} {self._ny} x {self._nx}; all files of one series must agree")
            self._images[k] = image
        return self._images[k]

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        image = self._file(k)
        ny, nx = self._ny, self._nx
        rows = range(ny)[y] if isinstance(y, slice) else range(range(ny)[y], range(ny)[y] + 1)
        if len(rows) == 0:
            return np.empty((ny, nx), self.dtype)[y, x]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        row = nx * image.stored.itemsize
        with self._open(k) as fh:
            fh.seek(image.offset + lo * row)
            buf = fh.read((hi - lo) * row)
        if len(buf) != (hi - lo) * row:
            raise ValueError(f"{self._urls[k]}: the file ends inside its pixel data")
        block = np.frombuffer(buf, image.stored).reshape(hi - lo, nx).astype(self.dtype, copy=False)
        if not isinstance(y, slice):
            return block[0, x]
        picked = block if rows.step == 1 else block[np.arange(rows.start, rows.stop, rows.step) - lo]
        return picked[:, x]


def _name(url: str) -> str:
    """The file name of a url as it is spelled on the server: the last path step, %-escapes decoded."""
    return ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), url[url.rfind("/") + 1:])


def _natural(url: str) -> list[tuple[int, str]]:
    """Sort key that compares the digit runs of a name as numbers: s_2.dm4 < s_10.dm4."""
    return [(int(part), "") if part.isdigit() else (-1, part) for part in DIGITS.split(_name(url))]


def _counter(url: str) -> int | None:
    """The number of a file in its series: the last digit run of its name before the extension (`5N_012.dm4` is
    12, never the 4 of dm4), or None without one."""
    name = _name(url)
    runs = DIGITS.findall(name[:name.rfind(".")] if "." in name else name)
    return int(runs[-1]) if runs else None


def _files(src: Source, io: IO, count: int | None) -> list[str]:
    """The planes' file urls in z order: each url's files in number order, the urls in binding order."""
    files: list[str] = []
    for url in src.urls:
        found = sorted(io.expand(url), key=_natural)
        if not found:
            raise ValueError(f"{url} matches no file")
        files += found
    if not files:
        raise ValueError(f"{NAME} needs at least one url")
    if len(set(files)) != len(files):
        raise ValueError("the urls name the same file twice")
    if count is not None and len(files) != count:
        names = ", ".join(_name(f) for f in files[:LISTED]) + (", ..." if len(files) > LISTED else "")
        raise ValueError(f"the urls stand for {len(files)} file(s), params.count says {count}: {names}")
    if len(files) > 1:
        # the order check: a folder out of place in the binding would shuffle z silently
        numbers = [_counter(f) for f in files]
        for a, b, fa, fb in zip(numbers, numbers[1:], files, files[1:]):
            if a is None or b is None:
                raise ValueError(f"{fa if a is None else fb}: no number in the file name to order the series by")
            if b <= a:
                raise ValueError(f"{fb} (number {b}) follows {fa} (number {a}): the file numbers must increase "
                                 "along the urls; put the urls in series order")
    return files


def _int(params: dict, key: str, least: int) -> int | None:
    v = params.get(key)
    if v is not None and (isinstance(v, bool) or not isinstance(v, int) or v < least):
        raise ValueError(f"params.{key} must be an integer >= {least}, got {v!r}")
    return v


def open_array(src: Source, io: IO) -> Array:
    count, wanted = _int(src.params, "count", 1), _int(src.params, "image", 0)
    return _Series(io, _files(src, io, count), wanted)
