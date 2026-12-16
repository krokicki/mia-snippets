"""One NumPy `.npy` file holding one whole array of 2 to 4 dimensions (a `zyx` volume), from a plain URL or a zip
member, read by byte range: the header when the array is opened, then only the bytes a read covers.

A file is what `np.save` writes: a short text header (shape, dtype, C or Fortran order) and then the values,
uncompressed, in that order. The header is parsed with `numpy.lib.format` and the values are taken from the
file's bytes; nothing is unpickled, and an object array is refused. Values are returned as stored (a big-endian
file in the native byte order).

The file's axes are named by `params.axes`, or by its number of dimensions: 2-D is `yx`, 3-D is `zyx`. An `.npy`
file names no axis, so a 4-D file, or a 3-D one that is not z, y, x, needs the param; the error says what the
file holds and which strings fit it.
"""
from io import BytesIO
from itertools import permutations
from pathlib import Path
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "npy-volume-i633"
NPY = b"\x93NUMPY"
MAX_HEADER = 10000          # bytes of header text; numpy's own limit for a header it parses
# format 3.0 has the layout of 2.0 (its header is UTF-8, for field names; a dtype with fields is refused below)
HEADERS = {(1, 0): np.lib.format.read_array_header_1_0, (2, 0): np.lib.format.read_array_header_2_0,
           (3, 0): np.lib.format.read_array_header_2_0}
LETTERS = "czyx"
DEFAULT_AXES = {2: "yx", 3: "zyx"}
# Selected stretches of the file that lie closer together than this are read as one stretch. `io` reads in
# blocks of this size, so a gap shorter than it holds no block that the stretches on either side do not need.
MERGE = 1 << 20


def _fits(ndim: int) -> list[str]:
    """Every axes string an array of `ndim` dimensions can be given: letters of czyx, each once, with y and x."""
    return ["".join(p) for p in permutations(LETTERS, ndim) if "y" in p and "x" in p]


