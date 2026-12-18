"""One patch of a stack of patches that one NumPy array holds: an array of an `.npz` archive (chosen by `key`), or
a bare `.npy` file, with an axis that counts independent patches (`(patch, z, y, x)`, `(patch, y, x, z)`, ...).
The array is the patch at `index` along that axis, as a `zyx` volume (or `yx`, `czyx`).

An `.npz` is a zip that holds one `<key>.npy` member per array, and an `.npy` is a short text header (shape, dtype,
C or Fortran order) followed by the values in that order. The zip's directory is read with `zipfile`, the header
with `numpy.lib.format`, and the values are taken from the file's bytes. Nothing is unpickled.

`open_array` reads the zip's directory and the chosen array's header. `read` takes, by range, the bytes its region
covers of an array `np.savez` stored: a patch of a 23 GB file costs the patch's bytes, or less. What
`np.savez_compressed` deflated has no way to a patch but through what precedes it: the first read inflates the
array up to the patch and keeps the patch.

An `.npy` header names no axis. `axes` names the stored ones, `p` being the patch axis; without it a 4-D array is
`pzyx` and a 3-D one `pyx`. The array handed on has the other axes in the order c, z, y, x, whatever order the
file keeps them in.
"""
import struct
import zipfile
from pathlib import Path
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "npz-patch-volume-i878"
ZIP = (b"PK\x03\x04", b"PK\x05\x06")     # a zip's first bytes: a local file header, or the end record of an empty one
NPY = b"\x93NUMPY"
SUFFIX = ".npy"
# format 3.0 has the layout of 2.0 (its header is UTF-8, for field names; a dtype with fields is refused below)
HEADERS = {(1, 0): np.lib.format.read_array_header_1_0, (2, 0): np.lib.format.read_array_header_2_0,
           (3, 0): np.lib.format.read_array_header_2_0}
LOCAL_HEADER = 30                        # bytes of a zip local file header before its name and extra field
LISTED = 40                              # arrays named in an error
PIECE = 1 << 22                          # bytes inflated at a time on the way to a patch
# Selected stretches of the file that lie closer together than this are read as one stretch. `io` reads in
# blocks of this size, so a gap shorter than it holds no block that the stretches on either side do not need.
MERGE = 1 << 20
PATCH = "p"                              # the letter of the patch axis in params.axes
CANON = "czyx"                           # the order the array's axes are handed on in
DEFAULT_AXES = {3: "pyx", 4: "pzyx"}
EXAMPLES = {3: "pyx, yxp", 4: "pzyx, pyxz, pcyx, pyxc, zyxp", 5: "pczyx, pzcyx, pzyxc, zyxcp"}


class _File:
    """The `.npz` or `.npy` file: read by range where `io.open` can (a plain URL, a stored zip member), otherwise
    staged whole with `io.fetch` (a deflated zip member)."""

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


class _Entry:
    """One array of the file: what its `.npy` header says, and where its values are."""

    def __init__(self, key: str, info: zipfile.ZipInfo | None) -> None:
        self.key, self.info = key, info          # info: the array's member of an .npz; None for a bare .npy
        self.shape: tuple[int, ...] = ()
        self.stored: np.dtype | None = None      # the dtype as the file holds it, byte order included
        self.fortran = False
        self.offset = 0                          # of the values, from the start of the .npy's (inflated) bytes
        self.position: int | None = None         # of the .npy's first byte in the file, when it lies there as it is
        self.problem: str | None = None          # why the array cannot be read, when it cannot

    def header(self, stream: BinaryIO, length: int) -> None:
        """Read the `.npy` header that `stream` stands at; `length` is the bytes of the `.npy` from there on."""
        try:
            start = stream.tell()
            version = np.lib.format.read_magic(stream)
            if version not in HEADERS:
                raise ValueError(f".npy format version {version[0]}.{version[1]}; 1.0, 2.0 and 3.0 are read")
            shape, fortran, stored = HEADERS[version](stream)
            self.offset = stream.tell() - start
        except Exception as e:      # not a .npy inside, an encrypted member, a header numpy refuses
            self.problem = f"unreadable: {type(e).__name__}: {e}"
            return
        self.shape, self.fortran, self.stored = tuple(int(n) for n in shape), bool(fortran), np.dtype(stored)
        need = self.stored.itemsize * int(np.prod(self.shape, dtype=object))
        if self.stored.hasobject or self.stored.fields is not None or self.stored.kind not in "biuf":
            self.problem = (f"dtype {self.stored}: only bool, integer and float arrays are read (an object array "
                            "would need pickle, which is never used)")
        elif length - self.offset < need or (self.info is not None and length - self.offset != need):
            self.problem = (f"{length - self.offset} bytes of values, and its header's shape {list(self.shape)} "
                            f"of {self.stored} takes {need}")

    def describe(self) -> str:
        if self.stored is None:
            return f"{self.key} ({self.problem})"
        return f"{self.key} ({self.stored.newbyteorder('=')} {list(self.shape)})"


