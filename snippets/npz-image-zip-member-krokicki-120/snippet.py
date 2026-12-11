"""One 2D image per array from a NumPy `.npz` archive: one of its arrays (chosen by `key`), and for a 3-D array
one position along its first axis (chosen by `index`). The `.npz` is a zip member or a plain URL.

An `.npz` is itself a zip that holds one `<key>.npy` member per array, so a deposit's `.npz` inside its zip is a
zip in a zip. The outer one is the harness's (`io.open` reads a stored member by range, `io.fetch` stages a
deflated one); the inner one is read here with `zipfile`, each array's `.npy` header with `numpy.lib.format`, and
its data as raw bytes. Nothing is unpickled.

Written for sets that keep their images as one stack per file, (n, y, x), where n counts independent 2D images
and is not a depth: the images have no z spacing, so they are not handed on as a zyx volume. Each image is bound
as its own `yx` array, and a mask pairs with its image through the binding's `pairs_with`, at the same `index`
of the mask's file. Values are returned as stored.

`open_array` reads the inner zip's directory and the `.npy` headers only. `read` takes the rows it is asked for
from an array that `np.savez` stored; what `np.savez_compressed` deflated is inflated from the array's start up
to the last row asked for.
"""
import struct
import zipfile
from pathlib import Path
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "npz-image-zip-member-krokicki-120"
ZIP = (b"PK\x03\x04", b"PK\x05\x06")     # a zip's first bytes: a local file header, or the end record of an empty one
NPY = b"\x93NUMPY"
SUFFIX = ".npy"
LOCAL_HEADER = 30                        # bytes of a zip local file header before its name and extra field
LISTED = 40                              # arrays named in an error
PIECE = 1 << 22                          # bytes inflated at a time on the way to the rows asked for


class _File:
    """The `.npz` file: read by range where `io.open` can (a stored member, a plain URL), otherwise staged whole
    with `io.fetch` (a deflated member, a server without Range)."""

    def __init__(self, io: IO, url: str) -> None:
        self._io, self.url = io, url
        self._path: Path | None = None
        try:
            with self.open() as fh:
                self.head: bytes = fh.read(8)
        except NeedsFetch:
            self._path = io.fetch(url)
            with self.open() as fh:
                self.head = fh.read(8)

    @property
    def staged(self) -> bool:
        return self._path is not None

    def open(self) -> BinaryIO:
        return self._path.open("rb") if self._path is not None else self._io.open(self.url)


class _Member:
    """One `<key>.npy` member of the `.npz`: what its header says, and where its data are."""

    def __init__(self, fh: BinaryIO, z: zipfile.ZipFile, info: zipfile.ZipInfo) -> None:
        self.info = info
        self.key: str = info.filename[:-len(SUFFIX)]
        self.shape: tuple[int, ...] = ()
        self.stored: np.dtype | None = None      # the dtype as the file holds it, byte order included
        self.fortran = False
        self.offset = 0                          # of the data, from the start of the member's (inflated) bytes
        self.position: int | None = None         # of the member's bytes in the .npz, when it is stored there
        self.problem: str | None = None          # why the array cannot be read, when it cannot
        try:
            with z.open(info) as m:
                version = np.lib.format.read_magic(m)
                if version == (1, 0):
                    shape, fortran, stored = np.lib.format.read_array_header_1_0(m)
                elif version == (2, 0):
                    shape, fortran, stored = np.lib.format.read_array_header_2_0(m)
                else:
                    raise ValueError(f".npy format version {version}; 1.0 and 2.0 are read")
                self.offset = m.tell()
        except Exception as e:      # not a .npy inside, an encrypted member, a header numpy refuses
            self.problem = f"unreadable: {type(e).__name__}: {e}"
            return
        self.shape, self.fortran, self.stored = tuple(int(n) for n in shape), bool(fortran), stored
        if stored.hasobject or stored.fields is not None or stored.kind not in "biuf":
            self.problem = (f"dtype {stored}: only bool, integer and float arrays are read (an object array "
                            "would need pickle, which is never used)")
        elif info.file_size - self.offset != int(np.prod(self.shape, dtype=np.int64)) * stored.itemsize:
            self.problem = (f"{info.file_size - self.offset} bytes of data, which is not its header's shape "
                            f"{list(self.shape)} of {stored}")
        elif info.compress_type == zipfile.ZIP_STORED:
            fh.seek(info.header_offset)
            local = fh.read(LOCAL_HEADER)
            if len(local) != LOCAL_HEADER or local[:4] != ZIP[0]:
                self.problem = "its local file header in the .npz is damaged"
            else:
                name, extra = struct.unpack("<HH", local[26:30])
                self.position = info.header_offset + LOCAL_HEADER + name + extra

    def describe(self) -> str:
        if self.stored is None:
            return f"{self.key} ({self.problem})"
        return f"{self.key} ({self.stored.newbyteorder('=')} {list(self.shape)})"


