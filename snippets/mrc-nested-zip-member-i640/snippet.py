"""One MRC volume that is a member of a zip, where that zip is itself a member of another zip: the url is
`<outer zip url>::<inner zip member>` and `params.member` names the MRC in the inner zip.

A stored inner zip is read by range inside the outer one, so only the member asked for is fetched, not the inner
zip (2 GB in the example). The MRC in it is usually deflated. A deflate stream has no index and nothing may be
written beside `io`'s staging, so the member is read in place: the stream is inflated forwards, a copy of the
inflater's state is kept every few MiB, and a later read starts from the copy before the bytes it needs. Opening
the array inflates the header only; a plane costs the packed bytes up to it once, and the inflated volume is never
held in memory. A stored member is read at its offset, rows of a plane at a time. A deflated inner zip is staged
whole with `io.fetch`.

The 1024-byte header is parsed here. It is an MRC2014 header or the DeltaVision/Priism variant of it (the id
-16224 at byte 96), which light microscopes write: there bytes 40-51 are the pixel spacing in micrometres, not a
cell in angstroms. `phases` reads the raw data of structured illumination, where every z plane is stored as
several sections, one per phase of the pattern, as `czyx` with the phases as c.

Without `member`, or with one the zip does not hold, the error lists the inner zip's MRC files with their sizes."""
import io as stdio
import struct
import threading
import zipfile
import zlib
from bisect import bisect_right
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "mrc-nested-zip-member-i640"
MODES = {0: "i1", 1: "i2", 2: "f4", 6: "u2", 12: "f2"}   # MRC2014 mode -> dtype (mode 0 is signed)
IMOD_STAMP = 1146047817     # "IMOD" as an int32 at byte 152; imodFlags at 156
IMOD_SIGNED_BYTES = 1       # imodFlags bit 0: mode 0 is stored as value - 128
DV_ID = -16224              # int16 at byte 96 of a DeltaVision/Priism header (0xc0a0)
DV_ORDER = {0: "z, then time, then wavelength", 1: "wavelength, then z, then time",
            2: "z, then wavelength, then time"}          # int16 at byte 182: which index runs fastest
MRC_SUFFIXES = (".mrc", ".mrcs", ".rec", ".map", ".st", ".ali", ".dv")
READ = 1 << 14      # packed bytes of a deflated member given to the inflater at a time
BLOCK = 1 << 20     # inflated bytes taken from it at a time
STEP = 1 << 21      # inflated bytes between two kept inflater states ...
MARKS = 1024        # ... or more, so that a member of any length keeps at most this many
FIRST = 1 << 18     # packed bytes read from the zip where a pass starts (an open needs the MRC header and no more)
RUN = 1 << 23       # ... and each time it goes on from there: `io` asks a server for a run of this length at once
SHOWN = 40          # names quoted in an error that lists what a zip holds
METHODS = {zipfile.ZIP_STORED: "stored", zipfile.ZIP_DEFLATED: "deflate", 9: "deflate64", 12: "bzip2",
           14: "lzma", 93: "zstd", 95: "xz", 99: "AES-encrypted"}


class _Part(stdio.RawIOBase):
    """Bytes [offset, offset + length) of a seekable file as a file of its own. The place in the base file is set
    before every read, so the zip's directory and its members share one base."""

    def __init__(self, base: BinaryIO, offset: int, length: int) -> None:
        self._base, self._offset, self._length, self._pos = base, offset, length, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self._length)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        end = self._length if n is None or n < 0 else min(self._length, self._pos + n)
        if end <= self._pos:
            return b""
        self._base.seek(self._offset + self._pos)
        parts, left = [], end - self._pos
        while left:                         # a raw base may return fewer bytes than asked for
            piece = self._base.read(left)
            if not piece:
                break
            parts.append(piece)
            left -= len(piece)
        data = b"".join(parts)
        self._pos += len(data)
        return data

    def readall(self) -> bytes:
        return self.read(-1)


class _Packed:
    """The packed bytes of a deflated member, handed to an inflater READ at a time and taken from the zip in runs.
    A run that starts somewhere new is FIRST long: opening an array inflates the MRC header and reads no more. A
    run that goes on where the last one ended is RUN long, so a pass over a member read by range costs a request
    for every RUN of it and not one for every block."""

    def __init__(self, part: _Part, length: int) -> None:
        self._part, self._length, self._start, self._run = part, length, 0, b""

    def at(self, pos: int) -> bytes:
        """Up to READ packed bytes from `pos`; none at the member's end."""
        if not self._start <= pos < self._start + len(self._run):
            goes_on = bool(self._run) and pos == self._start + len(self._run)
            self._part.seek(pos)
            self._start, self._run = pos, self._part.read(min(RUN if goes_on else FIRST, self._length - pos))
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
            self._marks.append((c.out, c.fed, d.copy()))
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


