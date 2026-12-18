"""The annotated box of a NIfTI-1 label volume and of its image, where one label value marks voxels that nobody
annotated (an "ignore" value, 2 in the MemBrain-seg patches) and frames every volume.

The label file is read whole at open and measured: the box is the smallest one that holds every voxel whose value
is not the ignore value, so that outside it the file holds nothing else. The label array is that box of the label
file, as integers, with the ignore value that remains inside it read as 0. The image array (`label_url` names its
label file) is the same box of the image file, so both arrays have one shape and one grid.

Files are single-file NIfTI-1, .nii.gz or .nii, zip members or plain URLs; zyx in the file's own voxel order. The
348-byte header is parsed here (no nibabel). A gzip file is staged whole with `io.fetch` and inflated as a stream
that resumes from kept states (access `file`); an uncompressed .nii is read by row range (access `chunk`).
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

NAME = "nifti-annotated-box-i860"
HEADER = 348
# NIfTI-1 datatype code -> numpy type; RGB (128, 2304), complex (32, 1792, 2048), binary (1) and float128 are refused
DATATYPES = {2: "u1", 4: "i2", 8: "i4", 16: "f4", 64: "f8", 256: "i1", 512: "u2", 768: "u4", 1024: "i8", 1280: "u8"}
INTEGERS = ("uint8", "int8", "uint16", "int16", "uint32", "int32", "uint64", "int64")   # params.dtype
DEFAULT = "int32"       # what a float or scaled label file is presented as when the binding names no dtype
UNIT_CODES = {1: "m", 2: "mm", 3: "um"}             # xyzt_units & 7; 0 is "unknown"
UNIT_NM = {"m": 1e9, "mm": 1e6, "um": 1e3}
PIECE = 1 << 15         # compressed bytes inflated at a time (at most 34 MiB of voxels, deflate's best ratio)
MARK = 32 << 20         # inflated bytes between two kept states of the inflater
SLAB = 8 << 20          # stored bytes of whole planes that the measurement of a label file takes at a time
LISTED = 20             # values of a label file that an error lists


def _decimal(v: float) -> float:
    """A float32 header value as its shortest decimal: 0.05, not 0.05000000074505806."""
    return float(str(np.float32(v)))


def _holding(lo: int, hi: int) -> list[str]:
    """The integer types that hold every whole number from `lo` to `hi`."""
    return [t for t in INTEGERS if np.iinfo(t).min <= lo and hi <= np.iinfo(t).max]


class _Gunzip:
    """The inflated bytes of a staged gzip file, by offset. A gzip stream inflates forward only, so the inflater's
    state is kept every MARK inflated bytes: a read behind the position resumes from the nearest state before it,
    and a read far ahead from the nearest one already passed. The file is open only during a read."""

    def __init__(self, path: Path, name: str):
        self._path, self._name = path, name
        # (inflated offset, file offset, the inflater there; None where a gzip member starts), in offset order
        self._marks: list[tuple[int, int, Any]] = [(0, 0, None)]
        self._at, self._buf = 0, b""                    # the buffer holds the inflated bytes from offset _at
        self._pos, self._z = 0, None                    # the file offset the inflater has consumed up to

    def _resume(self, i: int) -> None:
        self._at, self._pos, state = self._marks[i]
        self._z = None if state is None else state.copy()
        self._buf = b""

    def _more(self, fh: BinaryIO) -> bool:
        """Replace the buffer by what the next piece of the file inflates to; False at the end of the file."""
        self._at += len(self._buf)
        self._buf = b""
        fh.seek(self._pos)
        data = fh.read(PIECE)
        self._pos += len(data)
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
            self._marks.append((end, self._pos, None if self._z is None else self._z.copy()))
        return True

    def read(self, offset: int, n: int) -> bytes:
        """`n` inflated bytes from `offset`; fewer when the stream ends first."""
        i = bisect_right(self._marks, offset, key=lambda m: m[0]) - 1
        if offset < self._at or self._marks[i][0] > self._at + len(self._buf):
            self._resume(i)
        parts = []
        with open(self._path, "rb") as fh:
            while n:
                start = offset - self._at
                if start >= len(self._buf):
                    if not self._more(fh):
                        break
                    continue
                piece = self._buf[start:start + n]
                parts.append(piece)
                offset, n = offset + len(piece), n - len(piece)
        return b"".join(parts)


class _File:
    """One single-file NIfTI-1 volume: what its header says, and whole rows of its voxels as stored."""

    def __init__(self, io: IO, url: str):
        self._io, self.url = io, url
        self._fh: BinaryIO | None = None        # an uncompressed file read by range
        self._path: Path | None = None          # a staged file (a deflated zip member, a server without Range)
        self._inflated: _Gunzip | None = None
        try:
            fh = io.open(url)
            h, self.gz = self._header(fh)
            if self.gz:
                fh.close()                      # staged whole by the first read of its voxels
            else:
                self._fh = fh
        except NeedsFetch:      # a deflated zip member, no Content-Length, or a server without Range
            self._path = io.fetch(url)
            with open(self._path, "rb") as fh:
                h, self.gz = self._header(fh)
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
        self.stored = np.dtype(order + DATATYPES[datatype])
        if bitpix != self.stored.itemsize * 8:
            raise ValueError(f"{url}: bitpix {bitpix} does not fit datatype {datatype}")
        if not math.isfinite(vox_offset) or vox_offset < HEADER + 4 or vox_offset != int(vox_offset):
            raise ValueError(f"{url}: bad vox_offset {vox_offset}")
        self._data = int(vox_offset)

        # NIfTI stores x fastest: the file is a C-order (z, y, x) block; a 2D file is one plane
        self.axes = "zyx" if dim[0] >= 3 else "yx"
        self.nz, self.ny, self.nx = (dim[3] if dim[0] >= 3 else 1), dim[2], dim[1]

        # scl_slope 0 (or not finite) means "no scaling" in the standard; 1, 0 is the identity
        self.scale: tuple[float, float] | None = None
        if math.isfinite(slope) and slope != 0 and (slope, inter) != (1.0, 0.0):
            if not math.isfinite(inter):
                raise ValueError(f"{url}: scl_inter {inter} with scl_slope {slope}")
            self.scale = (slope, inter)

        self.zooms = dict(zip("xyz", pixdim[1:4]))
        self.unit_code = h[123] & 7
        self.access = "file" if self.gz or self._fh is None else "chunk"
        if not self.gz:
            end = self._data + self.nz * self.ny * self.nx * self.stored.itemsize
            size = self._fh.seek(0, 2) if self._fh is not None else self._path.stat().st_size
            if size < end:
                raise ValueError(f"{url}: file too short: {size} bytes, header says data ends at {end}")

    @staticmethod
    def _header(fh: BinaryIO) -> tuple[bytes, bool]:
        """The first 348 bytes of the NIfTI stream, and whether the file is gzip (its content says, not its name)."""
        first = fh.read(HEADER)
        if first[:2] != b"\x1f\x8b":
            return first, False
        z, h, data = zlib.decompressobj(31), b"", first
        try:
            while data and len(h) < HEADER and not z.eof:
                h += z.decompress(data, HEADER - len(h))
                data = z.unconsumed_tail or fh.read(1 << 16)
        except zlib.error as e:
            raise ValueError(f"not a valid gzip stream: {e}") from None
        return h, True

    @property
    def dims(self) -> tuple[int, int, int]:
        return self.nz, self.ny, self.nx

    def rows(self, first_row: int, n_rows: int) -> np.ndarray:
        """`n_rows` whole rows from row `first_row` of the volume (rows counted through all planes), as stored."""
        row = self.nx * self.stored.itemsize
        offset, n = self._data + first_row * row, n_rows * row
        if self.gz:
            if self._inflated is None:
                self._inflated = _Gunzip(self._path or self._io.fetch(self.url), self.url)
            buf = self._inflated.read(offset, n)
        elif self._fh is not None:
            self._fh.seek(offset)
            buf = self._fh.read(n)
        else:
            assert self._path is not None
            with open(self._path, "rb") as fh:
                fh.seek(offset)
                buf = fh.read(n)
        if len(buf) != n:
            raise ValueError(f"{self.url}: file ends inside the voxel data")
        return np.frombuffer(buf, self.stored).reshape(n_rows, self.nx)

    def header_voxel(self) -> str:
        """What the header says about the voxel size, for the errors of params.voxel_size_nm."""
        unit = UNIT_CODES.get(self.unit_code)
        return (f"the header has pixdim {', '.join(self.axes)} = "
                f"{', '.join(str(_decimal(self.zooms[a])) for a in self.axes)} and xyzt_units spatial code "
                f"{self.unit_code} ({unit or 'no unit stated'})")


class _Survey:
    """What one pass over a label file measured: how often it holds each value, which values lie on the faces of
    the volume, and the box of the voxels that are not `ignore`."""

    def __init__(self, lab: _File, ignore: int | None):
        nz, ny, nx = lab.dims
        self.counts: dict[int, int] = {}
        faces: set[int] = set()
        zs, ys, xs = np.zeros(nz, bool), np.zeros(ny, bool), np.zeros(nx, bool)
        step = max(1, SLAB // (ny * nx * lab.stored.itemsize))
        for k in range(0, nz, step):
            n = min(step, nz - k)
            ids = self._ids(lab, lab.rows(k * ny, n * ny).reshape(n, ny, nx), k)
            lo, hi = int(ids.min()), int(ids.max())
            if hi - lo < 1 << 16:
                found = np.bincount((ids - lo).ravel())
                for v in np.flatnonzero(found):
                    self.counts[int(v) + lo] = self.counts.get(int(v) + lo, 0) + int(found[v])
            else:
                for v, c in zip(*np.unique(ids, return_counts=True)):
                    self.counts[int(v)] = self.counts.get(int(v), 0) + int(c)
            sides = [ids[:, 0], ids[:, -1], ids[:, :, 0], ids[:, :, -1]]
            if lab.axes == "zyx":       # a 2D file has no faces along z
                sides += [ids[:1]] * (k == 0) + [ids[-1:]] * (k + n == nz)
            for side in sides:
                faces.update(int(v) for v in np.unique(side))
            if ignore is not None:
                kept = ids != ignore
                zs[k:k + n] = kept.any(axis=(1, 2))
                ys |= kept.any(axis=(0, 2))
                xs |= kept.any(axis=(0, 1))
        self.faces = sorted(faces)
        self.total = nz * ny * nx
        self.box: tuple[tuple[int, int], ...] | None = None      # (start, stop) along z, y, x
        if zs.any():
            self.box = tuple((int(np.flatnonzero(m)[0]), int(np.flatnonzero(m)[-1]) + 1) for m in (zs, ys, xs))

    @staticmethod
    def _ids(lab: _File, block: np.ndarray, k: int) -> np.ndarray:
        """Stored planes from plane `k` on as the whole numbers the header gives them (int64). A value that is not
        a whole number is an error: nothing is rounded."""
        if lab.scale is None:
            values = block
        else:       # the value the NIfTI standard defines, in float64 as nibabel computes it
            values = block.astype(np.float64) * lab.scale[0] + lab.scale[1]
        where = f"{lab.url}: planes {k}..{k + len(block) - 1}" if lab.axes == "zyx" else lab.url
        if values.dtype.kind == "f":
            whole = values == np.trunc(values)              # false for NaN
            if not whole.all():
                odd = values[~whole]
                raise ValueError(
                    f"{where}: {odd.size} of {values.size} values are not whole numbers (the first is "
                    f"{odd.flat[0].item()!r}). {NAME} measures the annotated box on a label file that holds whole "
                    f"numbers, and does not round. If this file is the image of a pair, its array needs "
                    f"params.label_url, the url of its label file; without it the array's own file is the label")
        lo, hi = values.min().item(), values.max().item()
        if not -2 ** 63 <= lo <= hi < 2 ** 63:
            raise ValueError(f"{where}: values {lo!r}..{hi!r} are not label ids that int64 holds")
        return values.astype(np.int64)

    def listed(self) -> str:
        """The values of the file with their voxel counts, and what lies on its faces: what params.ignore_value is
        chosen from."""
        values = sorted(self.counts)
        text = ", ".join(f"{v} ({self.counts[v]} voxels)" for v in values[:LISTED])
        if len(values) > LISTED:
            text += f", ... ({len(values)} values, up to {values[-1]})"
        if len(self.faces) == 1:
            frame = (f"only {self.faces[0]} lies on the faces of the volume, as the value of an unannotated frame "
                     f"does")
        else:
            frame = (f"the faces of the volume hold {len(self.faces)} values ({str(self.faces[:LISTED])[1:-1]}"
                     f"{', ...' if len(self.faces) > LISTED else ''}), so no value frames it")
        return f"values {text} of {self.total} voxels; {frame}"


class _Boxed:
    """A box of one NIfTI file as an array: a label as integers with the ignore value read as 0, or an image."""

    def __init__(self, f: _File, survey: _Survey, ignore: int, dtype: np.dtype, image: bool,
                 voxel_size_nm: dict[str, float] | None):
        box = survey.box                                    # measured on the label file, with `ignore`
        assert box is not None
        self._file, self._box = f, box
        self._ignore = None if image else ignore            # an image is read as stored
        self.axes = f.axes
        sizes = tuple(b - a for a, b in box)
        self.shape: tuple[int, ...] = sizes if f.axes == "zyx" else sizes[1:]
        self.dtype = dtype
        self.voxel_size_nm = voxel_size_nm
        self.access = f.access
        self.box = {a: list(b) for a, b in zip("zyx", box) if a in f.axes}     # where the array lies in its file
        self.file_shape = tuple(f.dims if f.axes == "zyx" else f.dims[1:])
        # what the measurement found, for a reader of the array: the label file's values with their voxel counts,
        # and the part of the box that holds the ignore value (read as 0 in the label)
        self.label_values = dict(sorted(survey.counts.items()))
        inside = math.prod(sizes)
        self.ignored_in_box = (inside - (survey.total - survey.counts[ignore])) / inside
        self._plane: tuple[int, np.ndarray] | None = None     # gzip: the last plane inflated, as presented

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        (z0, z1), (y0, y1), (x0, x1) = self._box
        if "z" not in self.axes:
            return self._yx(0, y, x)
        nz, z = z1 - z0, region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._yx(range(nz)[z], y, x)             # IndexError when out of range, like numpy
        planes = [self._yx(k, y, x) for k in range(nz)[z]]
        return np.stack(planes) if planes else np.empty((0, y1 - y0, x1 - x0), self.dtype)[:, y, x]

    def _yx(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """Plane `k` of the box, indexed by y and x within the box."""
        f = self._file
        (z0, _), (y0, y1), (x0, x1) = self._box
        ny, nx = y1 - y0, x1 - x0
        first = (z0 + k) * f.ny + y0                        # the box's first row of this plane, in the file
        if f.gz:            # the stream runs through the plane's rows: keep them, the next patch is often on them
            if self._plane is None or self._plane[0] != k:
                self._plane = (k, self._present(f.rows(first, ny)[:, x0:x1]))
            return np.array(self._plane[1][y, x])
        rows = range(ny)[y] if isinstance(y, slice) else range(range(ny)[y], range(ny)[y] + 1)
        if len(rows) == 0:
            return np.empty((ny, nx), self.dtype)[y, x]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        block = self._present(f.rows(first + lo, hi - lo)[:, x0:x1])    # rows lo..hi of the plane: one range
        if not isinstance(y, slice):
            return np.array(block[0, x])
        return np.array((block if rows.step == 1 else block[np.asarray(rows) - lo])[:, x])

    def _present(self, block: np.ndarray) -> np.ndarray:
        """Stored rows as the array's values: the header's scaling applied, and for a label the ignore value as 0
        in the integer type presented (every value of the file was checked at open to be a whole number that the
        type holds)."""
        scale = self._file.scale
        if self._ignore is None:                            # an image
            if scale is None:
                return block.astype(self.dtype)             # native byte order, a copy the caller may keep
            slope, inter = (self.dtype.type(v) for v in scale)
            return block.astype(self.dtype) * slope + inter
        values = block if scale is None else block.astype(np.float64) * scale[0] + scale[1]
        return np.where(values == self._ignore, 0, values).astype(self.dtype)


def _voxel_size(f: _File, given: object) -> dict[str, float] | None:
    """The voxel size in nm per axis: the binding's where it states one, else pixdim times the header's unit, else
    None. An error names what the header has, which is how a binding's author sees it."""
    axes = f.axes
    if given is not None:
        values = list(given) if isinstance(given, (list, tuple)) else None
        if (values is None or len(values) != len(axes)
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0
                           for v in values)):
            raise ValueError(f"{f.url}: params.voxel_size_nm must be {len(axes)} positive numbers "
                             f"[{', '.join(axes)}] in nm (the array's axis order, the reverse of pixdim's), got "
                             f"{given!r}; {f.header_voxel()}")
        return {a: float(v) for a, v in zip(axes, values)}
    unit = UNIT_CODES.get(f.unit_code)
    if unit is None or not all(math.isfinite(f.zooms[a]) and f.zooms[a] > 0 for a in axes):
        return None
    return {a: _decimal(f.zooms[a]) * UNIT_NM[unit] for a in axes}


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file per array, got {len(src.urls)} urls (the image's label file goes "
                         f"in params.label_url)")
    url, p = src.urls[0], src.params
    ignore, label_url, dtype = p.get("ignore_value"), p.get("label_url"), p.get("dtype")
    if isinstance(ignore, float) and ignore == int(ignore):
        ignore = int(ignore)
    if ignore is not None and (isinstance(ignore, bool) or not isinstance(ignore, int)):
        raise ValueError(f"params.ignore_value must be one whole number, a value of the label file, got {ignore!r}")
    if label_url is not None and not isinstance(label_url, str):
        raise ValueError(f"params.label_url must be one url, the image's label file, got {label_url!r}")
    if label_url == url:
        raise ValueError(f"params.label_url names the array's own file ({url}): give it only on the image array, "
                         f"where it names the label file the image pairs with; the label array takes none")
    if dtype is not None and dtype not in INTEGERS:
        raise ValueError(f"params.dtype must be one of {list(INTEGERS)}, got {dtype!r}")
    if dtype is not None and label_url is not None:
        raise ValueError("params.dtype names the integer type of a label array; an image array (one with "
                         "params.label_url) is returned in the type its file stores")

    f = _File(io, url)
    voxel = _voxel_size(f, p.get("voxel_size_nm"))
    lab = f if label_url is None else _File(io, label_url)
    if lab.dims != f.dims or lab.axes != f.axes:
        raise ValueError(f"{url}: {f.axes} {list(f.dims)[-len(f.axes):]} is not the grid of its label file "
                         f"{lab.url}, {lab.axes} {list(lab.dims)[-len(lab.axes):]}: a box measured on one cannot "
                         f"be cut from the other")
    survey = _Survey(lab, ignore)
    if ignore is None:
        raise ValueError(f"params.ignore_value is not set: it is the label value that marks voxels nobody "
                         f"annotated, which this snippet trims and reads as 0. {lab.url} holds the "
                         f"{survey.listed()}")
    if ignore not in survey.counts:
        raise ValueError(f"params.ignore_value {ignore} is not a value of {lab.url}, which holds the "
                         f"{survey.listed()}. A label file without unannotated voxels has nothing to trim")
    if survey.box is None:
        raise ValueError(f"{lab.url}: every voxel holds params.ignore_value {ignore}, so nothing in it is "
                         f"annotated and there is no box to read")

    if label_url is not None:                               # the image: the stored numbers, scaled as the header says
        native = f.stored.newbyteorder("=")
        small = native.itemsize <= 2 or native == np.float32
        shown = native if f.scale is None else np.dtype(np.float32 if small else np.float64)
        return _Boxed(f, survey, ignore, shown, True, voxel)

    kept = [v for v in survey.counts if v != ignore]        # not empty: the box holds a voxel that is not ignored
    lo, hi = min(0, min(kept)), max(0, max(kept))
    as_stored = f.scale is None and f.stored.kind in "iu"
    shown = np.dtype(dtype or (f.stored.newbyteorder("=") if as_stored else DEFAULT))
    if not np.iinfo(shown).min <= lo <= hi <= np.iinfo(shown).max:
        fit = _holding(lo, hi)
        raise ValueError(f"{url}: label values {lo}..{hi} do not fit "
                         f"{'params.dtype' if dtype else 'the default type'} {shown.name}; "
                         + (f"params.dtype can be one of {fit} for these values" if fit
                            else f"none of {list(INTEGERS)} holds them"))
    return _Boxed(f, survey, ignore, shown, False, voxel)
