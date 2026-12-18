"""Annotated patches kept as two NumPy `.npy` files, placed where they were cut from: a `(n, h, w)` array of n
patches of one size, and a `(3, n)` array that gives for each patch the row and column of its first pixel and the
plane it lies on, counted from 0. The array is a `zyx` uint8 label volume of the size `params.shape` names (the
raw volume's), 0 wherever no patch lies.

Every pixel of a patch is annotation, the stored 0 included (in the files this was written for, 0 is pore and 1 is
solid), and 0 is also what a label volume holds where nothing was annotated. So a patch pixel is presented as its
stored value + 1: stored 0 is label id 1, stored 1 is label id 2, and 0 is left for the voxels outside the patches.

The `.npy` headers are parsed with `numpy.lib.format` and the values are taken from the files' bytes; nothing is
unpickled. Opening reads the two headers and the `(3, n)` array; a patch's values are read when a region meets it.
"""
from io import BytesIO
from pathlib import Path
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "npy-patches-at-regions-i915"
NPY = b"\x93NUMPY"
MAX_HEADER = 10000          # bytes of header text; numpy's own limit for a header it parses
# format 3.0 has the layout of 2.0 (its header is UTF-8, for field names; a dtype with fields is refused below)
HEADERS = {(1, 0): np.lib.format.read_array_header_1_0, (2, 0): np.lib.format.read_array_header_2_0,
           (3, 0): np.lib.format.read_array_header_2_0}
MAX_INDEX = 1 << 24         # values of the largest (3, n) array read at open; this one holds 300
AXES = "zyx"
ROWS = ("first row (y)", "first column (x)", "plane (z)")       # what rows 0, 1, 2 of the (3, n) array give
TOP = 254                   # the largest stored value: it is presented as 255, the last id a uint8 holds


class _Npy:
    """One `.npy` file: its header, and its values in the order stored. Read by range where `io.open` can (a plain
    url, a stored zip member), otherwise staged whole with `io.fetch` (a deflated member, a server without Range)."""

    def __init__(self, io: IO, url: str):
        self._io, self.url = io, url
        self._path: Path | None = None
        try:
            with self._open() as fh:
                self._header(fh)
        except NeedsFetch:
            self._path = io.fetch(url)
            with self._open() as fh:
                self._header(fh)
        self.ranged = self._path is None

    def _open(self) -> BinaryIO:
        return self._path.open("rb") if self._path is not None else self._io.open(self.url)

    def _header(self, fh: BinaryIO) -> None:
        url = self.url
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
        self.shape = tuple(int(n) for n in shape)
        self.stored, self.fortran = np.dtype(stored), bool(fortran)
        self.holds = f"{self.stored} {list(self.shape)}"
        if self.stored.hasobject:
            raise ValueError(f"{url}: an object array ({self.holds}); its values are pickled, and nothing is "
                             "unpickled here")
        if self.stored.fields is not None or self.stored.kind not in "biuf":
            raise ValueError(f"{url}: dtype {self.holds}; {NAME} reads bool, integer and float arrays")
        self.count = int(np.prod(self.shape, dtype=object))
        need = self._offset + self.stored.itemsize * self.count
        size = fh.seek(0, 2)
        if size < need:
            raise ValueError(f"{url}: the file is {size} bytes long, and the {self.holds} its header promises "
                             f"takes {need}: the file is cut short")

    def values(self, first: int, count: int) -> np.ndarray:
        """`count` values from the `first` on, in the order the file stores them, in the native byte order."""
        length = count * self.stored.itemsize
        with self._open() as fh:
            fh.seek(self._offset + first * self.stored.itemsize)
            data = fh.read(length)
        if len(data) != length:
            raise ValueError(f"{self.url}: the file ends before the {self.holds} its header promises is complete")
        return np.frombuffer(data, self.stored).astype(self.stored.newbyteorder("="))

    def whole(self) -> np.ndarray:
        """The array, in the shape its header states (a Fortran-ordered file is stored first axis fastest)."""
        return self.values(0, self.count).reshape(self.shape, order="F" if self.fortran else "C")


