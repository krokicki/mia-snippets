"""One MRC file (a volume, or a stack of particle images) from a zip member or a plain URL.

The 1024-byte header is parsed here and a read takes rows of one plane. A stored member or a plain URL is read by
range requests (`io.open`); a deflated member cannot be, so it is staged whole with `io.fetch` when the array is
opened and read from the staged file (`access: file`). CryoSPARC writes its particle stacks as ordinary MRC volumes
(a z cell of nz pixels, and space group 1 in some files, 0 in others), so the header does not reliably say that z
counts particles: `stack: true` in the binding does, and the z step is then left out of the voxel size.
"""
import struct
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Callable, ContextManager, Iterator

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1
NAME = "mrc-zip-member-krokicki-142"

MODES = {0: "i1", 1: "i2", 2: "f4", 6: "u2", 12: "f2"}   # MRC2014 mode -> dtype (mode 0 is signed)
IMOD_STAMP = 1146047817                                   # "IMOD" as an int32 at byte 152; imodFlags at 156
IMOD_SIGNED_BYTES = 1                                     # imodFlags bit 0: mode 0 is stored as value - 128
MRC_SUFFIXES = (".mrc", ".mrcs", ".rec", ".map", ".st", ".ali")
LISTED = 100                                              # member names an error lists at most


def _byte_order(h: bytes) -> str:
    """`<` or `>`: from MACHST (0x44 little, 0x11 big); a file that leaves it unset is read in the order that
    gives a mode MRC knows."""
    if h[212] in (0x44, 0x11):
        return "<" if h[212] == 0x44 else ">"
    return next((o for o in "<>" if 0 <= struct.unpack_from(o + "i", h, 12)[0] <= 101), "<")


class _Mrc:
    axes = "zyx"

    def __init__(self, opener: Callable[[], ContextManager[BinaryIO]], size: int, access: str, stack: bool | None) -> None:
        self._open = opener
        self.access: str = access
        with opener() as fh:
            fh.seek(0)
            h = fh.read(1024)
        if len(h) < 1024:
            raise ValueError(f"file is {len(h)} bytes, too short for an MRC header")
        order = _byte_order(h)
        nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
        mx, my, mz, *cell = struct.unpack_from(order + "3i3f", h, 28)
        maps = struct.unpack_from(order + "3i", h, 64)
        ispg, nsymbt = struct.unpack_from(order + "2i", h, 88)
        stamp, flags = struct.unpack_from(order + "2i", h, 152)
        doubt = f"; is this an MRC file? Bytes 208-211 are {h[208:212]!r} ('MAP ' in MRC2014) and it starts {h[:8]!r}"
        if min(nx, ny, nz) < 1 or nsymbt < 0:
            raise ValueError(f"bad MRC header: nx, ny, nz = {nx, ny, nz}, nsymbt = {nsymbt}{doubt}")
        if mode not in MODES:
            raise ValueError(f"unsupported MRC mode {mode} (supported: {sorted(MODES)}){doubt}")
        if maps != (1, 2, 3):
            raise ValueError(f"unsupported axis order mapc/mapr/maps = {maps}, only 1 2 3 (x fastest, z slowest)")
        # Mode 0 in a file IMOD wrote holds 8-bit data 0..255: as value - 128 when the signed-bytes flag is set, as
        # the value itself when it is clear. Either way the values are uint8. Without the stamp it is MRC2014's int8.
        imod_bytes = mode == 0 and stamp == IMOD_STAMP
        self._flip = 0x80 if imod_bytes and flags & IMOD_SIGNED_BYTES else 0
        self._file_dtype = np.dtype("u1" if imod_bytes else order + MODES[mode])
        self.dtype: np.dtype = self._file_dtype.newbyteorder("=")
        self.shape: tuple[int, ...] = (nz, ny, nx)
        self._data = 1024 + nsymbt
        end = self._data + nx * ny * nz * self.dtype.itemsize
        if size < end:
            raise ValueError(f"file too short: {size} bytes, the header ({nz} x {ny} x {nx}, mode {mode}, "
                             f"{nsymbt} bytes of extended header) says the data ends at {end}")
        # The cell is in Å over m samples (MRC2014); n stands in for an unset m. In a stack z is an index of
        # independent images, so its step is no size, whatever the header's z cell says. MRC2014 marks a stack by
        # space group 0, but writers do not agree (CryoSPARC writes particle stacks with 0 and with 1, old IMOD
        # wrote volumes with 0), so the binding's `stack` overrules the header.
        self.stack: bool = ispg == 0 if stack is None else stack
        # 7 significant digits, all a float32 cell holds: 254.4 Å over 200 pixels is 0.1272 nm, not 0.12719999694...
        step = {a: float(f"{c / (m if m > 0 else n) / 10:.7g}")
                for a, c, m, n in zip("xyz", cell, (mx, my, mz), (nx, ny, nz))}
        spatial = "xy" if self.stack else "xyz"
        self.voxel_size_nm: dict[str, float] | None = (
            {a: step[a] for a in spatial} if all(step[a] > 0 for a in spatial) else None)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if unknown := set(region) - set(self.axes):
            raise ValueError(f"region names axes {sorted(unknown)}; this array's axes are {self.axes}")
        index = [region.get(a, slice(None)) for a in self.axes]
        single = [not isinstance(i, slice) for i in index]
        planes, rows, cols = (_indices(i, n, a) for i, n, a in zip(index, self.shape, self.axes))
        out = np.empty((len(planes), len(rows), len(cols)), self.dtype)
        if out.size:
            nx = self.shape[2]
            lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
            row = nx * self.dtype.itemsize
            pick = np.ix_(np.asarray(rows) - lo, np.asarray(cols))
            with self._open() as fh:
                for i, k in enumerate(planes):
                    fh.seek(self._data + (k * self.shape[1] + lo) * row)      # rows lo..hi of plane k: one read
                    block = fh.read((hi - lo) * row)
                    if len(block) != (hi - lo) * row:
                        raise OSError(f"plane {k}: got {len(block)} bytes of rows {lo}..{hi}, expected {(hi - lo) * row}")
                    out[i] = np.frombuffer(block, self._file_dtype).reshape(hi - lo, nx)[pick]
            if self._flip:
                out ^= np.uint8(self._flip)
        return out[tuple(0 if one else slice(None) for one in single)]


