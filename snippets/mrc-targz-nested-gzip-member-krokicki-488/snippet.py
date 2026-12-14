"""One MRC volume that is a member of a gzip-compressed tar archive (`tomos.tar.gz` holding `a/tomo.mrc`), as
`zyx`, where the tar may lie under more than one gzip layer: a `tar.gz` that was gzipped again is read like a plain
one. For a member of any size: neither the archive, nor a layer of it, nor the member is ever held in memory or
written anywhere.

A gzip stream has no index and starts only at its first byte. This snippet builds the index while it reads, one
per layer: as a layer is inflated it keeps the inflater's state (zlib's `copy()`, about 40 kB: the 32 kB window and
the bit position) every 8 MiB of inflated bytes, with the offset the state stands at in the bytes the layer reads.
The first layer reads the archive through `io.open` (range requests in `io`'s 1 MiB blocks, cached by `io`, counted
against the job's cap); every further layer reads the inflated bytes of the layer before it. A read of rows that
lie behind a kept state starts from the nearest one before them, so it inflates 8 MiB per layer at most; rows that
lie ahead of every state extend the indexes up to them, and nothing behind the last row read is asked for.

How many layers there are is read from the file: a layer whose inflated bytes start as a gzip stream, and not as a
tar header, is inflated again.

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
from typing import Any, BinaryIO, NamedTuple, Protocol

import numpy as np

from mia_harness.api import IO, Array, BudgetExceeded, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "mrc-targz-nested-gzip-member-krokicki-488"
MODES = {0: "i1", 1: "i2", 2: "f4", 6: "u2", 12: "f2"}   # MRC2014 mode -> dtype (mode 0 is signed)
IMOD_STAMP = 1146047817         # "IMOD" as an int32 at byte 152; imodFlags at 156
IMOD_SIGNED_BYTES = 1           # imodFlags bit 0: mode 0 is stored as value - 128
MODES0 = ("uint8",)             # values of the `mode0` param
SUFFIXES = (".mrc", ".rec", ".map")     # what the default member (no params.member) ends in

GZIP = 31                       # zlib wbits: a gzip header and trailer around the deflate stream
MAGIC = b"\x1f\x8b\x08"         # a gzip member starts so: ID1, ID2, CM = deflate
MAX_LAYERS = 4                  # gzip layers around the tar; more is refused
SPACING = 8 << 20               # inflated bytes between two kept inflater states
STEP = 1 << 18                  # compressed bytes handed to zlib in one call
BLOCK = 1 << 20                 # reads of the archive end on a multiple of this: the blocks io caches
MAX_READ = 32 << 20             # the most compressed bytes a layer asks for at once: four 8 MiB range requests
TAR_READ = 1 << 18              # inflated bytes tarfile takes at a time while the member is looked for
NAMES_MAX = 40                  # member names an error lists


class _Bytes(Protocol):
    """Bytes by offset: the archive as stored, or a gzip layer's inflated bytes."""
    what: str       # for error messages
    unit: int       # a read of them ends on a multiple of this

    def read(self, start: int, stop: int, exact: bool = True) -> bytes:
        """Bytes [start, stop). Short at the end when not `exact`, an error there otherwise."""


class _File:
    """The archive's bytes as its server stores them."""

    unit = BLOCK    # the blocks io caches

    def __init__(self, io: IO, url: str) -> None:
        self._io, self.what = io, url
        try:
            self._fh: BinaryIO = io.open(url)
        except NeedsFetch:      # a server without Content-Length: the archive has to be staged whole
            self._fh = self._whole()
        self._size = self._fh.seek(0, 2)

    def _whole(self) -> BinaryIO:
        return open(self._io.fetch(self.what), "rb")

    def read(self, start: int, stop: int, exact: bool = True) -> bytes:
        if stop > self._size:
            if exact:
                raise ValueError(f"{self.what} is {self._size} bytes, bytes up to {stop} are wanted")
            stop = self._size
        if stop <= start:
            return b""
        self._fh.seek(start)
        try:
            data = self._fh.read(stop - start)
        except NeedsFetch:      # a server that answers a range request with the whole file: staged whole, once
            self._fh = self._whole()
            self._fh.seek(start)
            data = self._fh.read(stop - start)
        if len(data) != stop - start:
            raise ValueError(f"{self.what}: {len(data)} bytes read at {start}, {stop - start} asked for")
        return data


class _State(NamedTuple):
    """A point a gzip stream can be inflated from."""
    out: int        # inflated bytes before it
    at: int         # offset of the next compressed byte, in the bytes the layer reads
    z: Any          # a zlib decompress object standing there; copied before use, never advanced


