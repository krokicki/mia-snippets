"""One time point of an MRC file of the Priism/IVE dialect (a zip member or a plain URL) that holds a time series
of z-stacks: z is one stack's depth, and the pixel spacing is in micrometres.

The files of a structured-illumination microscope are written with the header that Priism/IVE and DeltaVision
use, not MRC2014's: an int16 stamp -16224 (0xC0A0) at byte 96 instead of `MAP ` at 208, and at bytes 40-51 the
pixel spacing along x, y and z in micrometres per pixel, where MRC2014 has the cell in Angstrom. Read as MRC2014
such a file states a voxel 10,000 times too small. This snippet reads the dialect only and refuses a file without
the stamp.

The header's third dimension counts sections, and the sections of a time series are the z positions of every time
point (and of every wavelength): z positions x time points x wavelengths. The header names the time points (int16
at byte 180) and the wavelengths (int16 at 196), and the order they interleave in (int16 at 182, the image
sequence: 0 ZTW, 1 WZT, 2 ZWT, the fastest first). One time point is returned as `zyx` (`timepoint`), or as
`czyx` with the wavelengths as c where the file has several. `timepoints` and `sequence` state the count and the
order where a header does not.

Some of these files carry the header with its int16 words swapped in pairs, the stamp at byte 98 (the 3D-SIM
reconstructions of the BioTISR dataset): every int16 word is then read from its partner's place.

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
NAME = "mrc-priism-timepoint-zip-member-i818"

DVID = {b"\xa0\xc0": "<", b"\xc0\xa0": ">"}               # -16224 as an int16 at byte 96, in either byte order
MODES = {0: "u1", 1: "i2", 2: "f4", 6: "u2"}              # Priism pixel type -> dtype (type 0 is unsigned)
IMAGE_SEQUENCES = {0: "ztw", 1: "wzt", 2: "zwt"}          # int16 at byte 182 -> the fastest axis first
SEQUENCES = ("ztw", "zwt", "wzt", "tzw", "twz", "wtz")    # what `sequence` takes; the first three are Priism's
WORDS = {"z": "z positions", "t": "time points", "w": "wavelengths"}
MRC_SUFFIXES = (".mrc", ".mrcs", ".dv", ".rec", ".st")
LISTED = 100                                              # names or time points an error lists at most
DIVISORS = 12                                             # time point counts an error lists at most


class _File(NamedTuple):
    """One url's file: how it is opened for a read, its length, how its bytes come and its first 1024 bytes."""
    url: str
    open: Callable[[], ContextManager[BinaryIO]]
    size: int
    access: str
    head: bytes


class _Header(NamedTuple):
    order: str                    # "<" or ">"
    swap: int                     # 2 where the header's int16 words are swapped in pairs (the stamp at 98), else 0
    nx: int
    ny: int
    sections: int                 # the file's planes: z positions x time points x wavelengths
    dtype: np.dtype               # as stored
    data: int                     # byte where the first section starts
    spacing_um: tuple[float, float, float]   # x, y, z
    positions: int                # int16 at 98: the z positions of one stack in the files this was written on
    times: int                    # int16 at 180: the time points, 1 where the header has none
    sequence: int                 # int16 at 182: the image sequence
    waves: int                    # int16 at 196: the wavelengths, 1 where the header has none
    wavelengths: tuple[int, ...]  # int16 at 198..: the first `waves` wavelengths in nm, at most 5
    # (the bytes of a header as Priism writes it; one with swapped pairs has each word at the byte `at ^ 2`)


class _Layout(NamedTuple):
    """How the sections divide: the sizes along z, t and w, and the step in sections of each."""
    nz: int
    nt: int
    nw: int
    step: dict[str, int]