def _whole_numbers(values: np.ndarray) -> bool:
    return values.dtype.kind in "biu" or bool(np.all(np.isfinite(values)) and np.all(values == np.floor(values)))


class _PatchVolume:
    """The patches of `patches` (n, h, w) on the zyx grid `shape`, patch k with its first pixel at row
    `index[0, k]`, column `index[1, k]` of plane `index[2, k]`."""
    axes = AXES
    dtype = np.dtype(np.uint8)
    voxel_size_nm = None        # an .npy file is its values and nothing else: no calibration

    def __init__(self, patches: _Npy, index: np.ndarray, shape: tuple[int, int, int]):
        self._patches, self.shape = patches, shape
        self._n, self._h, self._w = patches.shape
        self._corner = [(int(index[0, k]), int(index[1, k])) for k in range(self._n)]      # (y, x) of patch k
        self._on: dict[int, list[int]] = {}                 # plane -> its patches, in the file's order
        for k in range(self._n):
            self._on.setdefault(int(index[2, k]), []).append(k)
        self._ids: dict[int, np.ndarray] = {}               # patch -> its label ids, once read
        self._all: np.ndarray | None = None                 # a Fortran-ordered file, whole
        # A read costs the patches its region meets, each one stretch of the file, so a plane is the unit by
        # range; a file that had to be staged is local whole. Never `chunk`: every plane is cheap to give whole,
        # and the harness looks for the annotated patches on the whole plane of a label that is not chunked.
        self.access = "plane" if patches.ranged else "file"

    def _patch(self, k: int) -> np.ndarray:
        """The label ids of patch k: its stored values + 1."""
        if k in self._ids:
            return self._ids[k]
        p = self._patches
        if p.fortran:               # stored first axis fastest: one patch lies through the whole file
            if self._all is None:
                self._all = p.whole()
            stored = self._all[k]
        else:
            stored = p.values(k * self._h * self._w, self._h * self._w).reshape(self._h, self._w)
        if not _whole_numbers(stored) or stored.min() < 0 or stored.max() > TOP:
            some = ", ".join(repr(v) for v in np.unique(stored)[:8].tolist())
            low, high = stored.min().item(), stored.max().item()
            raise ValueError(f"{p.url}: patch {k} holds values that are not whole numbers 0..{TOP} (min {low!r}, "
                             f"max {high!r}; its values start {some}). {NAME} reads patches of class values "
                             "(0, 1, ...) and presents the stored value v as label id v + 1, in uint8; an image "
                             "or a probability map is not a label")
        self._ids[k] = stored.astype(np.uint8) + np.uint8(1)
        return self._ids[k]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = [k for k in region if k not in AXES]
        if unknown:
            raise ValueError(f"{self._patches.url}: region names {unknown}, the array's axes are {AXES!r}")
        picks, keep = [], []
        for a, n in zip(AXES, self.shape):
            s = region.get(a, slice(None))
            if isinstance(s, slice):
                picks.append(np.arange(n)[s])
                keep.append(slice(None))
            else:
                picks.append(np.array([range(n)[s]]))       # an index, as numpy takes it; IndexError out of range
                keep.append(0)
        zs, ys, xs = picks
        out = np.zeros((len(zs), len(ys), len(xs)), self.dtype)
        if len(ys) and len(xs):
            for i, z in enumerate(zs.tolist()):
                for k in self._on.get(z, ()):           # where patches overlap, the later one in the file is on top
                    y0, x0 = self._corner[k]
                    iy = np.flatnonzero((ys >= y0) & (ys < y0 + self._h))
                    ix = np.flatnonzero((xs >= x0) & (xs < x0 + self._w))
                    if len(iy) and len(ix):
                        out[i][np.ix_(iy, ix)] = self._patch(k)[np.ix_(ys[iy] - y0, xs[ix] - x0)]
        return out[tuple(keep)]