def _quote(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f", ... ({len(names) - SHOWN} more)" if len(names) > SHOWN else "")


def _is_mrc(name: str) -> bool:
    base = name.rpartition("/")[2]
    return base.lower().endswith(MRC_SUFFIXES) and not base.startswith("._")   # ._x.mrc: a macOS sidecar


def _offers(z: zipfile.ZipFile) -> str:
    """What a zip holds, for an error: its MRC files first, each with its size, then the other files."""
    files = [i for i in z.infolist() if not i.is_dir()]
    mrcs = sorted((i for i in files if _is_mrc(i.filename)), key=lambda i: i.filename)
    others = sorted((i for i in files if not _is_mrc(i.filename)), key=lambda i: i.filename)
    shown = [f"{i.filename!r} ({i.file_size:,} B)" for i in mrcs]
    out = (f"its MRC files are: {_quote(shown)}" if shown else
           f"it holds no file named {' or '.join('*' + s for s in MRC_SUFFIXES)}")
    if others:
        out += f"; other members: {_quote([repr(i.filename) for i in others])}"
    return out


def _open_zip(url: str, io: IO) -> tuple[BinaryIO, zipfile.ZipFile, bool]:
    """(the zip's bytes, its directory, whether they are read by range) for the zip at `url`, a plain url or
    `<outer zip url>::<inner zip member>`: by range when it can be (a stored inner zip), else staged whole with
    `io.fetch` (a deflated inner zip, a server without Range)."""
    path = url.find("/", url.find("://") + 3)       # as `io` splits: "::" in the path, not in an IPv6 host
    at = url.find("::", path) if path >= 0 else -1
    outer, inner = (url, "") if at < 0 else (url[:at], url[at + 2:])
    if "::" in inner:
        inner, _, rest = inner.partition("::")
        raise ValueError(f"the url names the zip that holds the MRC, '<outer zip url>::<inner zip member>', and "
                         f"params.member names the MRC in it: write the url as {outer}::{inner} and set "
                         f"params.member to {rest!r}; got {url}")
    try:
        try:
            base, ranged = io.open(url), True
        except NeedsFetch:
            base, ranged = open(io.fetch(url), "rb"), False
    except KeyError:
        if not inner:
            raise
        files = [n for n in io.list(outer) if not n.endswith("/")]
        raise ValueError(f"{outer} has no member {inner!r}; it holds: {_quote([repr(n) for n in files])}") from None
    if isinstance(base, stdio.RawIOBase):       # range reads: one buffer of a block serves zipfile's small reads
        base = stdio.BufferedReader(base, 1 << 20)
    else:
        ranged = False                          # a file the cache holds whole
    try:
        return base, zipfile.ZipFile(base), ranged
    except zipfile.BadZipFile as e:
        base.close()
        hint = ("; it looks like the MRC itself: this snippet reads an MRC in a zip in a zip, and an MRC that is a "
                "member of the url's zip is mrc-zip-member-ids-placed-krokicki-286's" if inner and _is_mrc(inner)
                else "")
        raise ValueError(f"{url} is not a zip ({e}); the url names the zip that holds the MRC{hint}") from None


def _member_file(base: BinaryIO, z: zipfile.ZipFile, url: str, member: object) -> tuple[BinaryIO, int, bool]:
    """(the MRC's bytes as a seekable file, their length, whether the member is stored) for the member `member`."""
    if not isinstance(member, str) or member not in z.NameToInfo or z.NameToInfo[member].is_dir():
        said = "is not set" if member is None else f"{member!r} is not a file"
        raise ValueError(f"params.member {said} in {url}; it is the full name of one MRC in that zip, and "
                         f"{_offers(z)}")
    info = z.NameToInfo[member]
    where = f"{url}::{member}"
    if info.flag_bits & 1:
        raise ValueError(f"{where} is encrypted")
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        method = METHODS.get(info.compress_type, "unknown")
        raise ValueError(f"{where} is packed with zip method {info.compress_type} ({method}); this snippet reads "
                         "stored and deflated members")
    base.seek(info.header_offset)
    head = base.read(30)
    if len(head) != 30 or head[:4] != b"PK\x03\x04":
        raise ValueError(f"{where}: no local file header at byte {info.header_offset} of the zip")
    name_len, extra_len = struct.unpack("<2H", head[26:30])
    part = _Part(base, info.header_offset + 30 + name_len + extra_len, info.compress_size)
    if info.compress_type == zipfile.ZIP_STORED:
        return part, info.file_size, True
    return _Inflated(_Packed(part, info.compress_size), info.file_size, info.CRC, where), info.file_size, False