class _Npy:
    """One `.npy` file. Read by range where `io.open` can (a plain url, a stored zip member), otherwise staged
    whole with `io.fetch` (a deflated member, a server without Range)."""
    voxel_size_nm = None        # an .npy file is its values and nothing else: no calibration

    def __init__(self, io: IO, url: str, axes: str | None):
        self._io, self._url = io, url
        self._path: Path | None = None
        try:
            with self._open() as fh:
                self._header(fh)
        except NeedsFetch:
            self._path = io.fetch(url)
            with self._open() as fh:
                self._header(fh)
        self.access = "chunk" if self._path is None else "file"
        self.shape = self._stored_shape
        self.axes = self._axes(axes)
        # A Fortran-ordered file is a C-ordered one of the reversed shape: its first axis varies fastest. It is
        # read as that, and each result is transposed back.
        self._order = self.axes[::-1] if self._fortran else self.axes       # the axes in the file's byte order
        self._dims = self.shape[::-1] if self._fortran else self.shape
        # _step[k]: the bytes one index of file axis k covers
        self._step = [self._stored.itemsize * int(np.prod(self._dims[k + 1:], dtype=object))
                      for k in range(len(self._dims))]

    def _open(self) -> BinaryIO:
        return self._path.open("rb") if self._path is not None else self._io.open(self._url)

    def _header(self, fh: BinaryIO) -> None:
        url = self._url
        head = fh.read(8)
        if head[:6] != NPY:
            what = " (a zip: an .npz holds several arrays and is not read here)" if head[:2] == b"PK" else ""
            raise ValueError(f"{url} is not a .npy file: it starts {head!r}{what}")
        version = (head[6], head[7])
        if version not in HEADERS:
            raise ValueError(f"{url}: .npy format version {version[0]}.{version[1]}; {NAME} reads 1.0, 2.0 and 3.0")
        # the header's length field (2 bytes in 1.0, 4 after) and its text, read here and parsed from memory
        field = fh.read(2 if version == (1, 0) else 4)
        length = int.from_bytes(field, "little")
        if length > MAX_HEADER:
            raise ValueError(f"{url}: its .npy header says it is {length} bytes long; one of a bool, integer or "
                             f"float array is a few hundred, and more than {MAX_HEADER} is not read")
        text = fh.read(length)
        self._offset = 8 + len(field) + length
        try:
            shape, fortran, stored = HEADERS[version](BytesIO(field + text))
        except Exception as e:          # a damaged header, a dtype description numpy does not take
            raise ValueError(f"{url}: its .npy header does not parse: {type(e).__name__}: {e}") from None
        self._stored_shape = tuple(int(n) for n in shape)
        self._stored, self._fortran = np.dtype(stored), bool(fortran)
        self.dtype = self._stored.newbyteorder("=")      # values unchanged; a big-endian file is byte-swapped
        self._holds = f"{self._stored} {self._stored_shape}"
        if self._stored.hasobject:
            raise ValueError(f"{url}: an object array ({self._holds}); its values are pickled, and nothing is "
                             "unpickled here")
        if self._stored.fields is not None or self._stored.kind not in "biuf":
            raise ValueError(f"{url}: dtype {self._holds}; {NAME} reads bool, integer and float arrays")
        if not 2 <= len(self._stored_shape) <= 4 or 0 in self._stored_shape:
            raise ValueError(f"{url}: shape {self._stored_shape} ({self._stored}); {NAME} reads one non-empty "
                             "array of 2 to 4 dimensions (y and x, with z and c)")
        need = self._offset + self._stored.itemsize * int(np.prod(self._stored_shape, dtype=object))
        size = fh.seek(0, 2)
        if size < need:
            raise ValueError(f"{url}: the file is {size} bytes long, and the {self._holds} its header promises "
                             f"takes {need}: the file is cut short")

    def _axes(self, axes: str | None) -> str:
        """The array's axes: params.axes when given, else what the number of dimensions stands for."""
        n, fits = len(self.shape), _fits(len(self.shape))
        holds = f"{self._url} holds {self._holds}, {n} dimensions in the order stored"
        if axes is None:
            if n not in DEFAULT_AXES:
                raise ValueError(f"{holds}: an .npy file names no axis, and {NAME} takes 2-D as yx and 3-D as zyx "
                                 f"only. params.axes names the axes of this one, a letter per dimension: one of "
                                 f"{', '.join(fits)}")
            return DEFAULT_AXES[n]
        if not isinstance(axes, str) or axes not in fits:
            raise ValueError(f"params.axes {axes!r} does not fit: {holds}. params.axes is a letter per dimension "
                             f"out of {LETTERS}, each once, with y and x: one of {', '.join(fits)}"
                             + (f" (without the param: {DEFAULT_AXES[n]})" if n in DEFAULT_AXES else ""))
        return axes

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = [k for k in region if k not in self.axes]
        if unknown:
            raise ValueError(f"{self._url}: region names {unknown}, the array's axes are {self.axes!r}")
        sel = [region.get(a, slice(None)) for a in self._order]         # in the file's byte order
        picks: list[int | range] = []
        for k, (s, n) in enumerate(zip(sel, self._dims)):
            picks.append(range(n)[s])           # a range for a slice; for an int, IndexError when out of range
            if not isinstance(s, slice):
                sel[k] = picks[k]               # the index counted from the start, as a plain int
        if any(isinstance(p, range) and not len(p) for p in picks):     # an empty range, as numpy: nothing is read
            shape = tuple(len(p) for p in picks if isinstance(p, range))
            return np.empty(shape[::-1] if self._fortran else shape, self.dtype)
        # lo[k], hi[k]: the lowest and highest index picked along file axis k
        lo = [p if isinstance(p, int) else min(p[0], p[-1]) for p in picks]
        hi = [p if isinstance(p, int) else max(p[0], p[-1]) for p in picks]
        with self._open() as fh:
            out = self._block(fh, 0, self._offset, sel, picks, lo, hi)
        out = np.array(out, dtype=self.dtype)       # a copy in the native byte order, free of the read's buffer
        return out.T if self._fortran else out

    def _block(self, fh: BinaryIO, k: int, base: int, sel: list, picks: list, lo: list[int],
               hi: list[int]) -> np.ndarray:
        """What `sel[k:]` picks of the sub-array of file axes k and on that starts at byte `base`.

        The values one index of axis k covers lie together in the file, and of them the read needs the stretch from
        the first picked value to the last. Where the stretches of the picked indices lie close together (`MERGE`)
        they are read as one, from the first picked value of the first index to the last of the last, and cut in
        memory; where they lie far apart (one patch of each plane of a large volume), each index is read on its
        own, the same way one axis further in."""
        n = len(self._dims)
        if k == n:                      # every axis indexed by an int: one value
            fh.seek(base)
            return np.frombuffer(fh.read(self._stored.itemsize), self._stored)[0]
        pick, step = picks[k], self._step[k]
        if isinstance(pick, int):
            return self._block(fh, k + 1, base + pick * step, sel, picks, lo, hi)
        # the picked values of one index of axis k lie at [first, last) from that index's start
        first = sum(lo[j] * self._step[j] for j in range(k + 1, n))
        last = sum(hi[j] * self._step[j] for j in range(k + 1, n)) + self._stored.itemsize
        if k < n - 1 and step * abs(pick.step) - (last - first) >= MERGE:
            return np.stack([self._block(fh, k + 1, base + i * step, sel, picks, lo, hi) for i in pick])
        count = hi[k] - lo[k] + 1
        buffer = bytearray(count * step)        # indices lo..hi of axis k whole; only [first, ...last) is filled
        length = (count - 1) * step + last - first
        fh.seek(base + lo[k] * step + first)
        if fh.readinto(memoryview(buffer)[first:first + length]) != length:
            raise ValueError(f"{self._url}: the file ends before the {self._holds} its header promises is complete")
        block = np.frombuffer(buffer, self._stored).reshape((count, *self._dims[k + 1:]))
        block = block[(slice(None, None, abs(pick.step)), *sel[k + 1:])]
        return block[::-1] if pick.step < 0 else block


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one .npy file per array, got {len(src.urls)} urls; a set of 2-D files, one "
                         "per z plane, is read by npy-planes-zip-glob-krokicki-179")
    url = src.urls[0]
    if io.expand(url) != [url]:
        raise ValueError(f"{NAME} reads one .npy file per array, and {url} is a glob; name the file")
    return _Npy(io, url, src.params.get("axes"))
