"""A time series of z-stacks in one MRC file of the Priism/IVE dialect (a DeltaVision .dv), as one array with a
t axis: a zip member or a plain URL.

The dialect is the header that DeltaVision, OMX and structured-illumination microscopes write: an int16 stamp
-16224 (0xC0A0) at byte 96 instead of MRC2014's `MAP ` at 208, and at bytes 40-51 the pixel spacing along x, y and
z in micrometres per pixel, where MRC2014 has a cell in Angstrom.

The header's third dimension counts sections, which are z positions x time points x wavelengths. The header names
the time points (int16 at byte 180) and the wavelengths (int16 at 196), and the order they interleave in (int16 at
182, the image sequence: 0 ZTW, 1 WZT, 2 ZWT, the fastest first). That index places every section, so the frames
come in the order the file states and nothing is read from a name. The array is `tczyx`, without the axes the
file has one of: t the time points, c the wavelengths in the header's order, z one stack's depth.

A stored member or a plain URL is read by range requests, the rows of a section that a region asks for. A deflated
member is read in place as well, never fetched whole: a deflate stream has no index, so it is inflated forwards
from the zip's own bytes, taken by range in runs of at most 8 MiB, and a copy of the inflater's state is kept every
few MiB, so that a later read starts from the copy before the bytes it needs. Opening the array inflates the
header only. A read costs the packed bytes from the last kept state (the member's start, in a new job) up to its
last section, each once, and neither the packed nor the inflated file is ever held in memory or written to disk.
"""
import io as stdio
import math
import struct
import threading
import time
import zipfile
import zlib
from bisect import bisect_right
from typing import BinaryIO, Callable, NamedTuple, TypeVar

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1
NAME = "mrc-priism-series-zip-member-i1277"

DVID = {b"\xa0\xc0": "<", b"\xc0\xa0": ">"}               # -16224 as an int16 at byte 96, in either byte order
MODES = {0: "u1", 1: "i2", 2: "f4", 6: "u2"}              # Priism pixel type -> dtype (type 0 is unsigned)
IMAGE_SEQUENCES = {0: "ztw", 1: "wzt", 2: "zwt"}          # int16 at byte 182 -> the fastest axis first
SEQUENCES = ("ztw", "zwt", "wzt", "tzw", "twz", "wtz")    # what `sequence` takes; the first three are Priism's
WORDS = {"z": "z positions", "t": "time points", "w": "wavelengths"}
MRC_SUFFIXES = (".dv", ".mrc", ".mrcs", ".rec", ".st")
LISTED = 100        # names an error lists at most
DIVISORS = 12       # time point counts an error lists at most
BLOCK = 1 << 20     # `io` keeps what it reads in blocks of this length; also the inflated bytes taken at a time
READ = 1 << 14      # packed bytes of a deflated member given to the inflater at a time
STEP = 1 << 22      # inflated bytes between two kept inflater states ...
MARKS = 1024        # ... or more, so that a member of any length keeps at most this many (about 50 KiB each)
FIRST = 1 << 18     # packed bytes read from the zip where a pass starts (an open needs the header and no more)
RUN = 1 << 23       # ... and each time it goes on from there: one request of `io`
JOIN = 1 << 26      # sections that follow one another in the file are read together up to this many bytes
REFUSED = (403, 429)                    # what a gateway answers an address that has asked it too often
WAITS = (20, 40, 80, 160, 300, 300)     # seconds before each further try of a read so refused: 15 minutes in all
T = TypeVar("T")
METHODS = {zipfile.ZIP_STORED: "stored", zipfile.ZIP_DEFLATED: "deflate", 9: "deflate64", 12: "bzip2",
           14: "lzma", 93: "zstd", 95: "xz", 99: "AES-encrypted"}


# -- a host that limits requests

