"""An MRC/REC volume over range requests, whose float values can be read as whole-number label ids.

Reads every file as mrc-http-flip-i693 does (the 1024-byte header parsed here, rows of one plane per read,
`mode0`, `flip`, and `min_id` / `mask_values` to choose which stored values make a label), and reads a label
volume that a float mode (2, 12) stores: class or object ids written as 0.0, 1.0, 2.0, ... The binding says that
the floats are ids, with `float_ids` (every value, as int32), `min_id` (the ids from it upwards, as int32) or
`mask_values` (one class as a uint8 0/1 mask). Every value a read fetches is then checked to be a whole number
that the float type counts exactly; a file of measured densities is refused at its first read with the value
that is not. Without those params a float file is returned as stored, as a raw is.
"""
import struct
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

MODES = {0: "i1", 1: "i2", 2: "f4", 6: "u2", 12: "f2"}   # MRC2014 mode -> dtype (mode 0 is signed)
IMOD_STAMP = 1146047817                                   # "IMOD" as an int32 at byte 152; imodFlags at 156
IMOD_SIGNED_BYTES = 1                                     # imodFlags bit 0: mode 0 is stored as value - 128
MODES0 = ("uint8",)                                        # values of the `mode0` param
FLOAT_IDS = ("int32",)                                     # values of the `float_ids` param
SURVEY_PLANES, SURVEY_ROWS, SURVEY_LISTED = 5, 1024, 12    # what an error that lists the file's values reads
AXES = "zyx"                                               # the array's axes, and the letters `flip` takes