def _indices(i: int | slice, n: int, axis: str) -> range:
    """The indices along one axis that `i` asks for: a slice as numpy takes it, an int as the one index it names."""
    if isinstance(i, slice):
        return range(n)[i]
    if not -n <= i < n:
        raise IndexError(f"{axis} = {i} is outside the array's {n} along {axis}")
    return range(n)[int(i) % n:int(i) % n + 1]


@contextmanager
def _kept(fh: BinaryIO) -> Iterator[BinaryIO]:
    """A range file stays open over its array's reads: opening a stored zip member again costs a request."""
    yield fh


def _mrc_members(io: IO, zip_url: str) -> str:
    """The MRC-named members of a zip, for an error: the first LISTED and how many there are."""
    names = sorted(n for n in io.list(zip_url) if n.lower().endswith(MRC_SUFFIXES))
    more = f", ... ({len(names)} in all; `harness list` gives every member)" if len(names) > LISTED else ""
    return ", ".join(names[:LISTED]) + more if names else "none (no member is named *.mrc, *.mrcs, *.rec, *.map, *.st, *.ali)"


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one MRC file per array, got {len(src.urls)} urls; bind each file as its own array")
    url = src.urls[0]
    stack: bool | None = src.params.get("stack")
    if stack is not None and not isinstance(stack, bool):
        raise ValueError(f"stack must be true, false or absent (the header's space group decides), got {stack!r}")
    at = url.find("::", url.find("/", url.find("://") + 3))      # "::" in the path, as io splits a member url
    zip_url, member = (url[:at], url[at + 2:]) if at >= 0 else (url, None)
    try:
        fh = io.open(url)
    except NeedsFetch:                   # a deflated member, or a file whose server states no length
        fh = None
    except KeyError as e:
        if member is None:
            raise
        raise KeyError(f"no member {member!r} in {zip_url} ({NAME} reads one member, named in full, not a glob); "
                       f"its MRC members: {_mrc_members(io, zip_url)}") from e
    if fh is not None:
        try:
            return _Mrc(lambda: _kept(fh), fh.seek(0, 2), "chunk", stack)
        except NeedsFetch:               # a server that ignores Range
            pass
    path: Path = io.fetch(url)           # the whole file, staged once; a cache hit costs no bytes
    return _Mrc(lambda: path.open("rb"), path.stat().st_size, "file", stack)
