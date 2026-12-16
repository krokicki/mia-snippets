"""One single-file NIfTI-1 volume (.nii.gz or .nii), a zip member or a plain URL, whose values are whole numbers,
as an integer array: zyx in the file's own voxel order.

A mask stored as float32 0.0/1.0 is presented as integers (SPEC §2), and so is an integer file. Every value a
read decodes is checked: a value that is not a whole number, or that the integer type does not hold, is an
error, never rounded or wrapped.

The 348-byte header is parsed here (no nibabel). `open_array` reads the header only. A gzip file cannot be read
by range, so the first `read` stages it whole with `io.fetch` (access `file`) and inflates it as a stream; the
inflater's state is kept every 32 MiB, so a read behind the position resumes there, not at the start of the
file. An uncompressed .nii is read by row range (access `chunk`).
"""
import math
import struct
import zlib
from bisect import bisect_right
from pathlib import Path
from typing import Any, BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

HEADER = 348
# NIfTI-1 datatype code -> numpy type; RGB (128, 2304), complex (32, 1792, 2048), binary (1) and float128 are refused
DATATYPES = {2: "u1", 4: "i2", 8: "i4", 16: "f4", 64: "f8", 256: "i1", 512: "u2", 768: "u4", 1024: "i8", 1280: "u8"}
INTEGERS = ("uint8", "int8", "uint16", "int16", "uint32", "int32", "uint64", "int64")   # params.dtype
DEFAULT = "int32"       # what a float or scaled file is presented as when the binding names no dtype
UNIT_CODES = {1: "m", 2: "mm", 3: "um"}             # xyzt_units & 7; 0 is "unknown"
UNIT_NM = {"m": 1e9, "mm": 1e6, "um": 1e3}
PIECE = 1 << 15         # compressed bytes inflated at a time (at most 34 MiB of voxels, deflate's best ratio)
MARK = 32 << 20         # inflated bytes between two kept states of the inflater


def _holding(lo: float, hi: float) -> list[str]:
    """The integer types that hold every whole number from `lo` to `hi`."""
    return [t for t in INTEGERS if np.iinfo(t).min <= lo and hi <= np.iinfo(t).max]


class _Gunzip:
    """The inflated bytes of a gzip file, by offset. A gzip stream inflates forward only, so the inflater's state
    is kept every MARK inflated bytes: a read behind the position resumes from the nearest state before it, and a
    read far ahead from the nearest one already passed."""

    def __init__(self, path: Path, name: str):
        self._fh, self._name = open(path, "rb"), name
        # (inflated offset, file offset, the inflater there; None where a gzip member starts), in offset order
        self._marks: list[tuple[int, int, Any]] = [(0, 0, None)]
        self._at, self._buf, self._z = 0, b"", None      # the buffer holds the inflated bytes from offset _at
        self._resume(0)

    def _resume(self, i: int) -> None:
        self._at, where, state = self._marks[i]
        self._fh.seek(where)
        self._z = None if state is None else state.copy()
        self._buf = b""

    def _more(self) -> bool:
        """Replace the buffer by what the next piece of the file inflates to; False at the end of the file."""
        self._at += len(self._buf)
        self._buf = b""
        data = self._fh.read(PIECE)
        if not data:
            if self._z is not None:
                raise EOFError(f"{self._name}: the gzip stream ends before its end marker (a truncated file)")
            return False
        out = []
        try:
            while data:
                if self._z is None:                     # between members: zero padding, or the next member
                    data = data.lstrip(b"\0")
                    if not data:
                        break
                    self._z = zlib.decompressobj(31)    # 31: a gzip member, its CRC and length checked at its end
                out.append(self._z.decompress(data))
                data = b""
                if self._z.eof:
                    data, self._z = self._z.unused_data, None
        except zlib.error as e:
            raise ValueError(f"{self._name}: not a valid gzip stream: {e}") from None
        self._buf = b"".join(out)
        end = self._at + len(self._buf)
        if end >= self._marks[-1][0] + MARK:            # every byte inflated so far is in the buffer or before it
            self._marks.append((end, self._fh.tell(), None if self._z is None else self._z.copy()))
        return True

    def read(self, offset: int, n: int) -> bytes:
        """`n` inflated bytes from `offset`; fewer when the stream ends first."""
        i = bisect_right(self._marks, offset, key=lambda m: m[0]) - 1
        if offset < self._at or self._marks[i][0] > self._at + len(self._buf):
            self._resume(i)
        parts = []
        while n:
            start = offset - self._at
            if start >= len(self._buf):
                if not self._more():
                    break
                continue
            piece = self._buf[start:start + n]
            parts.append(piece)
            offset, n = offset + len(piece), n - len(piece)
        return b"".join(parts)