def _whole(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


class _Mrc:
    axes, access = "zyx", "chunk"

    # ponytail: own header parser, not mrcfile (which wants a local file and ignores the IMOD stamp); no
    # extended-header parsing, mapc/mapr/maps 1 2 3 only. A new snippet when a dataset needs those.
    def __init__(self, fh: BinaryIO, mode0: str | None, min_id: int | None, mask_values: list[int] | None,
                 flip: str, float_ids: str | None) -> None:
        self._fh, self._flip_axes = fh, flip
        h = fh.read(1024)
        if len(h) < 1024:
            raise ValueError(f"file is {len(h)} bytes, too short for an MRC header")
        order = ">" if h[212] == 0x11 else "<"                     # MACHST: 0x44 little, 0x11 big
        nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
        mx, my, mz, *cell = struct.unpack_from(order + "3i3f", h, 28)
        maps = struct.unpack_from(order + "3i", h, 64)
        dmin, dmax = struct.unpack_from(order + "2f", h, 76)
        (nsymbt,) = struct.unpack_from(order + "i", h, 92)
        stamp, flags = struct.unpack_from(order + "2i", h, 152)
        if mode not in MODES:
            raise ValueError(f"unsupported MRC mode {mode} (supported: {sorted(MODES)})")
        if min(nx, ny, nz) < 1 or nsymbt < 0:
            raise ValueError(f"bad MRC header: n = {nx, ny, nz}, nsymbt = {nsymbt}")
        if maps != (1, 2, 3):
            raise ValueError(f"unsupported axis order mapc/mapr/maps = {maps}, only 1 2 3")
        # Mode 0 in a file IMOD wrote holds 8-bit data 0..255: as value - 128 when the signed-bytes flag is set
        # (IMOD >= 4.2.15, the default), as the value itself when it is clear (older IMOD). Either way the values
        # are uint8, read as unsigned bytes and, for signed storage, with the top bit flipped (= stored + 128).
        # Without the stamp mode 0 is the MRC2014 int8, unless the binding says the bytes are unsigned.
        imod_bytes = mode == 0 and stamp == IMOD_STAMP
        if mode0 is not None and mode != 0:
            raise ValueError(f"mode0: {mode0} is set but the file is MRC mode {mode}; remove the param")
        if mode0 is not None and imod_bytes:
            raise ValueError(f"mode0: {mode0} is set but the file has the IMOD stamp (imodFlags {flags}), which "
                             f"already says how its mode 0 bytes are stored; remove the param")
        self._flip = 0x80 if imod_bytes and flags & IMOD_SIGNED_BYTES else 0
        unsigned = imod_bytes or mode0 == "uint8"
        self._file_dtype = np.dtype("u1" if unsigned else order + MODES[mode])
        self._values: np.dtype = self._file_dtype.newbyteorder("=")     # the file's values, before any selection
        self.shape: tuple[int, ...] = (nz, ny, nx)
        self._data = 1024 + nsymbt
        end = self._data + nx * ny * nz * self._values.itemsize
        if fh.seek(0, 2) < end:
            raise ValueError(f"file too short: {fh.tell()} bytes, header says data ends at {end}")
        # cell is in Å over m samples (MRC2014); fall back to n when m is unset
        n = [m if m > 0 else k for m, k in zip((mx, my, mz), (nx, ny, nz))]
        self.voxel_size_nm: dict[str, float] | None = (
            {a: c / k / 10 for a, c, k in zip("xyz", cell, n)} if all(c > 0 for c in cell) else None)

        self._min_id, self._mask, self._mode = min_id, mask_values, mode
        floats = self._values.kind == "f"
        if float_ids is not None and not floats:
            raise ValueError(f"float_ids: {float_ids} is set but the file is MRC mode {mode} ({self._values.name}), "
                             f"whose values are integers as stored; remove the param")
        # A float mode holds label ids as 0.0, 1.0, 2.0, ...: any of the three params says that this file does,
        # and its values are then whole numbers, checked on every read and returned as int32. A float type counts
        # the whole numbers exactly up to 2 ** (mantissa bits + 1): 16777216 for float32, 2048 for float16.
        self._ids: str | None = (None if not floats else "float_ids" if float_ids is not None else
                                 "min_id" if min_id is not None else "mask_values" if mask_values is not None
                                 else None)
        self._exact = 2 ** (np.finfo(self._values).nmant + 1) if floats else 0
        self.dtype: np.dtype = np.dtype("u1" if mask_values is not None else "i4" if self._ids else self._values)
        if min_id is None and mask_values is None:
            return
        name, chosen = ("min_id", [min_id]) if min_id is not None else ("mask_values", mask_values)
        lo, hi = ((-self._exact, self._exact) if floats else
                  (int(np.iinfo(self._values).min), int(np.iinfo(self._values).max)))
        if not chosen or not all(lo <= v <= hi for v in chosen):
            raise ValueError(f"{name}: {min_id if min_id is not None else mask_values} "
                             + ("names no value" if not chosen else
                                f"is outside the whole numbers the file's {self._values.name} holds exactly "
                                f"({lo}..{hi})")
                             + f"; choose from the file's values. {self._survey(dmin, dmax)}")
        # The header's dmin/dmax are a statistic the writer may have left stale, so they refuse nothing alone: a
        # selection they exclude is looked for on a few planes, and is refused when those planes agree with the
        # header (hold nothing outside dmin..dmax) and hold none of the selected values either.
        if dmin <= dmax and (min_id > dmax if min_id is not None else all(not dmin <= v <= dmax for v in chosen)):
            seen = self._sample()[0]
            if not self._selected(seen).any() and dmin <= seen.min() and seen.max() <= dmax:
                raise ValueError(f"{name}: {min_id if min_id is not None else mask_values} selects nothing in this "
                                 f"file; choose from its values. {self._survey(dmin, dmax)}")

    def _selected(self, a: np.ndarray) -> np.ndarray:
        return a >= self._min_id if self._min_id is not None else np.isin(a, self._mask)

    def _stored(self, k: int, rows: range) -> np.ndarray:
        """Rows `rows` (non-empty) of plane k, all of x, as the file's values: one byte range."""
        nx = self.shape[2]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        row = nx * self._values.itemsize
        self._fh.seek(self._data + (k * self.shape[1] + lo) * row)
        block = np.frombuffer(self._fh.read((hi - lo) * row), self._file_dtype).reshape(hi - lo, nx)
        out = block[np.asarray(rows) - lo].astype(self._values)
        return out ^ np.uint8(self._flip) if self._flip else out

    def _sample(self) -> tuple[np.ndarray, list[int], range]:
        """The values on SURVEY_PLANES planes spread through z (their central SURVEY_ROWS rows), for an error."""
        nz, ny, _ = self.shape
        planes = sorted({(2 * i + 1) * nz // (2 * SURVEY_PLANES) for i in range(SURVEY_PLANES)})
        rows = range(max(0, (ny - SURVEY_ROWS) // 2), min(ny, (ny - SURVEY_ROWS) // 2 + SURVEY_ROWS))
        return np.stack([self._stored(k, rows) for k in planes]), planes, rows

    def _survey(self, dmin: float, dmax: float) -> str:
        """What the file offers, as a sentence: the header's range and the values counted on a few planes."""
        seen, planes, rows = self._sample()
        values, counts = np.unique(seen, return_counts=True)
        fractional = self._not_ids(values) if values.dtype.kind == "f" else np.zeros(len(values), bool)
        if fractional.any():                                    # measured densities: no list of ids to choose from
            listed = (f"{len(values)} distinct values from {values[0]:g} to {values[-1]:g}, {int(fractional.sum())} "
                      f"of them not whole numbers (e.g. {values[fractional][0]:g}): the file holds no label ids")
        else:
            listed = ", ".join(f"{int(v)} ({c} voxels)" for v, c in zip(values[:SURVEY_LISTED], counts))
            if len(values) > SURVEY_LISTED:
                rest = values[SURVEY_LISTED:]
                listed += (f", and {len(rest)} more values from {int(rest[0])} to {int(rest[-1])} "
                           f"({int(counts[SURVEY_LISTED:].sum())} voxels)")
        header = f"dmin {dmin:g}, dmax {dmax:g}" if dmin <= dmax else "no value range (dmax < dmin)"
        where = "" if len(rows) == self.shape[1] else f", rows {rows[0]}..{rows[-1]}"
        return (f"The header states {header}. Values on stored planes z = {', '.join(map(str, planes))} of "
                f"{self.shape[0]}{where}: {listed}")

    def _not_ids(self, a: np.ndarray) -> np.ndarray:
        """Where float values are not whole numbers the type counts exactly (NaN and the infinities included)."""
        return ~(np.abs(a) <= self._exact) | (a != np.rint(a))

    def _as_ids(self, block: np.ndarray, k: int, rows: range) -> np.ndarray:
        """Rows of a float plane as int32 ids, refused when one of their values is not a whole number."""
        bad = self._not_ids(block)
        if bad.any():
            i, j = (int(v) for v in np.argwhere(bad)[0])
            raise ValueError(
                f"{self._ids} reads this MRC mode {self._mode} ({self._values.name}) file as whole-number label "
                f"ids, but it holds values that are not: {block[i, j]:g} at stored plane z = {k}, row {rows[i]}, "
                f"column {j}, and {int(bad.sum())} of the {bad.size} values of this read in all (a whole number "
                f"within +-{self._exact} is an id). A file of measured values is not a label: read it without "
                f"float_ids, min_id and mask_values, and its floats are returned as stored")
        return block.astype(np.int32)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        nz, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        if not isinstance(z, int):
            return np.stack([self.read({"z": k, "y": y, "x": x}) for k in range(nz)[z]])
        k, rows = range(nz)[z], range(ny)[y]
        if isinstance(rows, int):
            return self.read({"z": k, "y": slice(rows, rows + 1), "x": x})[0]
        if not rows:
            return np.empty((0, nx), self.dtype)[:, x]
        # A flipped axis reads index i from the stored n-1-i: the stored plane and rows are named here, so the
        # bytes fetched are those of the mirrored box; x is reversed in the rows read, before it is sliced.
        if "z" in self._flip_axes:
            k = nz - 1 - k
        if "y" in self._flip_axes:
            rows = range(ny - 1 - rows.start, ny - 1 - rows.stop, -rows.step)
        out = self._stored(k, rows)
        if self._ids:                                          # the rows read are checked across all of x, then cut
            out = self._as_ids(out, k, rows)
        out = (out[:, ::-1] if "x" in self._flip_axes else out)[:, x]
        if self._mask is not None:
            return self._selected(out).astype(np.uint8)       # 1 on the listed values, 0 elsewhere
        if self._min_id is not None:
            out[out < self._min_id] = 0                        # the ids from min_id up as stored, 0 elsewhere
        return out


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"mrc-http-float-ids-i778 reads one file, got {len(src.urls)} urls")
    mode0: str | None = src.params.get("mode0")
    if mode0 is not None and mode0 not in MODES0:
        raise ValueError(f"mode0 must be one of {MODES0} or absent, got {mode0!r}")
    min_id: int | None = src.params.get("min_id")
    mask_values: list[int] | int | None = src.params.get("mask_values")
    if min_id is not None and mask_values is not None:
        raise ValueError("min_id and mask_values are two readings of one file; set one of them per label array")
    if min_id is not None and (not _whole(min_id) or min_id < 1):
        raise ValueError(f"min_id must be a whole number of at least 1 (0 is what a label holds where there is "
                         f"no object), got {min_id!r}")
    if _whole(mask_values):
        mask_values = [mask_values]
    if mask_values is not None and not (isinstance(mask_values, list) and all(_whole(v) for v in mask_values)):
        raise ValueError(f"mask_values must be a whole number or a list of them, e.g. [2], got {mask_values!r}")
    flip: str | None = src.params.get("flip")
    if flip is not None and not (isinstance(flip, str) and flip and set(flip) <= set(AXES)
                                 and len(set(flip)) == len(flip)):
        raise ValueError(f"flip must name axes of the array, letters of {AXES!r} with each at most once ('y', "
                         f"'zy', ...: along each, index i reads the stored n-1-i), or be absent for the stored "
                         f"order; got {flip!r}")
    float_ids: str | None = src.params.get("float_ids")
    if float_ids is not None and float_ids not in FLOAT_IDS:
        raise ValueError(f"float_ids must be one of {FLOAT_IDS} (a float file's whole-number label ids, returned "
                         f"as that type) or absent, got {float_ids!r}")
    return _Mrc(io.open(src.urls[0]), mode0, min_id, mask_values, flip or "", float_ids)