def _grid(shape: object, needs: list[int], said: str) -> tuple[int, int, int]:
    """params.shape as (z, y, x); `needs` is the smallest volume that holds every patch."""
    if shape is None:
        raise ValueError(
            f"params.shape is required: [z, y, x], the size of the volume the patches were cut from, which is the "
            f"shape of the raw array this label pairs with (`harness smoke` reports it under shapes.raw, and in "
            f"its error when a label does not match its raw). Neither file states it. {said}, so the volume is "
            f"at least {needs}")
    ok = (isinstance(shape, (list, tuple)) and len(shape) == 3
          and all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in shape))
    if not ok:
        raise ValueError(f"params.shape {shape!r} does not fit: it is three whole numbers [z, y, x], the size of "
                         f"the volume the patches were cut from (the raw array's shape). {said}, so the volume is "
                         f"at least {needs}")
    return (int(shape[0]), int(shape[1]), int(shape[2]))


def open_array(src: Source, io: IO) -> Array:
    files = [f for url in src.urls for f in io.expand(url)]
    if len(files) != 2:
        raise ValueError(f"{NAME} reads two .npy files per array, the (n, h, w) patches and the (3, n) array that "
                         f"places them; the urls stand for {len(files)} files: {', '.join(files[:6])}"
                         + (" ..." if len(files) > 6 else ""))
    npys = [_Npy(io, f) for f in files]
    told = "; ".join(f"{a.url} holds {a.holds}" for a in npys)
    stacks, tables = [a for a in npys if len(a.shape) == 3], [a for a in npys if len(a.shape) == 2]
    if len(stacks) != 1 or len(tables) != 1:
        raise ValueError(f"{NAME} reads one 3-D .npy of patches (n, h, w) and one 2-D .npy (3, n) that places "
                         f"them, in either order; {told}")
    patches, table = stacks[0], tables[0]
    n, h, w = patches.shape
    if 0 in patches.shape:
        raise ValueError(f"{patches.url}: an empty array ({patches.holds}); there is no patch to place")
    if table.shape != (3, n):
        raise ValueError(f"{table.url} holds {table.holds}, and {patches.url} holds {n} patches "
                         f"({patches.holds}): the array that places them is (3, {n}), one column per patch, "
                         f"row 0 its {ROWS[0]}, row 1 its {ROWS[1]}, row 2 its {ROWS[2]}, counted from 0")
    if table.count > MAX_INDEX:
        raise ValueError(f"{table.url}: {table.holds} is {table.count} values; more than {MAX_INDEX} are not "
                         "read at open")
    index = table.whole()
    if not _whole_numbers(index) or index.min() < 0:
        low, high = index.min().item(), index.max().item()
        raise ValueError(f"{table.url}: {table.holds} with values from {low!r} to {high!r}; the array that places "
                         f"the patches holds whole numbers from 0: row 0 the {ROWS[0]}, row 1 the {ROWS[1]}, "
                         f"row 2 the {ROWS[2]} of each patch")
    index = index.astype(np.int64)
    reach = [int(index[2].max()), int(index[0].max()) + h - 1, int(index[1].max()) + w - 1]       # z, y, x
    needs = [r + 1 for r in reach]
    said = (f"The {n} patches of {h} x {w} ({patches.stored}) of {patches.url} lie on planes "
            f"{int(index[2].min())}..{reach[0]}, rows {int(index[0].min())}..{reach[1]} and columns "
            f"{int(index[1].min())}..{reach[2]} by {table.url}")
    shape = _grid(src.params.get("shape"), needs, said)
    if any(r >= s for r, s in zip(reach, shape)):
        raise ValueError(f"params.shape {list(shape)} does not hold the patches. {said}, so the volume is at "
                         f"least {needs}: shape is the raw array's [z, y, x], and row 0 of the (3, n) array is "
                         f"the {ROWS[0]}, row 1 the {ROWS[1]}, row 2 the {ROWS[2]}")
    return _PatchVolume(patches, index, shape)
