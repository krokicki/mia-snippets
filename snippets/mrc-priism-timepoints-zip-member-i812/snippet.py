"""One time point of an MRC file of the Priism/IVE dialect (a zip member or a plain URL): a time-lapse stack whose
sections are z positions x time points, with the pixel spacing in micrometres.

The files of a structured-illumination microscope are written with the header that Priism/IVE and DeltaVision
use, not MRC2014's: an int16 stamp -16224 (0xC0A0) at byte 96 instead of `MAP ` at 208, and at bytes 40-51 the
pixel spacing along x, y and z in micrometres per pixel, where MRC2014 has the cell in Angstrom. Read as MRC2014
such a file states a voxel 10,000 times too small, and its sections come as one z stack. This snippet reads the
dialect only and refuses a file without the stamp.

The sections of such a file are shared by its z positions, its time points (int16 at byte 180) and its
wavelengths (int16 at 196), in the order the image-sequence word names (int16 at 182):

    0  ZTW   section = z + nz * (t + nt * w)     z fastest, then time, then wavelength
    1  WZT   section = w + nw * (z + nz * t)
    2  ZWT   section = z + nz * (w + nw * t)

With one wavelength the three are the same order: all z positions of time point 0, then those of time point 1.
An array has no time axis, so one time point is returned (`timepoint`): `zyx` (sections / time points, ny, nx),
or `czyx` with the wavelengths as c where the file has several.

Some of these files (the reconstructions of BioTISR, `SIM_gt.mrc`) have every pair of int16 words exchanged: a
big-endian header turned little-endian four bytes at a time, which is right for its int32 and float32 words and
puts the int16 of byte 96 at 98, that of 180 at 182, and so on. The stamp shows it (-16224 at byte 98 instead of
96), and the int16 words are then read from the other half of their four bytes.

The 1024-byte header is parsed here and a read takes rows of one section. A stored member or a plain URL is read
by range requests (`io.open`); a deflated member cannot be, so it is staged whole with `io.fetch` when the array is
opened and read from the staged file (`access: file`).
"""
import math
import struct
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Callable, ContextManager, Iterator, NamedTuple

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1
NAME = "mrc-priism-timepoints-zip-member-i812"

DVID = {b"\xa0\xc0": "<", b"\xc0\xa0": ">"}               # -16224 as an int16 at byte 96, in either byte order
MODES = {0: "u1", 1: "i2", 2: "f4", 6: "u2"}              # Priism pixel type -> dtype (type 0 is unsigned)
SEQUENCES = {0: "ZTW", 1: "WZT", 2: "ZWT"}                # int16 at 182: the fastest of z, time, wavelength first
MRC_SUFFIXES = (".mrc", ".mrcs", ".dv", ".rec", ".st")
LISTED = 100                                              # names an error lists at most
PHASE_READER = "mrc-priism-sim-phases-zip-member-i645"


class _File(NamedTuple):
    """One url's file: how it is opened for a read, its length, how its bytes come and its first 1024 bytes."""
    url: str
    open: Callable[[], ContextManager[BinaryIO]]
    size: int
    access: str
    head: bytes


class _Header(NamedTuple):
    order: str                    # "<" or ">"
    nx: int
    ny: int
    sections: int                 # the file's planes: z positions x time points x wavelengths
    dtype: np.dtype               # as stored
    data: int                     # byte where the first section starts
    spacing_um: tuple[float, float, float]   # x, y, z
    nz: int                       # z positions of one time point and wavelength
    nt: int                       # time points
    nw: int                       # wavelengths
    sequence: int                 # key of SEQUENCES