def _header(f: _File) -> _Header:
    h = f.head
    if len(h) < 1024:
        raise ValueError(f"file is {len(h)} bytes, too short for an MRC header")
    # The stamp is at byte 96. Some writers leave the header's int16 words swapped in pairs (each pair of words
    # that shares four bytes: 96 and 98, 180 and 182, 196 and 198, ...): the stamp is then at 98, and every int16
    # word is read from its partner's place. The int32 and float32 fields are where they always are.
    order, swap = DVID.get(h[96:98]), 0
    if order is None and h[98:100] in DVID:
        order, swap = DVID[h[98:100]], 2
    if order is None:
        what = ("it has 'MAP ' at bytes 208-211, so it is an MRC2014 file, whose cell is in Angstrom: the "
                "mrc-zip-member readers read that" if h[208:212] == b"MAP " else
                f"bytes 208-211 are {h[208:212]!r} (MRC2014 has 'MAP ' there) and it starts {h[:8]!r}")
        raise ValueError(f"{NAME} reads the Priism/IVE dialect of MRC (pixel spacing in micrometres), which has "
                         f"the int16 -16224 at byte 96 (a0 c0, or c0 a0 in a big-endian file), or at byte 98 "
                         f"where the header's int16 words are swapped in pairs; this file has "
                         f"{h[96:100].hex(' ')} at bytes 96-99; {what}")
    nx, ny, sections, mode = struct.unpack_from(order + "4i", h, 0)
    spacing = struct.unpack_from(order + "3f", h, 40)
    maps = struct.unpack_from(order + "3i", h, 64)
    extended, = struct.unpack_from(order + "i", h, 92)
    positions, times, sequence, waves, *wavelengths = (
        struct.unpack_from(order + "h", h, at ^ swap)[0] for at in (98, 180, 182, 196, 198, 200, 202, 204, 206))
    if min(nx, ny, sections) < 1 or extended < 0:
        raise ValueError(f"bad header: nx, ny, sections = {nx, ny, sections}, extended header of {extended} bytes")
    if mode not in MODES:
        raise ValueError(f"unsupported pixel type {mode} (supported: 0 uint8, 1 int16, 2 float32, 6 uint16)")
    if maps not in ((1, 2, 3), (0, 0, 0)):
        raise ValueError(f"unsupported axis order (words 17-19) {maps}, only 1 2 3 (x fastest, sections slowest) "
                         "and 0 0 0 (unset, read as 1 2 3)")
    dtype = np.dtype(order + MODES[mode])
    data = 1024 + extended
    end = data + nx * ny * sections * dtype.itemsize
    if f.size < end:
        raise ValueError(f"file too short: {f.size} bytes, the header ({sections} sections of {ny} x {nx}, pixel "
                         f"type {mode}, {extended} bytes of extended header) says the data ends at {end}")
    waves = max(waves, 1)
    return _Header(order, swap, nx, ny, sections, dtype, data, spacing, positions, max(times, 1), sequence, waves,
                   tuple(wavelengths[:waves]))