class _Nifti:
    def __init__(self, io: IO, url: str, dtype: str | None, pixdim_unit: str | None):
        self._io, self._url = io, url
        try:
            fh, ranged = io.open(url), True
            h, self._gz = self._header(fh)
        except NeedsFetch:      # a deflated zip member, no Content-Length, or a server without Range
            fh, ranged = open(io.fetch(url), "rb"), False
            h, self._gz = self._header(fh)
        if len(h) < HEADER:
            raise ValueError(f"{url}: {len(h)} bytes, too short for a NIfTI-1 header")
        order = next((o for o in "<>" if struct.unpack_from(o + "i", h, 0)[0] == HEADER), None)
        if order is None:
            two = 540 in (struct.unpack_from("<i", h, 0)[0], struct.unpack_from(">i", h, 0)[0])
            raise ValueError(f"{url}: " + ("NIfTI-2 is not supported" if two else "not a NIfTI-1 file (sizeof_hdr)"))
        if h[344:348] != b"n+1\0":
            raise ValueError(f"{url}: magic {h[344:348]!r}, only single-file NIfTI-1 ('n+1') is read")
        dim = struct.unpack_from(order + "8h", h, 40)
        datatype, bitpix = struct.unpack_from(order + "2h", h, 70)
        pixdim = struct.unpack_from(order + "8f", h, 76)
        vox_offset, slope, inter = struct.unpack_from(order + "3f", h, 108)
        if not 2 <= dim[0] <= 7 or min(dim[1:dim[0] + 1]) < 1:
            raise ValueError(f"{url}: bad dim {dim}")
        if any(n != 1 for n in dim[4:dim[0] + 1]):
            raise ValueError(f"{url}: dim {dim} has more than x, y, z; time and vector dimensions are not read")
        if datatype not in DATATYPES:
            raise ValueError(f"{url}: unsupported datatype {datatype} (supported: {sorted(DATATYPES)})")
        self._stored = np.dtype(order + DATATYPES[datatype])
        if bitpix != self._stored.itemsize * 8:
            raise ValueError(f"{url}: bitpix {bitpix} does not fit datatype {datatype}")
        if not math.isfinite(vox_offset) or vox_offset < HEADER + 4 or vox_offset != int(vox_offset):
            raise ValueError(f"{url}: bad vox_offset {vox_offset}")
        self._data = int(vox_offset)

        nx, ny = dim[1], dim[2]         # NIfTI stores x fastest: the file is a C-order (z, y, x) block
        self._ny, self._nx = ny, nx
        self.axes = "zyx" if dim[0] >= 3 else "yx"
        self.shape: tuple[int, ...] = (dim[3], ny, nx) if dim[0] >= 3 else (ny, nx)

        # scl_slope 0 (or not finite) means "no scaling" in the standard; 1, 0 is the identity
        self._scale: tuple[float, float] | None = None
        if math.isfinite(slope) and slope != 0 and (slope, inter) != (1.0, 0.0):
            if not math.isfinite(inter):
                raise ValueError(f"{url}: scl_inter {inter} with scl_slope {slope}")
            self._scale = (slope, inter)
        as_stored = self._scale is None and self._stored.kind in "iu"     # integers already: nothing to present
        self._named = dtype is not None
        self.dtype = np.dtype(dtype or (self._stored.newbyteorder("=") if as_stored else DEFAULT))

        unit = UNIT_CODES.get(h[123] & 7)
        if pixdim_unit is not None and unit not in (None, pixdim_unit):
            raise ValueError(f"{url}: params.pixdim_unit {pixdim_unit!r}, but the header's xyzt_units says {unit!r}")
        unit = unit or pixdim_unit
        zooms = dict(zip("xyz", pixdim[1:4]))
        self.voxel_size_nm: dict[str, float] | None = None
        if unit is not None and all(math.isfinite(zooms[a]) and zooms[a] > 0 for a in self.axes):
            # pixdim is float32: its shortest decimal (0.05, not 0.05000000074505806) times the unit
            self.voxel_size_nm = {a: float(str(np.float32(zooms[a]))) * UNIT_NM[unit] for a in self.axes}

        self._fh: BinaryIO | None = None
        self._inflated: _Gunzip | None = None
        self._plane: tuple[int, np.ndarray] | None = None     # gzip: the last plane inflated, as presented
        if self._gz:
            fh.close()
            self.access = "file"
        else:
            end = self._data + math.prod(self.shape) * self._stored.itemsize
            if fh.seek(0, 2) < end:
                raise ValueError(f"{url}: file too short: {fh.tell()} bytes, header says data ends at {end}")
            self._fh = fh
            self.access = "chunk" if ranged else "file"

    @staticmethod
    def _header(fh: BinaryIO) -> tuple[bytes, bool]:
        """The first 348 bytes of the NIfTI stream, and whether the file is gzip (its content says, not its name)."""
        first = fh.read(HEADER)
        if first[:2] != b"\x1f\x8b":
            return first, False
        z, h, data = zlib.decompressobj(31), b"", first
        while data and len(h) < HEADER and not z.eof:
            h += z.decompress(data, HEADER - len(h))
            data = z.unconsumed_tail or fh.read(1 << 16)
        return h, True

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if "z" not in self.axes:
            return self._yx(0, y, x)
        nz, z = self.shape[0], region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._yx(range(nz)[z], y, x)             # IndexError when out of range, like numpy
        planes = [self._yx(k, y, x) for k in range(nz)[z]]
        return np.stack(planes) if planes else np.empty((0, self._ny, self._nx), self.dtype)[:, y, x]

    def _yx(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        ny, nx = self._ny, self._nx
        if self._gz:        # the stream runs through the whole plane: keep it, the next patch is often on it
            if self._plane is None or self._plane[0] != k:
                self._plane = (k, self._present(self._block(k * ny, ny), k, 0))
            return np.array(self._plane[1][y, x])
        rows = range(ny)[y] if isinstance(y, slice) else range(range(ny)[y], range(ny)[y] + 1)
        if len(rows) == 0:
            return np.empty((ny, nx), self.dtype)[y, x]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        block = self._present(self._block(k * ny + lo, hi - lo), k, lo)     # rows lo..hi of plane k: one range
        if not isinstance(y, slice):
            return np.array(block[0, x])
        return np.array((block if rows.step == 1 else block[np.asarray(rows) - lo])[:, x])

    def _block(self, first_row: int, n_rows: int) -> np.ndarray:
        """`n_rows` whole rows from row `first_row` of the volume (rows counted through all planes), as stored."""
        row = self._nx * self._stored.itemsize
        offset, n = self._data + first_row * row, n_rows * row
        if self._gz:
            if self._inflated is None:
                self._inflated = _Gunzip(self._io.fetch(self._url), self._url)
            buf = self._inflated.read(offset, n)
        else:
            assert self._fh is not None
            self._fh.seek(offset)
            buf = self._fh.read(n)
        if len(buf) != n:
            raise ValueError(f"{self._url}: file ends inside the voxel data")
        return np.frombuffer(buf, self._stored).reshape(n_rows, self._nx)

    def _present(self, block: np.ndarray, k: int, first_row: int) -> np.ndarray:
        """Stored rows as the values the header gives them, in the integer type presented. A value that is not a
        whole number, or that the type does not hold, is an error: nothing is rounded, clipped or wrapped."""
        if self._scale is None and block.dtype.newbyteorder("=") == self.dtype:
            return block.astype(self.dtype)                 # native byte order, a copy the caller may keep
        if self._scale is None:
            values = block
        else:       # the value the NIfTI standard defines, in float64 as nibabel computes it
            values = block.astype(np.float64) * self._scale[0] + self._scale[1]
        where = f"{self._url}: plane {k}, rows {first_row}..{first_row + len(block) - 1}" if "z" in self.axes \
            else f"{self._url}: rows {first_row}..{first_row + len(block) - 1}"
        if values.dtype.kind == "f":
            whole = values == np.trunc(values)              # false for NaN
            if not whole.all():
                odd = values[~whole]
                raise ValueError(
                    f"{where}: {odd.size} of {values.size} values are not whole numbers (the first is "
                    f"{odd.flat[0].item()!r}); this snippet presents a volume as integers only when every value "
                    f"is one, and does not round. A snippet that returns the floats (nifti-http) reads this file")
        lo, hi = values.min().item(), values.max().item()
        if not np.iinfo(self.dtype).min <= lo <= hi <= np.iinfo(self.dtype).max:
            fit = _holding(lo, hi)
            raise ValueError(
                f"{where}: values {lo!r}..{hi!r} do not fit "
                f"{'params.dtype' if self._named else 'the default type'} {self.dtype.name}; "
                + (f"params.dtype can be one of {fit} for these values (of {list(INTEGERS)})" if fit
                   else f"none of {list(INTEGERS)} holds them"))
        return values.astype(self.dtype)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"nifti-whole-values-i648 reads one file, got {len(src.urls)} urls")
    dtype, unit = src.params.get("dtype"), src.params.get("pixdim_unit")
    if dtype is not None and dtype not in INTEGERS:
        raise ValueError(f"params.dtype must be one of {list(INTEGERS)}, got {dtype!r}")
    if unit is not None and unit not in UNIT_NM:
        raise ValueError(f"params.pixdim_unit must be one of {sorted(UNIT_NM)}, got {unit!r}")
    return _Nifti(io, src.urls[0], dtype, unit)