def _header(f: _File) -> _Header:
    h = f.head
    if len(h) < 1024:
        raise ValueError(f"file is {len(h)} bytes, too short for an MRC header")
    # The stamp is at byte 96, or at 98 in a header whose int16 words are exchanged in pairs (see the module text).
    swap = 0 if h[96:98] in DVID else 2
    order = DVID.get(h[96 + swap:98 + swap])
    if order is None:
        what = ("it has 'MAP ' at bytes 208-211, so it is an MRC2014 file, whose cell is in Angstrom: the "
                "mrc-zip-member readers read that" if h[208:212] == b"MAP " else
                f"bytes 208-211 are {h[208:212]!r} (MRC2014 has 'MAP ' there) and it starts {h[:8]!r}")
        raise ValueError(f"{NAME} reads the Priism/IVE dialect of MRC (pixel spacing in micrometres), which has "
                         f"the int16 -16224 (a0 c0, or c0 a0 in a big-endian file) at byte 96, or at byte 98 "
                         f"where the header's int16 words are exchanged in pairs; this file has "
                         f"{h[96:100].hex(' ')} at bytes 96-99; {what}")

    def word(at: int) -> int:
        """The int16 that the dialect has at byte `at`, wherever this header keeps it."""
        return struct.unpack_from(order + "h", h, at ^ swap)[0]

    nx, ny, sections, mode = struct.unpack_from(order + "4i", h, 0)
    spacing = struct.unpack_from(order + "3f", h, 40)
    maps = struct.unpack_from(order + "3i", h, 64)
    extended, = struct.unpack_from(order + "i", h, 92)
    positions, times, sequence, waves = word(98), word(180), word(182), word(196)
    if min(nx, ny, sections) < 1 or extended < 0:
        raise ValueError(f"bad header: nx, ny, sections = {nx, ny, sections}, extended header of {extended} bytes")
    if mode not in MODES:
        raise ValueError(f"unsupported pixel type {mode} (supported: 0 uint8, 1 int16, 2 float32, 6 uint16)")
    if maps not in ((1, 2, 3), (0, 0, 0)):
        raise ValueError(f"unsupported axis order (words 17-19) {maps}, only 1 2 3 (x fastest, sections slowest) "
                         "and 0 0 0 (unset, read as 1 2 3)")
    nt, nw = max(times, 1), max(waves, 1)             # a header that leaves either word 0 has one of it
    stated = (f"its header names {nt} time point{'s' * (nt > 1)} (int16 at byte 180: {times}) and {nw} "
              f"wavelength{'s' * (nw > 1)} (int16 at 196: {waves})")
    if sections % (nt * nw):
        raise ValueError(f"this file's {sections} sections of {ny} x {nx} are not a whole number of z positions: "
                         f"{stated}, {nt * nw} sections per z position")
    nz = sections // (nt * nw)
    # Which of z, time and wavelength runs fastest matters only where two of them have more than one value.
    if sequence not in SEQUENCES and (nz > 1) + (nt > 1) + (nw > 1) > 1:
        raise ValueError(f"unknown image sequence {sequence} (int16 at byte 182) in a file of {nz} z positions: "
                         f"{stated}. Known: " + ", ".join(f"{k} {v}" for k, v in SEQUENCES.items()))
    # The writer of the BioSR and BioTISR files puts the z positions at byte 98. Where that count leaves several
    # sections to each z position of a time point and wavelength, they are something this snippet does not know
    # the order of (the illumination phases of a raw SIM stack), and returned as z they would be wrong planes.
    if positions > 0 and nz % positions == 0 and nz > positions:
        raise ValueError(f"this file's {sections} sections are {nz // positions} for each of the {positions} z "
                         f"positions its header names (int16 at byte 98) at every time point and wavelength: "
                         f"{stated}. {NAME} reads one section per z position; the sections of one position are "
                         f"the illumination phases of a raw SIM stack, which {PHASE_READER} reads for a file of "
                         "one time point")
    dtype = np.dtype(order + MODES[mode])
    data = 1024 + extended
    end = data + nx * ny * sections * dtype.itemsize
    if f.size < end:
        raise ValueError(f"file too short: {f.size} bytes, the header ({sections} sections of {ny} x {nx}, pixel "
                         f"type {mode}, {extended} bytes of extended header) says the data ends at {end}")
    return _Header(order, nx, ny, sections, dtype, data, spacing, nz, nt, nw,
                   sequence if sequence in SEQUENCES else 0)     # a word nothing depends on: read as ZTW


def _timepoint(h: _Header, timepoint: int | None) -> int:
    """The time point to return: the binding's, or 0 in a file of one. A file of several has no default."""
    has = (f"this file's {h.sections} sections of {h.ny} x {h.nx} are {h.nt} time point{'s' * (h.nt > 1)} of "
           f"{h.nz} z position{'s' * (h.nz > 1)}" + (f" and {h.nw} wavelengths" if h.nw > 1 else "") +
           f" (image sequence {SEQUENCES[h.sequence]})")
    can = "timepoint can be 0" if h.nt == 1 else f"timepoint can be 0 to {h.nt - 1}"
    if timepoint is None:
        if h.nt == 1:
            return 0
        raise ValueError(f"timepoint is not set: {has}, and an array holds one time point; {can}")
    if not 0 <= timepoint < h.nt:
        raise ValueError(f"timepoint {timepoint} is not in this file: {has}; {can}")
    return timepoint