def _patient(step: Callable[[], T]) -> T:
    """`step()`, a read through `io`, tried again after each of WAITS while its host refuses the request.

    The gateway before DataverseNO (an Azure Application Gateway) answers 403 Forbidden, with no Retry-After, to
    every request of an address that has asked it too often, for some minutes: a member of 1.1 GB is 134 requests
    of 8 MiB. `io` asks such a 4xx once more after 16 s. What was read stays in `io`'s blocks and what was inflated
    in the kept states, so a read goes on after a wait from where it was refused. Any other error is raised at
    once, and the refusal itself when it outlasts the waits."""
    started = time.monotonic()
    for wait in (*WAITS, None):
        try:
            return step()
        except Exception as e:           # io raises its client's status error, which a snippet does not import
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status not in REFUSED:
                raise
            if wait is None:
                raise OSError(f"{type(e).__name__}: {e} (the host still refuses, on try {len(WAITS) + 1}, "
                              f"{time.monotonic() - started:.0f} s after it first did)") from e
        time.sleep(wait)
    raise AssertionError("unreachable")


def _read_at(fh: BinaryIO, pos: int, length: int) -> bytes:
    """Up to `length` bytes of `fh` from `pos` (fewer at its end), each request waited for as `_patient` waits."""
    parts, left = [], length
    while left > 0:                      # a raw file may return fewer bytes than asked for
        fh.seek(pos + length - left)
        piece = _patient(lambda: fh.read(left))
        if not piece:
            break
        parts.append(piece)
        left -= len(piece)
    return b"".join(parts)


# -- a deflated zip member, read in place