def _member(fh: BinaryIO, z: zipfile.ZipFile, info: zipfile.ZipInfo) -> _Entry:
    """The array that member `info` of the `.npz` holds."""
    m = _Entry(info.filename[:-len(SUFFIX)], info)
    try:
        with z.open(info) as stream:
            m.header(stream, info.file_size)
    except Exception as e:          # a damaged or encrypted member, a compression zipfile does not know
        m.problem = f"unreadable: {type(e).__name__}: {e}"
    if m.problem is None and info.compress_type == zipfile.ZIP_STORED:
        fh.seek(info.header_offset)
        local = fh.read(LOCAL_HEADER)
        if len(local) != LOCAL_HEADER or local[:4] != ZIP[0]:
            m.problem = "its local file header in the .npz is damaged"
        else:
            name, extra = struct.unpack("<HH", local[26:30])
            m.position = info.header_offset + LOCAL_HEADER + name + extra
    return m


def _find(f: _File, key: object) -> _Entry:
    """The array the binding names: `key` of an `.npz` (without a key, its only array), or the one array a bare
    `.npy` is. It is one this snippet reads, or the error says what the file holds."""
    with f.open() as fh:
        if f.head[:6] == NPY:
            m = _Entry(f.url.rsplit("/", 1)[-1], None)
            size = fh.seek(0, 2)
            fh.seek(0)
            m.header(fh, size)
            m.position = 0
            if key is not None:
                raise ValueError(f"{f.url}: params.key {key!r} does not fit: the file is a bare .npy, which is one "
                                 f"array without a name, {m.describe()}. Leave key out")
            return _fitting(f, m, f"the file is a bare .npy, one array: {m.describe()}")
        if f.head[:4] not in ZIP:
            raise ValueError(f"{f.url}: neither an .npz archive (a zip of .npy members) nor an .npy file: it "
                             f"starts {f.head!r}")
        try:
            z = zipfile.ZipFile(fh)
        except zipfile.BadZipFile as e:
            raise ValueError(f"{f.url}: not an .npz archive, its zip directory cannot be read: {e}") from None
        with z:
            infos = [i for i in z.infolist() if i.filename.endswith(SUFFIX) and not i.is_dir()]
            names = {i.filename[:-len(SUFFIX)]: i for i in infos}

            def offers() -> str:
                """The arrays a binding can name as `key`, each with its dtype and stored shape."""
                rows = [_member(fh, z, i).describe() for i in infos[:LISTED]]
                more = f" and {len(infos) - LISTED} more" if len(infos) > LISTED else ""
                return f"arrays of the .npz (dtype, stored shape): {', '.join(rows) or 'none'}{more}"

            if key is None:
                if len(infos) != 1:
                    raise ValueError(f"{f.url}: params.key is required, the name of the array to read, since the "
                                     f".npz holds {len(infos)}; {offers()}")
                info = infos[0]
            elif not isinstance(key, str) or not key:
                raise ValueError(f"{f.url}: params.key {key!r} is not an array's name; {offers()}")
            else:       # numpy takes 'w.npy' for 'w' too
                info = names.get(key) or (names.get(key[:-len(SUFFIX)]) if key.endswith(SUFFIX) else None)
                if info is None:
                    raise ValueError(f"{f.url}: no array {key!r} in the .npz; {offers()}")
            m = _member(fh, z, info)
            if m.problem is not None:
                raise ValueError(f"{f.url}: array {m.key!r} is not read: {m.problem}; {offers()}")
            return _fitting(f, m, offers())


def _fitting(f: _File, m: _Entry, offers: str) -> _Entry:
    """`m`, when it can be a stack of patches: 3 to 5 dimensions, none of them empty."""
    if m.problem is not None:
        raise ValueError(f"{f.url}: the array is not read: {m.problem}")
    if not 3 <= len(m.shape) <= 5 or 0 in m.shape:
        raise ValueError(f"{f.url}: array {m.key!r} has shape {list(m.shape)}; {NAME} reads one patch of a "
                         "non-empty array of 3 to 5 dimensions: an axis of patches, y and x, and z and c where "
                         f"it has them. An array that is one image or one volume is not a stack of patches; "
                         f"{offers}")
    return m