class _Gzip:
    """The inflated bytes of a gzip stream, by offset, through an index of inflater states that grows as far as the
    reads go. The stream is the archive (`_File`) or the inflated bytes of another `_Gzip`: a layer under a layer."""
    unit = STEP     # no more of a layer is inflated for the layer above than it takes in one call

    def __init__(self, below: _Bytes, what: str) -> None:
        self._below, self.what = below, what
        self._marks = [_State(0, 0, zlib.decompressobj(GZIP))]   # one per SPACING inflated bytes, as far as read
        self._last = self._marks[0]             # where the latest read ended: the next rows often follow it
        self._end: int | None = None            # the inflated length, once a read has met the stream's end
        self._chunk: tuple[int, bytes] = (0, b"")   # the compressed bytes read last, and their offset

    def _compressed(self, at: int, out: int, stop: int) -> memoryview:
        """Compressed bytes from `at` on, empty at the end of what the layer reads: the rest of the bytes read last
        where `at` lies in them (a read ends inside them, and the next one often goes on from there: asked for
        again, a layer under this one would inflate them a second time), otherwise about as many as the inflated
        bytes up to `stop` take at the ratio seen so far, between one unit of those bytes and MAX_READ, so a far
        target is fetched in few large reads and a near one is not overshot by more than a unit."""
        first, chunk = self._chunk
        if first <= at and at + 2 <= first + len(chunk):    # 2: what tells a further gzip member from padding
            return memoryview(chunk)[at - first:]
        ratio = at / out if out >= SPACING else 1.0
        want = min(max(int((stop - out) * ratio), 1), MAX_READ)
        unit = self._below.unit
        data = self._below.read(at, -(-(at + want) // unit) * unit, exact=False)
        if data:
            self._chunk = (at, data)
        return memoryview(data)

    def read(self, start: int, stop: int, exact: bool = True, ahead: int = 0) -> bytes:
        """Inflated bytes [start, stop). Short at the stream's end when not `exact`, an error there otherwise.
        `ahead`: an offset the caller knows it will read up to after this (the end of a tar member it passes
        over); the compressed bytes are then asked for in reads sized for that, not for [start, stop) alone."""
        if self._end is not None and stop > self._end:
            if exact:
                raise ValueError(f"{self.what} inflates to {self._end} bytes, {stop} are wanted")
            stop = self._end
        if stop <= start:
            return b""
        marks = self._marks
        state = marks[bisect.bisect_right(marks, start, key=lambda m: m.out) - 1]
        if state.out < self._last.out <= start:
            state = self._last
        out, at, z = state.out, state.at, state.z.copy()
        buf, i, dry, kept = memoryview(b""), 0, False, []     # dry: the bytes this layer reads have ended at `at`
        far = max(stop, ahead)
        while out < stop:
            if i >= len(buf) and not dry:
                buf, i = self._compressed(at, out, far), 0
                dry = not len(buf)
            piece = buf[i:i + STEP]
            # up to the next of: the first byte wanted, the last, a multiple of SPACING (where a state is kept)
            limit = min(stop if out >= start else start, (out // SPACING + 1) * SPACING) - out
            try:
                data = z.decompress(piece, limit)
            except zlib.error as e:
                raise ValueError(f"{self.what}: not a gzip stream at byte {at} of {self._below.what} "
                                 f"({out} bytes inflated before it): {e}") from None
            used = len(piece) - len(z.unused_data if z.eof else z.unconsumed_tail)
            if out >= start:
                kept.append(data)
            i, at, out = i + used, at + used, out + len(data)
            if z.eof:   # the end of one gzip member; a gzip file may hold several, one after another
                if len(buf) - i < 2 and not dry:
                    buf, i = self._compressed(at, out, far), 0
                    dry = not len(buf)
                if bytes(buf[i:i + 2]) != MAGIC[:2]:        # nothing, or padding that is no gzip member
                    self._end = out
                    break
                z = zlib.decompressobj(GZIP)
            elif not data and not used and dry:
                raise ValueError(f"{self.what} is cut short: the {at} bytes of {self._below.what} inflate to "
                                 f"{out}, and the stream has not ended")
            if out % SPACING == 0 and out > marks[-1].out:
                marks.append(_State(out, at, z.copy()))
        else:
            self._last = _State(out, at, z)
        if out < stop and exact:
            raise ValueError(f"{self.what} inflates to {out} bytes, {stop} are wanted")
        return b"".join(kept)


def _tar_header(block: bytes) -> bool:
    """Whether these 512 bytes are a tar header: its checksum field holds the sum of the block's bytes, the field
    itself counted as spaces (as unsigned bytes, or as signed ones in the tars of some old systems)."""
    if len(block) < 512:
        return False
    try:
        stated = int(block[148:156].strip(b" \0") or b"x", 8)
    except ValueError:
        return False
    rest = block[:148] + block[156:512]
    return stated in (sum(rest) + 256, sum(struct.unpack("504b", rest)) + 256)


def _layers(io: IO, url: str) -> tuple[_Gzip, int]:
    """The gzip layer whose inflated bytes are the tar, and how many layers lie around it: each layer whose
    inflated bytes start as a gzip stream themselves (and not as a tar header) is inflated again."""
    gz, n = _Gzip(_File(io, url), f"the gzip stream of {url}"), 1
    while True:
        head = gz.read(0, 512, exact=False)
        if not head.startswith(MAGIC) or _tar_header(head):
            return gz, n
        if n == MAX_LAYERS:
            raise ValueError(f"{url}: {n} gzip layers inflated and the bytes under them are a gzip stream again; "
                             f"this snippet reads a tar under at most {MAX_LAYERS}")
        n += 1
        gz = _Gzip(gz, f"gzip layer {n} of {url} (the stream that its first {n - 1} inflate to)")


class _Forward:
    """The inflated archive as the forward-only file that tarfile's stream mode reads. tarfile passes over a
    member in reads of TAR_READ bytes; `ahead` is where the member it is passing ends, so that the compressed bytes
    under it are asked for in a few large reads and not one block for each."""

    def __init__(self, gz: _Gzip) -> None:
        self._gz, self._pos, self.ahead = gz, 0, 0

    def read(self, n: int) -> bytes:
        data = self._gz.read(self._pos, self._pos + n, exact=False, ahead=self.ahead)
        self._pos += len(data)
        return data


def _name(name: str) -> str:
    """A member name as it is compared: `./a/tomo.mrc` and `a/tomo.mrc` are one member."""
    return posixpath.normpath(name)


def _listed(seen: list[str]) -> str:
    return (", ".join(seen[:NAMES_MAX]) + (f", ... ({len(seen)} in all)" if len(seen) > NAMES_MAX else "")) or "none"


def _find(gz: _Gzip, where: str, layers: int, member: str | None) -> tarfile.TarInfo:
    """The tar header of the member to read: the first regular member that `member` names (its name, or an fnmatch
    pattern), or without it the first one ending in SUFFIXES. The archive is inflated up to that header and no
    further; only an archive without such a member is inflated to its end, and the error then lists what it holds.
    A walk that the job's byte cap ends says which members it passed before."""
    want = None if member is None else _name(member)
    asked = f"no member {member!r}" if member is not None else f"no member ending in {SUFFIXES}"
    seen: list[str] = []
    stream = _Forward(gz)
    try:
        with tarfile.open(fileobj=stream, mode="r|", bufsize=TAR_READ) as tar:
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
                    stream.ahead = info.offset_data + info.size     # passed over: the walk reads on to its end
    except tarfile.TarError as e:
        raise ValueError(f"{where}: its {layers} gzip layer{'s' * (layers > 1)} do{'es' * (layers == 1)} not hold "
                         f"a tar archive this snippet can walk: {e}") from None
    except BudgetExceeded as e:     # still the cap's error, with what the walk learned: the next binding needs it
        raise BudgetExceeded(f"{e}; reached while the tar in {where} was walked for its members (a member costs "
                             f"every compressed byte before it). It has {asked} among the {len(seen)} files before "
                             f"that point: {_listed(seen)}") from None
    raise ValueError(f"{where} has {asked}; set params.member to one of its {len(seen)} files: {_listed(seen)}")


class _Mrc:
    axes = "zyx"

    def __init__(self, gz: _Gzip, where: str, layers: int, member: str | None, mode0: str | None) -> None:
        info = _find(gz, where, layers, member)
        self._gz, self._where = gz, f"{where} member {info.name}"
        self.gzip_layers = layers                   # 1 for a plain tar.gz, 2 for one that was gzipped again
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
        raise ValueError(f"{NAME} reads one member of one archive, got {len(src.urls)} urls")
    url, member, mode0 = src.urls[0], src.params.get("member"), src.params.get("mode0")
    if "::" in url[url.find("/", url.find("://") + 3):]:
        raise ValueError(f"{url}: the url is the archive's own; name the member with params.member "
                         "(io reads `::` as a zip member)")
    if member is not None and not (isinstance(member, str) and member):
        raise ValueError(f"params.member must be the member's name in the archive or a pattern for it, got {member!r}")
    if mode0 is not None and mode0 not in MODES0:
        raise ValueError(f"params.mode0 must be one of {MODES0} or absent, got {mode0!r}")
    gz, layers = _layers(io, url)
    return _Mrc(gz, url, layers, member, mode0)
