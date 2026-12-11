"""One MRC volume that is a member of a gzip-compressed tar archive (`tomo.tar.gz` holding `tomo.mrc`), as `zyx`,
for a member of any size: neither the archive nor the member is ever held in memory or written anywhere.

A gzip stream has no index and starts only at its first byte. This snippet builds the index while it reads: as the
stream is inflated it keeps the inflater's state (zlib's `copy()`, about 40 kB: the 32 kB window and the bit
position) every 8 MiB of inflated bytes, with the archive offset the state stands at. A read of rows that lie
behind a kept state starts from the nearest one before them, so it inflates 8 MiB at most; rows that lie ahead of
every state extend the index up to them. The compressed bytes come through `io.open` (range requests in `io`'s
1 MiB blocks, cached by `io`, counted against the job's cap), and nothing behind the last row read is asked for.

The MRC header is parsed here (modes 0, 1, 2, 6, 12; either byte order; extended header skipped), with mode 0 read
as mrc-http-3 reads it: uint8 under the IMOD header stamp, int8 without, `mode0: uint8` for an un-stamped file
whose bytes are unsigned.
"""
import bisect
import posixpath
import struct
import tarfile
import zlib
from fnmatch import fnmatchcase
from typing import Any, BinaryIO, NamedTuple

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MODES = {0: "i1", 1: "i2", 2: "f4", 6: "u2", 12: "f2"}   # MRC2014 mode -> dtype (mode 0 is signed)
IMOD_STAMP = 1146047817         # "IMOD" as an int32 at byte 152; imodFlags at 156
IMOD_SIGNED_BYTES = 1           # imodFlags bit 0: mode 0 is stored as value - 128
MODES0 = ("uint8",)             # values of the `mode0` param
SUFFIXES = (".mrc", ".rec", ".map")     # what the default member (no params.member) ends in

GZIP = 31                       # zlib wbits: a gzip header and trailer around the deflate stream
SPACING = 8 << 20               # inflated bytes between two kept inflater states
STEP = 1 << 18                  # compressed bytes handed to zlib in one call
BLOCK = 1 << 20                 # compressed reads end on a multiple of this: the blocks io caches
MAX_READ = 32 << 20             # the most compressed bytes asked of io at once: four 8 MiB range requests side by side
TAR_READ = 1 << 18              # inflated bytes tarfile takes at a time while the member is looked for
NAMES_MAX = 40                  # member names an error lists


class _State(NamedTuple):
    """A point the gzip stream can be inflated from."""
    out: int        # inflated bytes before it
    at: int         # archive offset of the next compressed byte
    z: Any          # a zlib decompress object standing there; copied before use, never advanced