class _NpzImage:
    """One (Y, X) image of one array of the `.npz`: the array itself when it is 2-D, or position `index` along
    the first axis of a 3-D one."""

    axes = "yx"
    voxel_size_nm = None        # .npy and .npz carry no metadata

    def __init__(self, f: _File, m: _Member, index: int) -> None:
        self._f, self._m, self._index = f, m, index
        self._first = index * m.shape[-2] * m.shape[-1]         # the image's first value, in a C-ordered array
        self._image: np.ndarray | None = None                   # a Fortran-ordered array's image, read once
        self.shape: tuple[int, int] = (m.shape[-2], m.shape[-1])
        self.dtype: np.dtype = m.stored.newbyteorder("=")       # values unchanged; a big-endian file is byte-swapped
        if f.staged:
            self.access = "file"        # the whole .npz was the unit, and it is on disk
        elif m.position is not None and not m.fortran:
            self.access = "chunk"       # rows by range
        else:
            self.access = "plane"       # inflated, or gathered from a Fortran-ordered array, an image at a time

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ysel, xsel = region.get("y", slice(None)), region.get("x", slice(None))
        height = self.shape[0]
        if not isinstance(ysel, slice):
            row = range(height)[ysel]               # IndexError when out of range, like numpy
            return self._rows(row, row + 1)[0][xsel]
        rows = range(height)[ysel]
        if not len(rows):
            return np.empty((0, self.shape[1]), self.dtype)[:, xsel]
        lo = min(rows[0], rows[-1])
        block = self._rows(lo, max(rows[0], rows[-1]) + 1)
        return block[rows[0] - lo::rows.step][:len(rows), xsel]

    def _rows(self, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of the image as (hi - lo, X) in the native byte order."""
        height, width = self.shape
        if self._m.fortran:
            if self._image is None:
                self._image = self._gathered()
            return self._image[lo:hi]
        return self._values(self._first + lo * width, (hi - lo) * width).reshape(hi - lo, width)

    def _gathered(self) -> np.ndarray:
        """The image of a Fortran-ordered array, whose values lie spread through the whole array: all of it is
        read, the image kept."""
        m = self._m
        whole = self._values(0, int(np.prod(m.shape, dtype=np.int64))).reshape(m.shape, order="F")
        return np.ascontiguousarray(whole if whole.ndim == 2 else whole[self._index])

    def _values(self, first: int, count: int) -> np.ndarray:
        """`count` values of the array from value `first`, in stored order."""
        m = self._m
        size = m.stored.itemsize
        start, length = m.offset + first * size, count * size
        with self._f.open() as fh:
            if m.position is not None:      # stored: the bytes are where the directory says
                fh.seek(m.position + start)
                data = _exactly(fh, length)
            else:                           # deflated: there is no way to the rows but through what precedes them
                with zipfile.ZipFile(fh) as z, z.open(m.info) as stream:
                    left = start
                    while left:
                        skipped = len(stream.read(min(left, PIECE)))
                        if not skipped:
                            break
                        left -= skipped
                    data = _exactly(stream, length)
        if len(data) != length:
            raise ValueError(f"{self._f.url}: array {m.key!r} ends before its header's shape {list(m.shape)} of "
                             f"{m.stored} is complete")
        return np.frombuffer(data, m.stored).astype(self.dtype, copy=False)


def _exactly(fh: BinaryIO, length: int) -> bytes:
    """`length` bytes from `fh`, or fewer only when it ends: a read may return less than it was asked for."""
    parts: list[bytes] = []
    while length:
        part = fh.read(length)
        if not part:
            break
        parts.append(part)
        length -= len(part)
    return b"".join(parts)


def _members(f: _File) -> list[_Member]:
    """The arrays of the `.npz`, in the order its directory lists them."""
    if f.head[:6] == NPY:
        raise ValueError(f"{f.url}: a bare .npy file, not an .npz archive: {NAME} reads .npz only; a 2-D .npy is "
                         "read by image-npy-zip-member")
    if f.head[:4] not in ZIP:
        raise ValueError(f"{f.url}: not an .npz archive (a zip of .npy members): header={f.head!r}")
    with f.open() as fh:
        try:
            z = zipfile.ZipFile(fh)
        except zipfile.BadZipFile as e:
            raise ValueError(f"{f.url}: not an .npz archive, its zip directory cannot be read: {e}") from None
        with z:
            return [_Member(fh, z, info) for info in z.infolist()
                    if info.filename.endswith(SUFFIX) and not info.is_dir()]


def _offers(members: list[_Member]) -> str:
    """The arrays a binding can name as `key`, each with its dtype and stored shape."""
    rows = [m.describe() for m in members[:LISTED]]
    more = f" and {len(members) - LISTED} more" if len(members) > LISTED else ""
    return f"arrays (dtype, stored shape): {', '.join(rows) or 'none'}{more}"


def _chosen(f: _File, members: list[_Member], key: object) -> _Member:
    """The array `key` names; without a key, the only array of the file."""
    if key is None:
        if len(members) != 1:
            raise ValueError(f"{f.url}: params.key is required, the name of the array to read, since the .npz "
                             f"holds {len(members)}; {_offers(members)}")
        return members[0]
    if not isinstance(key, str) or not key:
        raise ValueError(f"{f.url}: params.key {key!r} is not an array's name; {_offers(members)}")
    for name in (key, key[:-len(SUFFIX)] if key.endswith(SUFFIX) else None):    # numpy takes 'arr_0.npy' too
        for m in members:
            if m.key == name:
                return m
    raise KeyError(f"{f.url}: no array {key!r} in the .npz; {_offers(members)}")


def _position(f: _File, m: _Member, index: object) -> int:
    """params.index as a position along the first axis of a 3-D array; 0 for a 2-D array, which takes none."""
    if len(m.shape) == 2:
        if index is not None:
            raise ValueError(f"{f.url}: params.index {index!r} does not fit array {m.key!r}, which is 2-D "
                             f"{list(m.shape)} (y, x) and one image: leave index out")
        return 0
    count = m.shape[0]
    takes = (f"array {m.key!r} is {m.stored.newbyteorder('=')} {list(m.shape)} (n, y, x), a stack of {count} "
             f"images: index takes a whole number 0..{count - 1}, the image's position along the first axis")
    if index is None:
        raise ValueError(f"{f.url}: params.index is required; {takes}")
    if isinstance(index, float) and index.is_integer():     # 3.0, as a binding that went through JSON may write it
        index = int(index)
    if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < count:
        raise ValueError(f"{f.url}: params.index {index!r} does not fit; {takes}")
    return index


def open_array(src: Source, io: IO) -> Array:
    urls = [u for url in src.urls for u in io.expand(url)]
    if len(urls) != 1:
        raise ValueError(f"an array is one image of one .npz file, but the urls name {len(urls)} files; bind each "
                         "image as its own raw or label entry")
    f = _File(io, urls[0])
    members = _members(f)
    m = _chosen(f, members, src.params.get("key"))
    if m.problem is not None:
        raise ValueError(f"{f.url}: array {m.key!r} is not read: {m.problem}; {_offers(members)}")
    if len(m.shape) not in (2, 3) or 0 in m.shape:
        raise ValueError(f"{f.url}: array {m.key!r} has shape {list(m.shape)}; {NAME} reads a 2-D (y, x) image or "
                         f"a 3-D (n, y, x) stack of images; {_offers(members)}")
    return _NpzImage(f, m, _position(f, m, src.params.get("index")))
