"""One MRC file of the Priism/IVE dialect (a zip member or a plain URL): pixel spacing in micrometres, and a raw
structured-illumination stack with its illumination phases apart from z.

The files of a structured-illumination microscope are written with the header that Priism/IVE and DeltaVision
use, not MRC2014's: an int16 stamp -16224 (0xC0A0) at byte 96 instead of `MAP ` at 208, and at bytes 40-51 the
pixel spacing along x, y and z in micrometres per pixel, where MRC2014 has the cell in Angstrom. Read as MRC2014
such a file states a voxel 10,000 times too small. This snippet reads the dialect only and refuses a file without
the stamp.

A raw SIM stack holds, for every z position, one section per illumination phase: the file's sections are
z0p0, z0p1, z0p2, z1p0, ... (the phase runs fastest). These files say so in two header words (int16 at byte 98: the
z positions; int16 at byte 164: the sections per position), and the stack is returned as `czyx` with the phases as
c, or one phase as `zyx` (`phase`). `phases` states the count where a header does not. A file whose sections are
its z positions, a reconstruction for example, is `zyx` as stored.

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
NAME = "mrc-priism-sim-phases-zip-member-i645"

DVID = {b"\xa0\xc0": "<", b"\xc0\xa0": ">"}               # -16224 as an int16 at byte 96, in either byte order
MODES = {0: "u1", 1: "i2", 2: "f4", 6: "u2"}              # Priism pixel type -> dtype (type 0 is unsigned)
MRC_SUFFIXES = (".mrc", ".mrcs", ".dv", ".rec", ".st")
LISTED = 100                                              # names an error lists at most
DIVISORS = 12                                             # phase counts an error lists at most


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
    sections: int                 # the file's planes: z positions x phases
    dtype: np.dtype               # as stored
    data: int                     # byte where the first section starts
    spacing_um: tuple[float, float, float]   # x, y, z
    positions: int                # int16 at 98: the z positions, where the writer of these files states them, else 0
    per_position: int             # int16 at 164: the sections per z position, likewise


def _header(f: _File) -> _Header:
    h = f.head
    if len(h) < 1024:
        raise ValueError(f"file is {len(h)} bytes, too short for an MRC header")
    order = DVID.get(h[96:98])
    if order is None:
        what = ("it has 'MAP ' at bytes 208-211, so it is an MRC2014 file, whose cell is in Angstrom: the "
                "mrc-zip-member readers read that" if h[208:212] == b"MAP " else
                f"bytes 208-211 are {h[208:212]!r} (MRC2014 has 'MAP ' there) and it starts {h[:8]!r}")
        raise ValueError(f"{NAME} reads the Priism/IVE dialect of MRC (pixel spacing in micrometres), which has "
                         f"the int16 -16224 at byte 96 (a0 c0, or c0 a0 in a big-endian file); this file has "
                         f"{h[96:98].hex(' ')} there; {what}")
    nx, ny, sections, mode = struct.unpack_from(order + "4i", h, 0)
    spacing = struct.unpack_from(order + "3f", h, 40)
    maps = struct.unpack_from(order + "3i", h, 64)
    extended, = struct.unpack_from(order + "i", h, 92)
    positions, = struct.unpack_from(order + "h", h, 98)
    per_position, = struct.unpack_from(order + "h", h, 164)
    times, = struct.unpack_from(order + "h", h, 180)
    waves, = struct.unpack_from(order + "h", h, 196)
    if min(nx, ny, sections) < 1 or extended < 0:
        raise ValueError(f"bad header: nx, ny, sections = {nx, ny, sections}, extended header of {extended} bytes")
    if mode not in MODES:
        raise ValueError(f"unsupported pixel type {mode} (supported: 0 uint8, 1 int16, 2 float32, 6 uint16)")
    if maps not in ((1, 2, 3), (0, 0, 0)):
        raise ValueError(f"unsupported axis order (words 17-19) {maps}, only 1 2 3 (x fastest, sections slowest) "
                         "and 0 0 0 (unset, read as 1 2 3)")
    # Several wavelengths or time points share the sections in one of three orders (bytes 182-183). None of the
    # files this was written on has them, and a guess at the order would return wrong planes.
    if times > 1 or waves > 1:
        raise ValueError(f"the header names {max(times, 1)} time points and {max(waves, 1)} wavelengths, which "
                         f"share the file's {sections} sections; {NAME} reads a file of one of each")
    dtype = np.dtype(order + MODES[mode])
    data = 1024 + extended
    end = data + nx * ny * sections * dtype.itemsize
    if f.size < end:
        raise ValueError(f"file too short: {f.size} bytes, the header ({sections} sections of {ny} x {nx}, pixel "
                         f"type {mode}, {extended} bytes of extended header) says the data ends at {end}")
    return _Header(order, nx, ny, sections, dtype, data, spacing, positions, per_position)


def _stated(h: _Header) -> int | None:
    """The sections per z position as the header states them, or None where it does not: the two words are this
    writer's own use of the header, so they count only when they multiply to the file's sections."""
    if h.positions > 0 and h.per_position > 0 and h.positions * h.per_position == h.sections:
        return h.per_position
    return None


def _phases(h: _Header, phases: int | None, phase: int | None) -> int:
    """How many sections each z position has: the binding's `phases`, else the header's, else 1."""
    stated = _stated(h)
    says = (f"its header names {h.positions} z positions of {h.per_position} sections each (phases: {stated})"
            if stated else
            f"its header does not say how many z positions they are (words at bytes 98 and 164: {h.positions} and "
            f"{h.per_position})")
    if phases is None:
        phases = stated or 1
    elif phases < 1 or h.sections % phases:
        fit = [d for d in range(1, h.sections + 1) if h.sections % d == 0]
        shown = ", ".join(map(str, fit[:DIVISORS])) + (", ..." if len(fit) > DIVISORS else "")
        raise ValueError(f"phases {phases} does not divide this file's {h.sections} sections of {h.ny} x {h.nx}; "
                         f"{says}. The counts that divide them: {shown}")
    if phase is not None and not 0 <= phase < phases:
        if phases == 1:
            raise ValueError(f"phase {phase}: this file's {h.sections} sections are read as {h.sections} z "
                             f"positions of one section each, so there is no phase to choose; {says}. Remove "
                             "phase, or set phases to the number of illumination phases")
        raise ValueError(f"phase {phase} is not one of this file's {phases} phases: phase can be "
                         f"{', '.join(map(str, range(phases)))} (or absent: all {phases} as c of czyx)")
    return phases


class _Mrc:
    def __init__(self, f: _File, phases: int | None, phase: int | None) -> None:
        self._open = f.open
        self.access: str = f.access
        h = self._h = _header(f)
        self._phases = _phases(h, phases, phase)
        self._phase = phase if self._phases > 1 else None
        nz = h.sections // self._phases
        # c is the illumination phase, in the order the sections of one z position are stored.
        apart = self._phases > 1 and phase is None
        self.axes: str = "czyx" if apart else "zyx"
        self.shape: tuple[int, ...] = (self._phases, nz, h.ny, h.nx) if apart else (nz, h.ny, h.nx)
        self.dtype: np.dtype = h.dtype.newbyteorder("=")
        # Micrometres per pixel, as the dialect has them (not a cell over a grid: mx, my, mz are not used). The z
        # spacing is the step between z positions, whatever the sections per position. 7 significant digits, all a
        # float32 holds: 0.0926 um is 92.6 nm, not 92.60000288...
        nm = {a: float(f"{d * 1000:.7g}") for a, d in zip("xyz", h.spacing_um) if math.isfinite(d) and d > 0}
        self.voxel_size_nm: dict[str, float] | None = nm if {"x", "y"} <= set(nm) else None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if unknown := set(region) - set(self.axes):
            raise ValueError(f"region names axes {sorted(unknown)}; this array's axes are {self.axes}")
        index = {a: region.get(a, slice(None)) for a in self.axes}
        at = {a: _indices(index[a], n, a) for a, n in zip(self.axes, self.shape)}
        channels = at.get("c", range(1) if self._phase is None else range(self._phase, self._phase + 1))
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
                        section = z * self._phases + c        # the phase runs fastest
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


def _whole(value: object, name: str, least: int, meaning: str) -> int | None:
    if value is None or (isinstance(value, int) and not isinstance(value, bool) and value >= least):
        return value
    raise ValueError(f"{name} must be a whole number >= {least} ({meaning}), got {value!r}")


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file per array, got {len(src.urls)} urls; bind each file as its own "
                         "array")
    phases = _whole(src.params.get("phases"), "phases", 1,
                    "the sections each z position has, one per illumination phase; 1: the sections as stored")
    phase = _whole(src.params.get("phase"), "phase", 0, "the one phase to return as zyx, counted from 0")
    return _Mrc(_file(io, _one_file(io, src.urls[0])), phases, phase)