def _byte_order(h: bytes) -> str:
    """`<` or `>`: from MACHST (0x44 little, 0x11 big); a file that leaves it unset (DeltaVision has the origin
    there) is read in the order that gives a mode MRC knows."""
    if h[212] in (0x44, 0x11):
        return "<" if h[212] == 0x44 else ">"
    return next((o for o in "<>" if 0 <= struct.unpack_from(o + "i", h, 12)[0] <= 101), "<")


def _indices(i: int | slice, n: int, axis: str) -> range:
    """The indices along one axis that `i` asks for: a slice as numpy takes it, an int as the one index it names."""
    if isinstance(i, slice):
        return range(n)[i]
    if not -n <= i < n:
        raise IndexError(f"{axis} = {i} is outside the array's {n} along {axis}")
    return range(n)[int(i) % n:int(i) % n + 1]


class _Mrc:
    def __init__(self, fh: BinaryIO, size: int, base: BinaryIO, access: str, where: str, phases: int | None,
                 stack: bool | None) -> None:
        self._fh, self._base, self._where = fh, base, where
        self.access: str = access
        self._lock = threading.Lock()       # the file has one place, and a deflated member one cursor
        fh.seek(0)
        h = fh.read(1024)
        if len(h) < 1024:
            raise ValueError(f"{where} is {len(h)} bytes, too short for an MRC header")
        order = _byte_order(h)
        nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
        mx, my, mz, *cell = struct.unpack_from(order + "3i3f", h, 28)
        maps = struct.unpack_from(order + "3i", h, 64)
        ispg, nsymbt = struct.unpack_from(order + "2i", h, 88)
        dv_id, dv_98 = struct.unpack_from(order + "2h", h, 96)
        stamp, flags = struct.unpack_from(order + "2i", h, 152)
        n1, n2 = struct.unpack_from(order + "2h", h, 164)
        times, sequence = struct.unpack_from(order + "2h", h, 180)
        waves, = struct.unpack_from(order + "h", h, 196)
        doubt = f"; is this an MRC file? Bytes 208-211 are {h[208:212]!r} ('MAP ' in MRC2014) and it starts {h[:8]!r}"
        if min(nx, ny, nz) < 1 or nsymbt < 0:
            raise ValueError(f"{where}: bad MRC header: nx, ny, nz = {nx, ny, nz}, extended header = {nsymbt}{doubt}")
        if mode not in MODES:
            raise ValueError(f"{where}: unsupported MRC mode {mode} (supported: {sorted(MODES)}){doubt}")
        # 0 0 0 is a header that sets no axis order: the format's default, x fastest, as 1 2 3.
        if maps not in ((1, 2, 3), (0, 0, 0)):
            raise ValueError(f"{where}: unsupported axis order mapc/mapr/maps = {maps}, only 1 2 3 (x fastest, z "
                             "slowest) and 0 0 0 (unset, read as 1 2 3)")
        # A DeltaVision/Priism header (what light microscopes and SIM software write) differs from MRC2014 in what
        # this snippet reads of it only by the unit of bytes 40-51 and by the sections of a file being z x
        # wavelengths x times.
        self._dv = dv_id == DV_ID
        if self._dv and (waves > 1 or times > 1):
            raise ValueError(f"{where} is a DeltaVision file of {waves} wavelengths and {times} time points: its "
                             f"{nz} sections are z x wavelength x time ({DV_ORDER.get(sequence, 'order unknown')} "
                             f"fastest to slowest, image sequence {sequence}), and this snippet reads a file of "
                             "one wavelength and one time point")
        # Mode 0 in a file IMOD wrote holds 8-bit data 0..255: as value - 128 when the signed-bytes flag is set, as
        # the value itself when it is clear. Either way the values are uint8. Without the stamp it is MRC2014's int8.
        imod_bytes = mode == 0 and stamp == IMOD_STAMP
        self._flip = 0x80 if imod_bytes and flags & IMOD_SIGNED_BYTES else 0
        self._file_dtype = np.dtype("u1" if imod_bytes else order + MODES[mode])
        self.dtype: np.dtype = self._file_dtype.newbyteorder("=")
        self._nx, self._ny = nx, ny
        self._data = 1024 + nsymbt
        end = self._data + nx * ny * nz * self._file_dtype.itemsize
        if size < end:
            raise ValueError(f"{where} is too short: {size} bytes, the header ({nz} x {ny} x {nx}, mode {mode}, "
                             f"{nsymbt} bytes of extended header) says the data ends at {end}")
        # The raw data of structured illumination: each z plane is stored as several sections, one per phase of the
        # pattern, the phase running fastest. They become c, so z counts planes and its step is the header's. The
        # software that writes such files into a DeltaVision header (the LLS-SIM of the example) puts the phases
        # at byte 164, the directions of the pattern at 166 and the z planes at byte 98; where those three account
        # for the file's sections, with one direction, the header is taken at its word. `phases` overrules it.
        counts = (f"its DeltaVision header says {n1} phases (byte 164), {n2} directions (byte 166) and {dv_98} z "
                  "planes (byte 98)" if self._dv else "its header is not DeltaVision's and says nothing of phases")
        if phases is None:
            phases = n1 if self._dv and n1 > 1 and n2 == 1 and n1 * dv_98 == nz else 1
        elif isinstance(phases, bool) or not isinstance(phases, int) or phases < 1 or nz % phases:
            fits = [p for p in range(1, 10) if nz % p == 0]
            raise ValueError(f"{where}: phases must be a whole number that divides the file's sections, got "
                             f"{phases!r}. It is the number of sections stored for each z plane, one per phase of "
                             f"a structured illumination pattern, the phase running fastest; they become c of a "
                             f"czyx array. The file has {nz} sections of {ny} x {nx} (y, x) and {counts}; of 1..9, "
                             f"{fits} divide {nz}. Leave phases out to take the header's count, and set 1 for the "
                             "sections as they are stored (zyx)")
        self._phases = phases
        if self._phases > 1:
            self.axes, self.shape = "czyx", (self._phases, nz // self._phases, ny, nx)
        else:
            self.axes, self.shape = "zyx", (nz, ny, nx)
        # MRC2014: the cell in angstroms over m samples, n standing in for an unset m; space group 0 marks a stack
        # of independent images, whose z is an index with no step. DeltaVision: the spacing itself, in micrometres
        # (m is 1), and z is a focus step unless the binding says otherwise. 7 significant digits, all a float32
        # holds: 0.0926 um is 92.6 nm, not 92.60000288...
        if stack is not None and not isinstance(stack, bool):
            raise ValueError(f"stack must be true, false or absent (the header decides), got {stack!r}")
        self.stack: bool = (ispg == 0 and not self._dv) if stack is None else stack
        to_nm = 1000.0 if self._dv else 0.1
        step = {a: float(f"{c / (m if m > 0 else 1 if self._dv else n) * to_nm:.7g}")
                for a, c, m, n in zip("xyz", cell, (mx, my, mz), (nx, ny, nz))}
        spatial = "xy" if self.stack else "xyz"
        self.voxel_size_nm: dict[str, float] | None = (
            {a: step[a] for a in spatial} if all(0 < step[a] < float("inf") for a in spatial) else None)

    def __del__(self) -> None:      # the harness never closes arrays; the zip's handle goes with the array
        base = getattr(self, "_base", None)
        if base is not None:
            base.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if unknown := set(region) - set(self.axes):
            raise ValueError(f"region names axes {sorted(unknown)}; this array's axes are {self.axes}")
        index = [region.get(a, slice(None)) for a in self.axes]
        single = [not isinstance(i, slice) for i in index]
        *outer, rows, cols = (_indices(i, n, a) for i, n, a in zip(index, self.shape, self.axes))
        out = np.zeros(tuple(len(r) for r in (*outer, rows, cols)), self.dtype)
        if out.size:
            # where each plane asked for goes in `out`, and the section of the file it is; read in file order, so
            # that a deflated member is inflated forwards once
            if len(outer) == 2:
                wanted = [((i, j), z * self._phases + c) for i, c in enumerate(outer[0]) for j, z in enumerate(outer[1])]
            else:
                wanted = [((j,), z) for j, z in enumerate(outer[0])]
            lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
            row = self._nx * self._file_dtype.itemsize
            pick = np.ix_(np.asarray(rows) - lo, np.asarray(cols))
            with self._lock:
                for place, k in sorted(wanted, key=lambda w: w[1]):
                    self._fh.seek(self._data + (k * self._ny + lo) * row)     # rows lo..hi of section k: one read
                    block = self._fh.read((hi - lo) * row)
                    if len(block) != (hi - lo) * row:
                        raise OSError(f"{self._where}: section {k}: got {len(block)} bytes of rows {lo}..{hi}, "
                                      f"expected {(hi - lo) * row}")
                    values = np.frombuffer(block, self._file_dtype).reshape(hi - lo, self._nx)[pick]
                    out[place] = values ^ np.uint8(self._flip) if self._flip else values
        return out[tuple(0 if one else slice(None) for one in single)]


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one MRC: one url, the zip that holds it, and params.member; got "
                         f"{len(src.urls)} urls")
    url = src.urls[0]
    base, z, ranged = _open_zip(url, io)
    try:
        fh, size, stored = _member_file(base, z, url, src.params.get("member"))
        # rows of a stored member of a zip read by range cost their own bytes; anything else costs the file, or
        # the part of it before the plane
        return _Mrc(fh, size, base, "chunk" if ranged and stored else "file", f"{url}::{src.params['member']}",
                    src.params.get("phases"), src.params.get("stack"))
    except BaseException:
        base.close()
        raise