def _n(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _says(h: _Header) -> str:
    """What the header states about its sections, for an error."""
    known = IMAGE_SEQUENCES.get(h.sequence)
    order = (f"{h.sequence} = {known.upper()}, {WORDS[known[0]]} fastest" if known else
             f"{h.sequence}, not a known one")
    nm = f": {', '.join(map(str, h.wavelengths))} nm" if h.waves > 1 else ""
    swapped = " (its int16 words are swapped in pairs: the stamp is at byte 98)" if h.swap else ""
    return (f"its header{swapped} names {_n(h.times, 'time point')} (int16 at byte {180 ^ h.swap}), "
            f"{_n(h.waves, 'wavelength')} (at {196 ^ h.swap}{nm}), the image sequence {order} (at {182 ^ h.swap}) "
            f"and {h.positions} at byte {98 ^ h.swap} (the z positions of one stack in the files {NAME} was "
            "written on)")


def _count(n: int) -> str:
    """The choices 0 .. n - 1 for an error: each one, up to LISTED."""
    return ", ".join(map(str, range(n))) if n <= LISTED else f"0 .. {n - 1}"


def _layout(h: _Header, timepoints: int | None, sequence: str | None) -> _Layout:
    """The z positions, time points and wavelengths the sections are, and each one's step in sections: by the
    binding's `timepoints` and `sequence`, else by the header."""
    what = f"this file's {h.sections} sections of {h.ny} x {h.nx}"
    nt, nw = timepoints or h.times, h.waves
    if h.sections % (nt * nw):
        per_wave = h.sections // nw if h.sections % nw == 0 else 0
        fit = [d for d in range(1, per_wave + 1) if per_wave % d == 0]
        shown = ", ".join(map(str, fit[:DIVISORS])) + (", ..." if len(fit) > DIVISORS else "")
        whose = "timepoints" if timepoints else "the header's time points"
        raise ValueError(f"{whose} {nt} x {_n(nw, 'wavelength')} do not divide {what} into whole z-stacks; "
                         f"{_says(h)}. " + (f"The counts of time points that divide them: {shown} (timepoints)"
                                           if fit else f"Its {nw} wavelengths do not divide them either"))
    nz = h.sections // (nt * nw)
    if sequence is None:
        sequence = IMAGE_SEQUENCES.get(h.sequence)
        if sequence is None:
            if nt > 1 or nw > 1:
                raise ValueError(f"{what} are {_n(nz, 'z position')} x {_n(nt, 'time point')} x "
                                 f"{_n(nw, 'wavelength')}, and the header does not say in which order they "
                                 f"interleave: {_says(h)}. Set sequence to one of "
                                 f"{', '.join(SEQUENCES)} (the fastest first: ztw is every z position of a time "
                                 "point, then the next time point), from a measurement of the file")
            sequence = "ztw"             # one stack: no order to know
    size = {"z": nz, "t": nt, "w": nw}
    step, sections = {}, 1
    for axis in sequence:                # the fastest first
        step[axis] = sections
        sections *= size[axis]
    return _Layout(nz, nt, nw, step)


class _Mrc:
    def __init__(self, f: _File, timepoint: int | None, timepoints: int | None, sequence: str | None) -> None:
        self._open = f.open
        self.access: str = f.access
        h = self._h = _header(f)
        lay = self._lay = _layout(h, timepoints, sequence)
        if timepoint is None and lay.nt > 1 or timepoint is not None and timepoint >= lay.nt:
            asked = "no timepoint is set" if timepoint is None else f"timepoint {timepoint} is not one of them"
            each = _n(lay.nz, "z position") + (f" x {lay.nw} wavelengths" if lay.nw > 1 else "")
            raise ValueError(f"this file's {h.sections} sections of {h.ny} x {h.nx} are "
                             f"{_n(lay.nt, 'time point')}, each a stack of {each}, and {asked}: timepoint can be "
                             f"{_count(lay.nt)}, each one array ({'czyx' if lay.nw > 1 else 'zyx'}); {_says(h)}")
        self._t = timepoint or 0
        # c is the wavelength, in the header's order; a file of one wavelength has no c.
        self.axes: str = "czyx" if lay.nw > 1 else "zyx"
        self.shape: tuple[int, ...] = (lay.nw, lay.nz, h.ny, h.nx) if lay.nw > 1 else (lay.nz, h.ny, h.nx)
        self.dtype: np.dtype = h.dtype.newbyteorder("=")
        # Micrometres per pixel, as the dialect has them (not a cell over a grid: mx, my, mz are not used). 7
        # significant digits, all a float32 holds: 0.135 um is 135.0 nm, not 135.00000536...
        nm = {a: float(f"{d * 1000:.7g}") for a, d in zip("xyz", h.spacing_um) if math.isfinite(d) and d > 0}
        self.voxel_size_nm: dict[str, float] | None = nm if {"x", "y"} <= set(nm) else None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if unknown := set(region) - set(self.axes):
            raise ValueError(f"region names axes {sorted(unknown)}; this array's axes are {self.axes}")
        index = {a: region.get(a, slice(None)) for a in self.axes}
        at = {a: _indices(index[a], n, a) for a, n in zip(self.axes, self.shape)}
        channels, rows, cols = at.get("c", range(1)), at["y"], at["x"]
        out = np.zeros((len(channels), len(at["z"]), len(rows), len(cols)), self.dtype)
        if out.size:
            h, step = self._h, self._lay.step
            lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
            row = h.nx * h.dtype.itemsize
            pick = np.ix_(np.asarray(rows) - lo, np.asarray(cols))
            with self._open() as fh:
                for j, z in enumerate(at["z"]):
                    for i, c in enumerate(channels):
                        section = z * step["z"] + self._t * step["t"] + c * step["w"]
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
    timepoint = _whole(src.params.get("timepoint"), "timepoint", 0, "the one time point to return, counted from 0")
    timepoints = _whole(src.params.get("timepoints"), "timepoints", 1,
                        "the time points the file's sections hold, where its header does not say")
    sequence = src.params.get("sequence")
    if sequence is not None and sequence not in SEQUENCES:
        raise ValueError(f"sequence must be one of {', '.join(SEQUENCES)} (the order z positions, time points and "
                         f"wavelengths interleave in, the fastest first), got {sequence!r}")
    return _Mrc(_file(io, _one_file(io, src.urls[0])), timepoint, timepoints, sequence)