class _Packed:
    """The packed bytes of a deflated member, `length` of them from byte `offset` of the zip, handed to an inflater
    READ at a time and taken from the zip in runs. A run that starts somewhere new is FIRST long: opening an array
    inflates the header and reads no more. A run that goes on where the last one ended is RUN long. Every run ends
    where a block of `io` ends, so a pass over the member is one request for every RUN of it."""

    def __init__(self, base: BinaryIO, offset: int, length: int) -> None:
        self._base, self._offset, self._length, self._start, self._run = base, offset, length, 0, b""

    def at(self, pos: int) -> bytes:
        """Up to READ packed bytes from `pos`; none at the member's end."""
        if not self._start <= pos < self._start + len(self._run):
            goes_on = bool(self._run) and pos == self._start + len(self._run)
            here = self._offset + pos                           # in the zip
            end = (here // BLOCK + RUN // BLOCK) * BLOCK if goes_on else -(-(here + FIRST) // BLOCK) * BLOCK
            self._start, self._run = pos, _read_at(self._base, here, min(end - here, self._length - pos))
        return self._run[pos - self._start:pos - self._start + READ]


class _Cursor:
    """An inflater somewhere in the stream: `out` inflated bytes are behind it, the last of them in `block`, and
    `fed` packed bytes have been handed to it (those it has not used yet are its `unconsumed_tail`)."""

    def __init__(self, inflater: "zlib._Decompress", out: int, fed: int) -> None:
        self.inflater, self.out, self.fed, self.block = inflater, out, fed, b""


class _Inflated(stdio.RawIOBase):
    """A deflated zip member as a seekable file that holds neither its packed nor its inflated bytes.

    The stream is inflated forwards in blocks of at most BLOCK bytes. Whenever a pass comes `step` inflated bytes
    past the last kept state, a copy of the inflater (zlib's `copy`: its 32 KiB window and its place in the
    stream) is kept with the offsets it stands at. A read behind the cursor, or far ahead of it, starts from a
    copy of the kept state before it. The first pass to reach the member's end checks its length and CRC against
    the zip's directory entry."""

    def __init__(self, packed: _Packed, size: int, crc: int, name: str) -> None:
        self._packed, self._size, self._want, self._name = packed, size, crc, name
        self._step = max(STEP, -(-size // MARKS))
        self._marks: list[tuple[int, int, "zlib._Decompress"]] = [(0, 0, zlib.decompressobj(-15))]   # out, fed, state
        self._at = [0]                      # the marks' inflated offsets, for bisect
        self._cursor = _Cursor(self._marks[0][2].copy(), 0, 0)
        self._crc, self._summed, self._pos = 0, 0, 0     # the CRC of the first `_summed` inflated bytes

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self._size)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def _advance(self, c: _Cursor) -> None:
        """One more block from the cursor's inflater."""
        d = c.inflater
        if d.eof:
            raise OSError(f"zip member {self._name!r} inflates to {c.out} bytes, its directory entry says {self._size}")
        data = d.unconsumed_tail
        if not data:
            data = self._packed.at(c.fed)
            if not data:
                raise OSError(f"zip member {self._name!r}: its deflate stream ends after {c.out} inflated bytes, "
                              f"its directory entry says {self._size}")
            c.fed += len(data)
        try:
            c.block = d.decompress(data, BLOCK)
        except zlib.error as e:
            raise OSError(f"zip member {self._name!r}: not a deflate stream at inflated byte {c.out} ({e})") from None
        start, c.out = c.out, c.out + len(c.block)
        if c.out > self._size:
            raise OSError(f"zip member {self._name!r} inflates to more than the {self._size} bytes its directory "
                          "entry says")
        if start <= self._summed < c.out:           # the first pass over these bytes
            self._crc = zlib.crc32(c.block[self._summed - start:], self._crc)
            self._summed = c.out
            if self._summed == self._size and self._crc != self._want:
                raise OSError(f"zip member {self._name!r} inflates to CRC {self._crc:08x}, its directory entry "
                              f"says {self._want:08x}")
        if c.out >= self._at[-1] + self._step and c.out < self._size:
            self._marks.append((c.out, c.fed, d.copy()))     # the copy keeps its unconsumed tail
            self._at.append(c.out)

    def read(self, n: int | None = -1) -> bytes:
        end = self._size if n is None or n < 0 else min(self._size, self._pos + n)
        parts = []
        while self._pos < end:
            c = self._cursor
            out, fed, kept = self._marks[bisect_right(self._at, self._pos) - 1]
            if self._pos < c.out - len(c.block) or out > c.out:     # behind the cursor, or a kept state is nearer
                c = self._cursor = _Cursor(kept.copy(), out, fed)
            if self._pos >= c.out:
                self._advance(c)
                continue
            first = self._pos - (c.out - len(c.block))
            piece = c.block[first:first + end - self._pos]
            parts.append(piece)
            self._pos += len(piece)
        return b"".join(parts)

    def readall(self) -> bytes:
        return self.read(-1)


# -- the file of a url

class _File(NamedTuple):
    """One url's file: its bytes as a seekable file, their length, how they come, and what to close with it."""
    fh: BinaryIO
    size: int
    access: str
    closes: tuple[BinaryIO, ...]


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
        found = _patient(lambda: io.expand(url))
    except ValueError as e:              # a glob that nothing matches
        if member is None:
            raise
        raise ValueError(f"nothing in {container} matches {member!r}; {_offered(io, container)}") from e
    if len(found) != 1:
        names = [_split(f)[1] or f.rsplit("/", 1)[-1] for f in found]
        raise ValueError(f"{NAME} reads one file per array, and {member!r} matches {len(found)} in {container}: "
                         f"{_listed(names)}. Name one, and bind each file as its own array")
    return found[0]


def _in_place(io: IO, zip_url: str, member: str) -> _File:
    """A deflated member of a zip, inflated from the zip's own bytes as they are read by range."""
    base = _patient(lambda: io.open(zip_url))       # NeedsFetch: a zip whose server does not serve ranges
    if isinstance(base, stdio.RawIOBase):           # range reads: one buffer of a block serves zipfile's small reads
        base = stdio.BufferedReader(base, BLOCK)
    try:
        info = _patient(lambda: zipfile.ZipFile(base)).NameToInfo[member]    # the directory, as `io` has read it
        where = f"{zip_url}::{member}"
        if info.flag_bits & 1:
            raise ValueError(f"{where} is encrypted")
        if info.compress_type != zipfile.ZIP_DEFLATED:
            method = METHODS.get(info.compress_type, "unknown")
            raise ValueError(f"{where} is packed with zip method {info.compress_type} ({method}); {NAME} reads "
                             "stored and deflated members")
        head = _read_at(base, info.header_offset, 30)
        if len(head) != 30 or head[:4] != b"PK\x03\x04":
            raise ValueError(f"{where}: no local file header at byte {info.header_offset} of the zip")
        name_len, extra_len = struct.unpack("<2H", head[26:30])
        packed = _Packed(base, info.header_offset + 30 + name_len + extra_len, info.compress_size)
        return _File(_Inflated(packed, info.file_size, info.CRC, where), info.file_size, "file", (base,))
    except BaseException:
        base.close()
        raise


def _file(io: IO, url: str) -> _File:
    """The file of a url: read by range (`chunk`) where it is a plain file or a stored member; inflated in place
    from range reads of its zip (`file`: a read costs the file up to it) where it is a deflated member; from a copy
    staged whole (`file`) only where the server does not serve ranges."""
    zip_url, member = _split(url)
    try:
        fh = _patient(lambda: io.open(url))
    except NeedsFetch:                   # a deflated member, or a file whose server states no length
        fh = None
    except KeyError as e:
        if member is None:
            raise
        raise KeyError(f"no member {member!r} in {zip_url}; {_offered(io, zip_url)}") from e
    if fh is not None:
        try:
            size = fh.seek(0, 2)
            _read_at(fh, 0, 1)           # a server that ignores Range says so at the first read
            return _File(fh, size, "chunk", (fh,))
        except NeedsFetch:
            fh.close()
    elif member is not None:
        try:
            return _in_place(io, zip_url, member)
        except NeedsFetch:
            pass
    staged = io.fetch(url).open("rb")    # the whole file, staged once; a cache hit costs no bytes
    return _File(staged, staged.seek(0, 2), "file", (staged,))


# -- the header

class _Header(NamedTuple):
    order: str                    # "<" or ">"
    swap: int                     # 2 where the header's int16 words are swapped in pairs (the stamp at 98), else 0
    nx: int
    ny: int
    sections: int                 # the file's planes: z positions x time points x wavelengths
    dtype: np.dtype               # as stored
    data: int                     # byte where the first section starts
    spacing_um: tuple[float, float, float]   # x, y, z
    positions: int                # int16 at 98: not Priism's z count everywhere, quoted in errors only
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


def _header(h: bytes, size: int) -> _Header:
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
        raise ValueError(f"{NAME} reads the Priism/IVE dialect of MRC (DeltaVision .dv; pixel spacing in "
                         f"micrometres), which has the int16 -16224 at byte 96 (a0 c0, or c0 a0 in a big-endian "
                         f"file), or at byte 98 where the header's int16 words are swapped in pairs; this file "
                         f"has {h[96:100].hex(' ')} at bytes 96-99; {what}")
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
    if size < end:
        raise ValueError(f"file too short: {size} bytes, the header ({sections} sections of {ny} x {nx}, pixel "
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
            f"and {h.positions} at byte {98 ^ h.swap}")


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
            if sum(n > 1 for n in (nz, nt, nw)) > 1:
                raise ValueError(f"{what} are {_n(nz, 'z position')} x {_n(nt, 'time point')} x "
                                 f"{_n(nw, 'wavelength')}, and the header does not say in which order they "
                                 f"interleave: {_says(h)}. Set sequence to one of "
                                 f"{', '.join(SEQUENCES)} (the fastest first: ztw is every z position of a time "
                                 "point, then the next time point), from a measurement of the file")
            sequence = "ztw"             # sections along one axis only: no order to know
    size = {"z": nz, "t": nt, "w": nw}
    step, sections = {}, 1
    for axis in sequence:                # the fastest first
        step[axis] = sections
        sections *= size[axis]
    return _Layout(nz, nt, nw, step)


# -- the array

def _indices(i: int | slice, n: int, axis: str) -> range:
    """The indices along one axis that `i` asks for: a slice as numpy takes it, an int as the one index it names."""
    if isinstance(i, slice):
        return range(n)[i]
    if not -n <= i < n:
        raise IndexError(f"{axis} = {i} is outside the array's {n} along {axis}")
    return range(n)[int(i) % n:int(i) % n + 1]


class _Series:
    def __init__(self, f: _File, timepoints: int | None, sequence: str | None) -> None:
        self._fh, self._closes = f.fh, f.closes
        self.access: str = f.access
        self._lock = threading.Lock()        # the file has one place, and a deflated member one cursor
        h = self._h = _header(_read_at(self._fh, 0, 1024), f.size)
        lay = self._lay = _layout(h, timepoints, sequence)
        # t the time points, c the wavelengths in the header's order, z the positions of one stack; an axis the
        # file has one of is left out
        sizes = {"t": lay.nt, "c": lay.nw, "z": lay.nz}
        self.axes: str = "".join(a for a in "tcz" if sizes[a] > 1) + "yx"
        self.shape: tuple[int, ...] = tuple(sizes[a] for a in self.axes[:-2]) + (h.ny, h.nx)
        self.dtype: np.dtype = h.dtype.newbyteorder("=")
        self.wavelengths_nm: tuple[int, ...] = h.wavelengths     # what c is, in its order
        # Micrometres per pixel, as the dialect has them (not a cell over a grid: mx, my, mz are not used). 7
        # significant digits, all a float32 holds: 0.08 um is 80.0 nm, not 80.00000119...
        nm = {a: float(f"{d * 1000:.7g}") for a, d in zip("xyz", h.spacing_um)
              if a in self.axes and math.isfinite(d) and d > 0}
        self.voxel_size_nm: dict[str, float] | None = nm if {"x", "y"} <= set(nm) else None

    def __del__(self) -> None:      # the harness never closes arrays; the file's handles go with the array
        for fh in getattr(self, "_closes", ()):
            fh.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if unknown := set(region) - set(self.axes):
            raise ValueError(f"region names axes {sorted(unknown)}; this array's axes are {self.axes}")
        index = {a: region.get(a, slice(None)) for a in self.axes}
        at = {a: _indices(index[a], n, a) for a, n in zip(self.axes, self.shape)}
        frames, channels, planes = (at.get(a, range(1)) for a in "tcz")
        rows, cols = at["y"], at["x"]
        out = np.zeros((len(frames), len(channels), len(planes), len(rows), len(cols)), self.dtype)
        if out.size:
            h, step = self._h, self._lay.step
            lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
            row = h.nx * h.dtype.itemsize
            band = (hi - lo) * row                   # rows lo..hi of one section
            pick = np.ix_(np.asarray(rows) - lo, np.asarray(cols))
            # where each section asked for goes in `out` and where its rows are in the file, in file order: a
            # deflated member is inflated forwards once, and sections whose rows follow one another closely (whole
            # planes, or the planes of one frame) are one read
            wanted = sorted((h.data + ((t * step["t"] + c * step["w"] + z * step["z"]) * h.ny + lo) * row, (i, j, k))
                            for i, t in enumerate(frames) for j, c in enumerate(channels)
                            for k, z in enumerate(planes))
            runs: list[list[tuple[int, tuple[int, int, int]]]] = []
            for start, place in wanted:
                if runs and start - (runs[-1][-1][0] + band) < BLOCK and start + band - runs[-1][0][0] <= JOIN:
                    runs[-1].append((start, place))
                else:
                    runs.append([(start, place)])
            with self._lock:
                for run in runs:
                    first, length = run[0][0], run[-1][0] + band - run[0][0]
                    block = _read_at(self._fh, first, length)
                    if len(block) != length:
                        raise OSError(f"bytes {first}..{first + length} of the file: got {len(block)} of {length}")
                    for start, place in run:
                        out[place] = np.frombuffer(block, h.dtype, (hi - lo) * h.nx, start - first).reshape(
                            hi - lo, h.nx)[pick]
        present = {"t": "t" in self.axes, "c": "c" in self.axes, "z": "z" in self.axes, "y": True, "x": True}
        return out[tuple((slice(None) if isinstance(index[a], slice) else 0) if present[a] else 0 for a in "tczyx")]


def _whole(value: object, name: str, least: int, meaning: str) -> int | None:
    if value is None or (isinstance(value, int) and not isinstance(value, bool) and value >= least):
        return value
    raise ValueError(f"{name} must be a whole number >= {least} ({meaning}), got {value!r}")


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file per array, a whole time series in one file, got {len(src.urls)} "
                         "urls; bind each file as its own array")
    timepoints = _whole(src.params.get("timepoints"), "timepoints", 1,
                        "the time points the file's sections hold, where its header does not say")
    sequence = src.params.get("sequence")
    if sequence is not None and sequence not in SEQUENCES:
        raise ValueError(f"sequence must be one of {', '.join(SEQUENCES)} (the order z positions, time points and "
                         f"wavelengths interleave in, the fastest first), got {sequence!r}")
    f = _file(io, _one_file(io, src.urls[0]))
    try:
        return _Series(f, timepoints, sequence)
    except BaseException:
        for fh in f.closes:
            fh.close()
        raise