class _Mrc:
    def __init__(self, f: _File, timepoint: int | None) -> None:
        self._open = f.open
        self.access: str = f.access
        h = self._h = _header(f)
        self._t = _timepoint(h, timepoint)
        # c is the wavelength, in the header's order (int16 words from byte 198).
        self.axes: str = "czyx" if h.nw > 1 else "zyx"
        self.shape: tuple[int, ...] = (h.nw, h.nz, h.ny, h.nx) if h.nw > 1 else (h.nz, h.ny, h.nx)
        self.dtype: np.dtype = h.dtype.newbyteorder("=")
        # Micrometres per pixel, as the dialect has them (not a cell over a grid: mx, my, mz are not used). 7
        # significant digits, all a float32 holds: 0.135 um is 135 nm, not 135.00000536...
        nm = {a: float(f"{d * 1000:.7g}") for a, d in zip("xyz", h.spacing_um) if math.isfinite(d) and d > 0}
        self.voxel_size_nm: dict[str, float] | None = nm if {"x", "y"} <= set(nm) else None

    def _section(self, z: int, w: int) -> int:
        """The file's section that holds z position `z` of wavelength `w` at this array's time point."""
        h, t = self._h, self._t
        if h.sequence == 1:                                   # WZT
            return w + h.nw * (z + h.nz * t)
        if h.sequence == 2:                                   # ZWT
            return z + h.nz * (w + h.nw * t)
        return z + h.nz * (t + h.nt * w)                      # ZTW

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if unknown := set(region) - set(self.axes):
            raise ValueError(f"region names axes {sorted(unknown)}; this array's axes are {self.axes}")
        index = {a: region.get(a, slice(None)) for a in self.axes}
        at = {a: _indices(index[a], n, a) for a, n in zip(self.axes, self.shape)}
        channels = at.get("c", range(1))
        rows, cols = at["y"], at["x"]
        out = np.zeros((len(channels), len(at["z"]), len(rows), len(cols)), self.dtype)
        if out.size:
            h = self._h
            lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
            row = h.nx * h.dtype.itemsize
            pick = np.ix_(np.asarray(rows) - lo, np.asarray(cols))
            with self._open() as fh:
                for j, z in enumerate(at["z"]):
                    for i, c in enumerate(channels):
                        section = self._section(z, c)
                        fh.seek(h.data + (section * h.ny + lo) * row)        # rows lo..hi of one section: one read
                        block = fh.read((hi - lo) * row)
                        if len(block) != (hi - lo) * row:
                            raise OSError(f"section {section}: got {len(block)} bytes of rows {lo}..{hi}, "
                                          f"expected {(hi - lo) * row}")
                        out[i, j] = np.frombuffer(block, h.dtype).reshape(hi - lo, h.nx)[pick]
        if "c" not in self.axes:
            out = out[0]
        return out[tuple(slice(None) if isinstance(index[a], slice) else 0 for a in self.axes)]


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


def _split(url: str) -> tuple[str, str | None]:
    """(container url, member or None): "::" in the path, as io splits a member url."""
    at = url.find("::", url.find("/", url.find("://") + 3))
    return (url[:at], url[at + 2:]) if at >= 0 else (url, None)


def _listed(names: list[str]) -> str:
    more = f", ... ({len(names)} in all; `harness list` gives every one)" if len(names) > LISTED else ""
    return ", ".join(names[:LISTED]) + more


def _offered(io: IO, container: str) -> str:
    """The entries of a zip or a directory index that a url could have meant, for an error: the first LISTED of
    those named like an MRC file."""
    names = sorted(n for n in io.list(container) if n.lower().endswith(MRC_SUFFIXES))
    return "its MRC files: " + (
        _listed(names) if names else f"none (nothing in it is named {' or '.join('*' + s for s in MRC_SUFFIXES)})")


def _one_file(io: IO, url: str) -> str:
    """The url of the one file `url` stands for: itself, or the single match of a glob."""
    container, member = _split(url)
    try:
        found = io.expand(url)
    except ValueError as e:              # a glob that nothing matches
        if member is None:
            raise
        raise ValueError(f"nothing in {container} matches {member!r}; {_offered(io, container)}") from e
    if len(found) != 1:
        names = [_split(f)[1] or f.rsplit("/", 1)[-1] for f in found]
        raise ValueError(f"{NAME} reads one file per array, and {member!r} matches {len(found)} in {container}: "
                         f"{_listed(names)}. Name one, and bind each file as its own array")
    return found[0]


def _file(io: IO, url: str) -> _File:
    """The file of a url and its first 1024 bytes: read by range (`chunk`), or from a copy staged whole (`file`)
    when it is a deflated zip member or its server does not serve ranges."""
    zip_url, member = _split(url)
    try:
        fh = io.open(url)
    except NeedsFetch:                   # a deflated member, or a file whose server states no length
        fh = None
    except KeyError as e:
        if member is None:
            raise
        raise KeyError(f"no member {member!r} in {zip_url}; {_offered(io, zip_url)}") from e
    if fh is not None:
        try:
            size = fh.seek(0, 2)
            fh.seek(0)
            return _File(url, lambda: _kept(fh), size, "chunk", fh.read(1024))
        except NeedsFetch:               # a server that ignores Range
            pass
    path: Path = io.fetch(url)           # the whole file, staged once; a cache hit costs no bytes
    with path.open("rb") as staged:
        return _File(url, lambda: path.open("rb"), path.stat().st_size, "file", staged.read(1024))


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file per array, got {len(src.urls)} urls; bind each file as its own "
                         "array")
    timepoint = src.params.get("timepoint")
    if timepoint is not None and (not isinstance(timepoint, int) or isinstance(timepoint, bool) or timepoint < 0):
        raise ValueError(f"timepoint must be a whole number >= 0 (the time point to return, counted from 0 in "
                         f"stored order), got {timepoint!r}")
    return _Mrc(_file(io, _one_file(io, src.urls[0])), timepoint)