def _axes(f: _File, m: _Entry, axes: object) -> str:
    """The stored axes of the array, a letter per dimension: params.axes, or what the number of dimensions stands
    for."""
    n = len(m.shape)
    holds = (f"array {m.key!r} is {m.stored.newbyteorder('=')} {list(m.shape)}, {n} dimensions in the order "
             "stored")
    rule = (f"params.axes names them, a letter per dimension, each letter once: {PATCH} for the axis of patches "
            f"that params.index counts along, y, x, and z or c for the others (e.g. {EXAMPLES[n]})")
    if axes is None:
        if n not in DEFAULT_AXES:
            raise ValueError(f"{f.url}: params.axes is required; {holds}, an .npy file names no axis, and {NAME} "
                             f"takes 3-D as {DEFAULT_AXES[3]} and 4-D as {DEFAULT_AXES[4]} only. {rule}")
        return DEFAULT_AXES[n]
    letters = PATCH + CANON
    if (not isinstance(axes, str) or len(axes) != n or len(set(axes)) != n or not set(axes) <= set(letters)
            or not {PATCH, "y", "x"} <= set(axes)):
        default = f" Without the param: {DEFAULT_AXES[n]}." if n in DEFAULT_AXES else ""
        raise ValueError(f"{f.url}: params.axes {axes!r} does not fit; {holds}. {rule}.{default}")
    return axes


def _index(f: _File, m: _Entry, axes: str, index: object) -> int:
    """params.index as a position along the patch axis."""
    count = m.shape[axes.index(PATCH)]
    takes = (f"array {m.key!r} is {m.stored.newbyteorder('=')} {list(m.shape)} stored as {axes}, {count} patches "
             f"along {PATCH}: index takes a whole number 0..{count - 1}, the patch's position along that axis")
    if index is None:
        raise ValueError(f"{f.url}: params.index is required; {takes}")
    if isinstance(index, float) and index.is_integer():     # 3.0, as a binding that went through JSON may write it
        index = int(index)
    if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < count:
        raise ValueError(f"{f.url}: params.index {index!r} does not fit; {takes}")
    return index


def _fill(stream: BinaryIO, view: memoryview) -> bool:
    """Fill `view` from `stream`, whose reads may return less than they are asked for; False when it ends first."""
    got = 0
    while got < len(view):
        n = stream.readinto(view[got:])
        if not n:
            return False
        got += n
    return True


def _skip(stream: BinaryIO, length: int) -> bool:
    """Read `length` bytes of `stream` and drop them; False when it ends first."""
    while length:
        n = len(stream.read(min(length, PIECE)))
        if not n:
            return False
        length -= n
    return True