class _Gzip:
    """The inflated bytes of a gzip file, by offset, through an index of inflater states that grows as far as the
    reads go."""

    def __init__(self, io: IO, url: str) -> None:
        self._io, self._where = io, url
        try:
            self._fh: BinaryIO = io.open(url)
        except NeedsFetch:      # a server without Content-Length: the archive has to be staged whole
            self._fh = self._whole()
        self._size = self._fh.seek(0, 2)
        self._marks = [_State(0, 0, zlib.decompressobj(GZIP))]   # one per SPACING inflated bytes, as far as read
        self._last = self._marks[0]             # where the latest read ended: the next rows often follow it
        self._end: int | None = None            # the inflated length, once a read has met the stream's end

    def _whole(self) -> BinaryIO:
        return open(self._io.fetch(self._where), "rb")

    def _compressed(self, at: int, out: int, stop: int) -> bytes:
        """Archive bytes from `at` on: about as many as the inflated bytes up to `stop` take at the ratio seen so
        far, between one block and MAX_READ, so a far target is fetched in few large reads and a near one is not
        overshot by more than a block."""
        ratio = at / out if out >= SPACING else 1.0
        want = min(max(int((stop - out) * ratio), 1), MAX_READ)
        end = min(self._size, -(-(at + want) // BLOCK) * BLOCK)
        self._fh.seek(at)
        try:
            data = self._fh.read(end - at)
        except NeedsFetch:      # a server that answers a range request with the whole file: staged whole, once
            self._fh = self._whole()
            self._fh.seek(at)
            data = self._fh.read(end - at)
        if len(data) != end - at:
            raise ValueError(f"{self._where}: {len(data)} bytes read at {at}, {end - at} asked for")
        return data

    def read(self, start: int, stop: int, exact: bool = True) -> bytes:
        """Inflated bytes [start, stop). Short at the stream's end when not `exact`, an error there otherwise."""
        if self._end is not None and stop > self._end:
            if exact:
                raise ValueError(f"{self._where}: the gzip stream inflates to {self._end} bytes, {stop} are wanted")
            stop = self._end
        if stop <= start:
            return b""
        marks = self._marks
        state = marks[bisect.bisect_right(marks, start, key=lambda m: m.out) - 1]
        if state.out < self._last.out <= start:
            state = self._last
        out, at, z = state.out, state.at, state.z.copy()
        buf, i, kept = memoryview(b""), 0, []
        while out < stop:
            if i >= len(buf) and at < self._size:
                buf, i = memoryview(self._compressed(at, out, stop)), 0
            piece = buf[i:i + STEP]
            # up to the next of: the first byte wanted, the last, a multiple of SPACING (where a state is kept)
            limit = min(stop if out >= start else start, (out // SPACING + 1) * SPACING) - out
            try:
                data = z.decompress(piece, limit)
            except zlib.error as e:
                raise ValueError(f"{self._where}: not a gzip stream at byte {at} "
                                 f"({out} bytes inflated before it): {e}") from None
            used = len(piece) - len(z.unused_data if z.eof else z.unconsumed_tail)
            if out >= start:
                kept.append(data)
            i, at, out = i + used, at + used, out + len(data)
            if z.eof:   # the end of one gzip member; a gzip file may hold several, one after another
                if len(buf) - i < 2 and at < self._size:
                    buf, i = memoryview(self._compressed(at, out, stop)), 0
                if bytes(buf[i:i + 2]) != b"\x1f\x8b":      # nothing, or padding that is no gzip member
                    self._end = out
                    break
                z = zlib.decompressobj(GZIP)
            elif not data and not used and at >= self._size:
                raise ValueError(f"{self._where}: the gzip stream is cut short: the archive's {self._size} bytes "
                                 f"inflate to {out}, and the stream has not ended")
            if out % SPACING == 0 and out > marks[-1].out:
                marks.append(_State(out, at, z.copy()))
        else:
            self._last = _State(out, at, z)
        if out < stop and exact:
            raise ValueError(f"{self._where}: the gzip stream inflates to {out} bytes, {stop} are wanted")
        return b"".join(kept)


class _Forward:
    """The inflated archive as the forward-only file that tarfile's stream mode reads."""

    def __init__(self, gz: _Gzip) -> None:
        self._gz, self._pos = gz, 0

    def read(self, n: int) -> bytes:
        data = self._gz.read(self._pos, self._pos + n, exact=False)
        self._pos += len(data)
        return data


def _name(name: str) -> str:
    """A member name as it is compared: `./a/tomo.mrc` and `a/tomo.mrc` are one member."""
    return posixpath.normpath(name)


def _find(gz: _Gzip, where: str, member: str | None) -> tarfile.TarInfo:
    """The tar header of the member to read: the first regular member that `member` names (its name, or an fnmatch
    pattern), or without it the first one ending in SUFFIXES. The archive is inflated up to that header and no
    further; only an archive without such a member is inflated to its end, and the error then lists what it holds."""
    want = None if member is None else _name(member)
    seen: list[str] = []
    try:
        with tarfile.open(fileobj=_Forward(gz), mode="r|", bufsize=TAR_READ) as tar:
            for info in tar:
                name = _name(info.name)
                plain = info.isreg() and not info.issparse()
                if want is not None and name == want and not plain:
                    raise ValueError(f"{where}: member {info.name!r} is not a regular file stored in one piece "
                                     f"(tar type {info.type!r}{', sparse' if info.issparse() else ''}"
                                     f"{', a link to ' + repr(info.linkname) if info.linkname else ''})")
                # `._<name>` beside a file is the AppleDouble record macOS tar adds for it, not the file: only
                # its exact name reads it
                real = not posixpath.basename(name).startswith("._")
                if plain and (name == want or real and (
                        name.lower().endswith(SUFFIXES) if want is None else fnmatchcase(name, want))):
                    return info
                if info.isreg():
                    seen.append(f"{name} ({info.size} bytes)")
    except tarfile.TarError as e:
        raise ValueError(f"{where}: the gzip stream does not hold a tar archive this snippet can walk: {e}") from None
    asked = f"no member {member!r}" if member is not None else f"no member ending in {SUFFIXES}"
    listed = ", ".join(seen[:NAMES_MAX]) + (f", ... ({len(seen)} in all)" if len(seen) > NAMES_MAX else "")
    raise ValueError(f"{where} has {asked}; set params.member to one of its {len(seen)} files: {listed or 'none'}")


class _Mrc:
    axes = "zyx"

    def __init__(self, gz: _Gzip, where: str, member: str | None, mode0: str | None) -> None:
        info = _find(gz, where, member)
        self._gz, self._where = gz, f"{where} member {info.name}"
        if info.size < 1024:
            raise ValueError(f"{self._where}: {info.size} bytes, too short for an MRC header")
        h = gz.read(info.offset_data, info.offset_data + 1024)
        order = ">" if h[212] == 0x11 else "<"                     # MACHST: 0x44 little, 0x11 big
        nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
        mx, my, mz, *cell = struct.unpack_from(order + "3i3f", h, 28)
        maps = struct.unpack_from(order + "3i", h, 64)
        (nsymbt,) = struct.unpack_from(order + "i", h, 92)
        stamp, flags = struct.unpack_from(order + "2i", h, 152)
        if mode not in MODES:
            raise ValueError(f"{self._where}: unsupported MRC mode {mode} (supported: {sorted(MODES)}); "
                             f"its first bytes are {h[:16].hex()} and bytes 208..212 {h[208:212]!r} "
                             "('MAP ' in an MRC2014 file)")
        if min(nx, ny, nz) < 1 or nsymbt < 0:
            raise ValueError(f"{self._where}: bad MRC header: n = {nx, ny, nz}, nsymbt = {nsymbt}")
        if maps != (1, 2, 3):
            raise ValueError(f"{self._where}: unsupported axis order mapc/mapr/maps = {maps}, only 1 2 3 is read")
        # Mode 0 in a file IMOD wrote holds 8-bit data 0..255: as value - 128 when the signed-bytes flag is set
        # (IMOD >= 4.2.15, the default), as the value itself when it is clear (older IMOD). Either way the values
        # are uint8, read as unsigned bytes and, for signed storage, with the top bit flipped (= stored + 128).
        # Without the stamp mode 0 is the MRC2014 int8, unless the binding says the bytes are unsigned.
        imod_bytes = mode == 0 and stamp == IMOD_STAMP
        if mode0 is not None and mode != 0:
            raise ValueError(f"{self._where}: mode0: {mode0} is set but the file is MRC mode {mode} "
                             f"({np.dtype(MODES[mode]).name}); remove the param")
        if mode0 is not None and imod_bytes:
            raise ValueError(f"{self._where}: mode0: {mode0} is set but the file has the IMOD stamp (imodFlags "
                             f"{flags}), which already says how its mode 0 bytes are stored; remove the param")
        self._flip = 0x80 if imod_bytes and flags & IMOD_SIGNED_BYTES else 0
        unsigned = imod_bytes or mode0 == "uint8"
        self._file_dtype = np.dtype("u1" if unsigned else order + MODES[mode])
        self.dtype: np.dtype = self._file_dtype.newbyteorder("=")
        self.shape: tuple[int, ...] = (nz, ny, nx)
        self._data = info.offset_data + 1024 + nsymbt       # offset of the first voxel in the inflated archive
        need = 1024 + nsymbt + nx * ny * nz * self.dtype.itemsize
        if info.size < need:
            raise ValueError(f"{self._where}: the member is {info.size} bytes, its header says the data ends at "
                             f"{need} ({nz} x {ny} x {nx} {self.dtype.name} after {1024 + nsymbt} header bytes)")
        # cell is in Å over m samples (MRC2014); fall back to n when m is unset
        n = [m if m > 0 else k for m, k in zip((mx, my, mz), (nx, ny, nz))]
        self.voxel_size_nm: dict[str, float] | None = (
            {a: c / k / 10 for a, c, k in zip("xyz", cell, n)} if all(c > 0 for c in cell) else None)
        # a read inflates from the kept state before its rows, SPACING at most: where a plane is no longer than
        # that, the plane is the cheapest unit; a larger plane is read by its rows
        self.access = "plane" if ny * nx * self.dtype.itemsize <= SPACING else "chunk"

    def _rows(self, k: int, rows: np.ndarray) -> np.ndarray:
        """Rows `rows` of plane k, (len(rows), nx): one run of inflated bytes from the first row to the last."""
        _, ny, nx = self.shape
        if not rows.size:
            return np.empty((0, nx), self.dtype)
        lo, hi = int(rows.min()), int(rows.max()) + 1
        row = nx * self.dtype.itemsize
        start = self._data + (k * ny + lo) * row
        block = np.frombuffer(self._gz.read(start, start + (hi - lo) * row), self._file_dtype).reshape(hi - lo, nx)
        out = block[rows - lo].astype(self.dtype)
        return out ^ np.uint8(self._flip) if self._flip else out

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        nz, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        planes, rows = np.arange(nz)[z], np.arange(ny)[y]       # an int or a slice each, checked against the shape
        todo, wanted = np.atleast_1d(planes), np.atleast_1d(rows)
        out = np.empty((todo.size, wanted.size) + np.empty((0, nx), self.dtype)[:, x].shape[1:], self.dtype)
        for j in np.argsort(todo, kind="stable"):   # in rising order: each plane continues where the last ended
            out[j] = self._rows(int(todo[j]), wanted)[:, x]
        if rows.ndim == 0:
            out = out[:, 0]
        return out[0] if planes.ndim == 0 else out


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"mrc-targz-member-krokicki-161 reads one member of one archive, got {len(src.urls)} urls")
    url, member, mode0 = src.urls[0], src.params.get("member"), src.params.get("mode0")
    if "::" in url[url.find("/", url.find("://") + 3):]:
        raise ValueError(f"{url}: the url is the archive's own; name the member with params.member "
                         "(io reads `::` as a zip member)")
    if member is not None and not (isinstance(member, str) and member):
        raise ValueError(f"params.member must be the member's name in the archive or a pattern for it, got {member!r}")
    if mode0 is not None and mode0 not in MODES0:
        raise ValueError(f"params.mode0 must be one of {MODES0} or absent, got {mode0!r}")
    return _Mrc(_Gzip(io, url), url, member, mode0)