class _Patch:
    """The patch at `index` along the patch axis of array `m`: the array's other axes, in the order c, z, y, x."""
    voxel_size_nm = None        # .npy and .npz are their values and nothing else: no calibration

    def __init__(self, f: _File, m: _Entry, axes: str, index: int) -> None:
        self._f, self._m, self._at = f, m, index
        # A Fortran-ordered array is a C-ordered one of the reversed shape: its first axis varies fastest. It is
        # read as that.
        self._order = axes[::-1] if m.fortran else axes             # the stored axes in the file's byte order
        self._dims = m.shape[::-1] if m.fortran else m.shape
        size = dict(zip(self._order, self._dims))
        self.axes = "".join(a for a in CANON if a in size)
        self.shape = tuple(size[a] for a in self.axes)
        self.dtype = m.stored.newbyteorder("=")     # values unchanged; a big-endian file is byte-swapped
        # _step[k]: the bytes one index of file axis k covers
        self._step = [m.stored.itemsize * int(np.prod(self._dims[k + 1:], dtype=object))
                      for k in range(len(self._dims))]
        self._held: np.ndarray | None = None        # the patch of a deflated array, inflated once
        # by range, the bytes a region covers; a deflated array costs the way to its patch once, like a staged
        # file its fetch
        self.access = "chunk" if m.position is not None and not f.staged else "file"

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = [k for k in region if k not in self.axes]
        if unknown:
            raise ValueError(f"{self._f.url}: region names {unknown}, the array's axes are {self.axes!r}")
        # in the file's byte order: the patch's index on its axis, the region on the others
        sel = [self._at if a == PATCH else region.get(a, slice(None)) for a in self._order]
        picks: list[int | range] = []
        for k, (s, n) in enumerate(zip(sel, self._dims)):
            picks.append(range(n)[s])           # a range for a slice; for an int, IndexError when out of range
            if not isinstance(s, slice):
                sel[k] = picks[k]               # the index counted from the start, as a plain int
        kept = [a for a, p in zip(self._order, picks) if isinstance(p, range)]      # the axes of what is read
        canon = [kept.index(a) for a in CANON if a in kept]
        if any(isinstance(p, range) and not len(p) for p in picks):     # an empty range, as numpy: nothing is read
            shape = [len(p) for p in picks if isinstance(p, range)]
            return np.empty([shape[i] for i in canon], self.dtype)
        if self._m.position is None:
            if self._held is None:
                self._held = self._inflated()
            out = self._held[tuple(s for a, s in zip(self._order, sel) if a != PATCH)]
        else:
            # lo[k], hi[k]: the lowest and highest index picked along file axis k
            lo = [p if isinstance(p, int) else min(p[0], p[-1]) for p in picks]
            hi = [p if isinstance(p, int) else max(p[0], p[-1]) for p in picks]
            with self._f.open() as fh:
                out = self._block(fh, 0, self._m.position + self._m.offset, sel, picks, lo, hi)
        # a copy in the native byte order and the order c, z, y, x, free of the read's buffer
        return np.array(np.asarray(out).transpose(canon), dtype=self.dtype, order="C")

    def _block(self, fh: BinaryIO, k: int, base: int, sel: list, picks: list, lo: list[int],
               hi: list[int]) -> np.ndarray:
        """What `sel[k:]` picks of the sub-array of file axes k and on that starts at byte `base`.

        The values one index of axis k covers lie together in the file, and of them the read needs the stretch from
        the first picked value to the last. Where the stretches of the picked indices lie close together (`MERGE`)
        they are read as one, from the first picked value of the first index to the last of the last, and cut in
        memory; where they lie far apart (one patch under each index of an axis stored before the patch axis),
        each index is read on its own, the same way one axis further in."""
        n = len(self._dims)
        stored = self._m.stored
        if k == n:                      # every axis indexed by an int: one value
            value = bytearray(stored.itemsize)
            fh.seek(base)
            if not _fill(fh, memoryview(value)):
                raise self._short()
            return np.frombuffer(value, stored)[0]
        pick, step = picks[k], self._step[k]
        if isinstance(pick, int):
            return self._block(fh, k + 1, base + pick * step, sel, picks, lo, hi)
        # the picked values of one index of axis k lie at [first, last) from that index's start
        first = sum(lo[j] * self._step[j] for j in range(k + 1, n))
        last = sum(hi[j] * self._step[j] for j in range(k + 1, n)) + stored.itemsize
        if k < n - 1 and step * abs(pick.step) - (last - first) >= MERGE:
            return np.stack([self._block(fh, k + 1, base + i * step, sel, picks, lo, hi) for i in pick])
        count = hi[k] - lo[k] + 1
        buffer = bytearray(count * step)        # indices lo..hi of axis k whole; only [first, ...last) is filled
        length = (count - 1) * step + last - first
        fh.seek(base + lo[k] * step + first)
        if not _fill(fh, memoryview(buffer)[first:first + length]):
            raise self._short()
        block = np.frombuffer(buffer, stored).reshape((count, *self._dims[k + 1:]))
        block = block[(slice(None, None, abs(pick.step)), *sel[k + 1:])]
        return block[::-1] if pick.step < 0 else block

    def _inflated(self) -> np.ndarray:
        """The whole patch of a deflated array, its axes in the file's byte order. Under each index of the axes
        stored before the patch axis the patch is one run of bytes; the stream is inflated from the array's start
        to the last run, the runs kept and the rest dropped."""
        m, k = self._m, self._order.index(PATCH)
        run = self._step[k]
        runs = int(np.prod(self._dims[:k], dtype=object))
        held = bytearray(runs * run)
        view = memoryview(held)
        try:
            with self._f.open() as fh, zipfile.ZipFile(fh) as z, z.open(m.info) as stream:
                whole = _skip(stream, m.offset + self._at * run)
                for i in range(runs):
                    whole = (whole and (not i or _skip(stream, (self._dims[k] - 1) * run))
                             and _fill(stream, view[i * run:(i + 1) * run]))
        except Exception as e:      # a damaged deflate stream
            raise ValueError(f"{self._f.url}: array {m.key!r} does not inflate: {type(e).__name__}: {e}") from None
        if not whole:
            raise self._short()
        return np.frombuffer(held, m.stored).reshape([n for a, n in zip(self._order, self._dims) if a != PATCH])

    def _short(self) -> ValueError:
        m = self._m
        return ValueError(f"{self._f.url}: array {m.key!r} ends before its header's shape {list(m.shape)} of "
                          f"{m.stored} is complete")


def open_array(src: Source, io: IO) -> Array:
    urls = [u for url in src.urls for u in io.expand(url)]
    if len(urls) != 1:
        raise ValueError(f"{NAME} reads one patch of one .npz or .npy file per array, but the urls name "
                         f"{len(urls)} files; bind each patch as its own entry")
    f = _File(io, urls[0])
    m = _find(f, src.params.get("key"))
    axes = _axes(f, m, src.params.get("axes"))
    return _Patch(f, m, axes, _index(f, m, axes, src.params.get("index")))
