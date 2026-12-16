"""One NIfTI-1 volume that is a member of a tar.gz archive at a plain URL, as `zyx` in the file's own voxel
order: a gzip-compressed member (`.nii.gz`: gzip inside tar inside gzip) or a plain one (`.nii`), chosen by name,
by pattern or by the time point in its name (`..._t032.nii.gz`). Neither the archive nor the member is ever held
in memory or written anywhere.

A gzip stream has no index and starts only at its first byte. Each of the two streams here builds its own index
while it is read: as it is inflated it keeps the inflater's state (zlib's `copy()`, about 40 kB: the 32 kB window
and the bit position) every 8 MiB of inflated bytes, with the offset in the bytes below it that the state stands
at. The member's stream takes its compressed bytes by offset from the inflated archive, and the archive's from
`io.open` (range requests in `io`'s 1 MiB blocks, cached by `io`, counted against the job's cap). A read of rows
that lie behind a kept state starts both streams from their nearest state before them, so it inflates 8 MiB a
stream at most; rows ahead of every state extend the indexes up to them, and nothing behind the last row read is
asked for.

The 348-byte NIfTI-1 header is parsed here (no nibabel). The header's unit for pixdim is not taken on trust: the
voxel size is reported only in the unit the binding gives (`pixdim_unit`).

A figshare file may be bound by its address on figshare's web host, `https://figshare.com/ndownloader/files/<id>`
(a binding's urls are on the record's hosts, and a figshare record's is `figshare.com`). That host answers a
client that runs no JavaScript with its firewall's challenge, an empty 202, and not the file: the address is
asked once, and where it does not give a gzip file the same file id is read from figshare's download host,
`https://ndownloader.figshare.com/files/<id>`.
"""
import bisect
import math
import posixpath
import re
import struct
import tarfile
import threading
import weakref
import zlib
from fnmatch import fnmatchcase
from typing import Any, BinaryIO, NamedTuple, Protocol

import numpy as np

from mia_harness.api import IO, Array, BudgetExceeded, HostNotAllowed, NeedsFetch, Source

SPEC_VERSION = 1
NAME = "nifti-targz-member-i641"

HEADER = 348
# NIfTI-1 datatype code -> numpy type; RGB (128, 2304), complex (32, 1792, 2048), binary (1) and float128 are refused
DATATYPES = {2: "u1", 4: "i2", 8: "i4", 16: "f4", 64: "f8", 256: "i1", 512: "u2", 768: "u4", 1024: "i8", 1280: "u8"}
UNIT_CODES = {0: "not stated", 1: "m", 2: "mm", 3: "um"}        # xyzt_units & 7
UNIT_NM = {"m": 1e9, "mm": 1e6, "um": 1e3}                      # values of the `pixdim_unit` param
SUFFIXES = (".nii.gz", ".nii")          # what a member this snippet reads ends in (compared in lower case)
# the time point of a member: the digits of `t<digits>` at the end of its name, `t` not inside a word
TIMEPOINT = re.compile(r"(?<![a-z0-9])t(\d+)\.nii(?:\.gz)?$", re.IGNORECASE)

GZIP = 31                       # zlib wbits: a gzip header and trailer around the deflate stream
MAGIC = b"\x1f\x8b\x08"         # how a gzip stream starts: the magic and the one method there is (deflate)
SPACING = 8 << 20               # inflated bytes between two kept inflater states, in either stream
STEP = 1 << 18                  # compressed bytes handed to zlib in one call
BLOCK = 1 << 20                 # compressed reads end on a multiple of this: the blocks io caches
MAX_READ = 32 << 20             # the most compressed bytes asked for at once: four 8 MiB range requests side by side
NAMES_MAX = 40                  # member names an error lists

# A figshare file on figshare's web host, and the same file (the id is figshare's own, one per file) on its download
# host: the address figshare's API gives as the file's download_url
FIGSHARE_FILE = re.compile(r"https://(?:www\.)?figshare\.com/ndownloader/files/(\d+)")
FIGSHARE_WEB = re.compile(r"https?://(?:www\.)?figshare\.com(?:[/?#]|$)")        # anything else there: refused
FIGSHARE_DOWNLOAD = "https://ndownloader.figshare.com/files/{}"


class _Bytes(Protocol):
    """Bytes by offset: the archive as its server stores it, what it inflates to, a member of it, or what a
    gzip member inflates to."""
    what: str       # for error messages

    def read(self, start: int, stop: int) -> bytes: ...     # [start, stop), short only at the end of the bytes


class _Stored:
    """The archive's own bytes, through io."""

    def __init__(self, io: IO, url: str) -> None:
        self._io, self._url, self.what = io, url, url
        try:
            self._fh: BinaryIO = io.open(url)
        except NeedsFetch:      # a server without Content-Length: the archive has to be staged whole
            self._fh = self._whole()
        self.size = self._fh.seek(0, 2)

    def _whole(self) -> BinaryIO:
        return open(self._io.fetch(self._url), "rb")

    def read(self, start: int, stop: int) -> bytes:
        stop = min(stop, self.size)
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
            raise ValueError(f"{self._url}: {len(data)} bytes read at {start}, {stop - start} asked for")
        return data


class _Window:
    """The bytes of one tar member: `size` bytes of `below` from `start`."""

    def __init__(self, below: _Bytes, start: int, size: int, what: str) -> None:
        self._below, self._start, self._size, self.what = below, start, size, what

    def read(self, start: int, stop: int) -> bytes:
        stop = min(stop, self._size)
        return self._below.read(self._start + start, self._start + stop) if stop > start else b""


class _State(NamedTuple):
    """A point a gzip stream can be inflated from."""
    out: int        # inflated bytes before it
    at: int         # offset, in the bytes the stream is read from, of the next compressed byte
    z: Any          # a zlib decompress object standing there; copied before use, never advanced


class _Inflated:
    """What the gzip stream held by `below` inflates to, by offset, through an index of inflater states that
    grows as far as the reads go. `below` is the archive (the outer stream) or a member of what the archive
    inflates to (the inner one)."""

    def __init__(self, below: _Bytes, what: str) -> None:
        self._below, self.what = below, what
        self._lock = threading.Lock()           # one read at a time: arrays of one archive share its stream
        self._marks = [_State(0, 0, zlib.decompressobj(GZIP))]   # one per SPACING inflated bytes, as far as read
        self._last = self._marks[0]             # where the latest read ended: the next rows often follow it
        self._end: int | None = None            # the inflated length, once a read has met the stream's end
        self._held: tuple[int, bytes, bool] = (0, b"", False)   # the compressed bytes last taken from below

    def _compressed(self, at: int, out: int, stop: int, missed: int) -> tuple[memoryview, bool, int]:
        """Compressed bytes from `at` on, whether they are the last there are, and `missed` for the next call of
        the same read. As many as the inflated bytes up to `stop` take at the ratio seen so far, between one
        block and MAX_READ: a far target is fetched in few large reads, and a near one is not overshot by more
        than a block. The ratio so far says little where it changes (the empty planes at the start of a label
        volume deflate to a thousandth, the planes behind them to much more), and a block at a time would be a
        request a block: a read whose estimate fell short (`missed`, the bytes it took) takes twice that next,
        so a read asks for at most twice the compressed bytes it needed. Before a block is inflated there is no
        ratio, and one block is taken to see it. What the last read took and did not use is used first: the
        planes of a label volume are a few kB each, and the stream below would inflate up to SPACING again to
        hand over the same block."""
        held_at, held, held_dry = self._held
        if held_at <= at < held_at + len(held):
            return memoryview(held)[at - held_at:], held_dry, missed
        guess = int((stop - out) * at / out) if out >= BLOCK else 1
        want = min(max(guess, 2 * missed, 1), MAX_READ)
        end = -(-(at + want) // BLOCK) * BLOCK
        data = self._below.read(at, end)
        self._held = (at, data, len(data) < end - at)
        return memoryview(data), len(data) < end - at, len(data) if guess < MAX_READ and out >= BLOCK else missed

    def read(self, start: int, stop: int) -> bytes:
        """Inflated bytes [start, stop), short only where the stream ends before `stop`. A stream that is cut
        short gives the bytes before the cut, and raises when asked for bytes from the cut on."""
        with self._lock:
            return self._read(start, stop)

    def _read(self, start: int, stop: int) -> bytes:
        if self._end is not None:
            stop = min(stop, self._end)
        if stop <= start:
            return b""
        marks = self._marks
        state = marks[bisect.bisect_right(marks, start, key=lambda m: m.out) - 1]
        if state.out < self._last.out <= start:
            state = self._last
        out, at, z = state.out, state.at, state.z.copy()
        buf, i, dry, missed = memoryview(b""), 0, False, 0      # dry: nothing compressed lies behind buf
        kept: list[bytes] = []
        while out < stop:
            if i >= len(buf) and not dry:
                (buf, dry, missed), i = self._compressed(at, out, stop, missed), 0
            piece = buf[i:i + STEP]
            # up to the next of: the first byte wanted, the last, a multiple of SPACING (where a state is kept)
            limit = min(stop if out >= start else start, (out // SPACING + 1) * SPACING) - out
            try:
                data = z.decompress(piece, limit)
            except zlib.error as e:
                raise ValueError(f"{self.what}: not a gzip stream at byte {at} "
                                 f"({out} bytes inflated before it): {e}") from None
            used = len(piece) - len(z.unused_data if z.eof else z.unconsumed_tail)
            if out >= start:
                kept.append(data)
            i, at, out = i + used, at + used, out + len(data)
            if z.eof:   # the end of one gzip member; a gzip file may hold several, one after another
                if len(buf) - i < 2 and not dry:
                    (buf, dry, missed), i = self._compressed(at, out, stop, missed), 0
                if bytes(buf[i:i + 2]) != MAGIC[:2]:        # nothing, or padding that is no gzip member
                    self._end = out
                    break
                z = zlib.decompressobj(GZIP)
            elif not data and not used and dry and i >= len(buf):
                if out > start:     # the bytes before the cut are good: the read that starts at the cut fails
                    break
                self._below.read(at, at + 1)    # a stream below that is itself cut short says so here
                raise ValueError(f"{self.what}: the gzip stream is cut short: its {at} bytes inflate to {out}, "
                                 "and the stream has not ended")
            if out % SPACING == 0 and out > marks[-1].out:
                marks.append(_State(out, at, z.copy()))
        else:
            self._last = _State(out, at, z)
        return b"".join(kept)


class _Seekable:
    """The inflated archive as the seekable file tarfile walks: a seek costs nothing, and the read behind it
    inflates up to its bytes. So tarfile, which reads a member's 512-byte header and seeks past its data, has
    the data of a member that is not wanted inflated in one pass of large compressed reads, and never returned."""

    def __init__(self, gz: _Inflated) -> None:
        self._gz, self._pos = gz, 0

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        if whence != 0 or pos < 0:
            raise OSError(f"seek({pos}, {whence}): only a position from the start is taken")
        self._pos = pos
        return pos

    def read(self, n: int) -> bytes:
        data = self._gz.read(self._pos, self._pos + n)
        self._pos += len(data)
        return data


class _Archive:
    """One tar.gz: what it inflates to, and the tar members walked so far. The arrays a job opens on one archive
    (several time points, in any order) share it, so its index of inflater states and its member headers are
    built once: a second member costs the walk from the furthest header seen, not from the archive's start."""

    def __init__(self, io: IO, url: str) -> None:
        stored = _start(io, url)
        self.url = url                          # the bound url, as errors name the archive
        self.gz = _Inflated(stored, f"{stored.what} (the archive's gzip stream)")
        self.walk = threading.Lock()            # one walk of the tar at a time
        self._tar: tarfile.TarFile | None = None

    def members(self) -> tarfile.TarFile:
        """The tar, to iterate: the members read before come first, then the walk goes on where it stopped."""
        if self._tar is None:
            self._tar = tarfile.open(fileobj=_Seekable(self.gz), mode="r:")
        return self._tar


def _start(io: IO, url: str) -> _Stored:
    """The archive's bytes, which start a gzip stream. The bound `url` is the archive's own address, or a figshare
    file's address on figshare's web host. That one is asked first, as it is given: it is the url the harness
    records as the array's source, and it is read where it gives the archive. Where it gives no gzip file
    (figshare's firewall answers a client that runs no JavaScript with a challenge: an empty 202), the same file
    id is read from figshare's download host. An error of the job's own limits is not caught."""
    file = FIGSHARE_FILE.fullmatch(url)
    if file is None and FIGSHARE_WEB.match(url):
        raise ValueError(f"{url}: on figshare's web host only a file's address is taken, "
                         "https://figshare.com/ndownloader/files/<file id>: an article's page lists its files to "
                         "a browser only. The file id is the number at the end of the file's download address "
                         "(https://ndownloader.figshare.com/files/<file id>, taken too where the record's hosts "
                         "include it)")
    not_gzip = (f"a gzip stream starts with {MAGIC.hex()}. This snippet reads a tar inside gzip (.tar.gz), not a "
                "plain .tar, a bare .nii.gz or another compression")
    try:
        stored = _Stored(io, url)
        head = stored.read(0, 8)
        if head[:3] == MAGIC:
            return stored
        answer = f"{stored.size} bytes that start with {head.hex() or 'nothing'}"
    except (HostNotAllowed, BudgetExceeded):
        raise
    except Exception as e:
        if file is None:
            raise
        answer = f"{type(e).__name__}: {e}"     # the web host refused: the download host is asked
    if file is None:
        raise ValueError(f"{url}: not a gzip file: {answer}; {not_gzip}")
    download = FIGSHARE_DOWNLOAD.format(file[1])
    stored = _Stored(io, download)
    head = stored.read(0, 8)
    if head[:3] != MAGIC:
        raise ValueError(f"{url}: not a gzip file: figshare's web host answered {answer}, and its download host "
                         f"({download}) {stored.size} bytes that start with {head.hex() or 'nothing'}; {not_gzip}")
    return stored


_ARCHIVES: "weakref.WeakKeyDictionary[IO, dict[str, _Archive]]" = weakref.WeakKeyDictionary()   # per job's io


def _archive(io: IO, url: str) -> _Archive:
    try:
        known = _ARCHIVES.setdefault(io, {})
    except TypeError:       # an io that cannot be a key: nothing is shared
        return _Archive(io, url)
    if url not in known:
        known[url] = _Archive(io, url)
    return known[url]


def _name(name: str) -> str:
    """A member name as it is compared: `./a/vol.nii.gz` and `a/vol.nii.gz` are one member."""
    return posixpath.normpath(name)


def _timepoint(name: str) -> int | None:
    """The time point a member's name carries (`..._t032.nii.gz` is 32), or None."""
    m = TIMEPOINT.search(name)
    return int(m.group(1)) if m else None


def _runs(numbers: list[int]) -> str:
    """Sorted numbers as runs: 3, 5-12, 32."""
    out: list[list[int]] = []
    for n in sorted(set(numbers)):
        if out and n == out[-1][1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in out)


def _find(archive: _Archive, member: str | None, timepoint: int | None) -> tarfile.TarInfo:
    """The tar header of the member to read: the first regular member, in archive order, that ends in SUFFIXES
    and fits what the binding gives: `member` (its name, or an fnmatch pattern) and `timepoint` (the number in its
    name), both when both are given. The archive is inflated up to that header and no further; only an archive
    without such a member is inflated to its end, and the error then lists what it holds. A walk that the job's
    byte cap ends says what it passed before the cap."""
    gz, where = archive.gz, archive.url
    want = None if member is None else _name(member)
    asked = " and ".join(([f"member {member!r}"] if member is not None else [])
                         + ([f"time point {timepoint}"] if timepoint is not None else [])) or f"member ending in {SUFFIXES}"
    seen: list[str] = []
    points: list[int] = []
    doubles = 0     # `._<name>` files passed: named in the error by their number only

    def offered() -> str:
        listed = ", ".join(seen[:NAMES_MAX]) + (f", ... ({len(seen)} in all)" if len(seen) > NAMES_MAX else "")
        times = f"; time points in their names (params.timepoint), in archive order: " \
                f"{', '.join(map(str, points[:NAMES_MAX]))}" \
                f"{f', ... (all: {_runs(points)})' if len(points) > NAMES_MAX else ''}" if points else ""
        apple = f" (and {doubles} AppleDouble `._` files beside them)" if doubles else ""
        return f"{len(seen)} files{apple}: {listed or 'none'}{times}"

    try:
        with archive.walk:
            for info in archive.members():
                name = _name(info.name)
                plain = info.isreg() and not info.issparse()
                if want is not None and name == want and not plain:
                    raise ValueError(f"{where}: member {info.name!r} is not a regular file stored in one piece "
                                     f"(tar type {info.type!r}{', sparse' if info.issparse() else ''}"
                                     f"{', a link to ' + repr(info.linkname) if info.linkname else ''})")
                # `._<name>` beside a file is the AppleDouble record macOS tar adds for it, not the file: only
                # its exact name reads it
                real = not posixpath.basename(name).startswith("._")
                point = _timepoint(name) if real else None
                named = name == want or real and (
                    name.lower().endswith(SUFFIXES) if want is None else fnmatchcase(name, want))
                if plain and named and (timepoint is None or point == timepoint):
                    return info
                if info.isreg() and not real:
                    doubles += 1
                elif info.isreg():
                    seen.append(f"{name} ({info.size} bytes)")
                    if point is not None:
                        points.append(point)
    except tarfile.TarError as e:
        raise ValueError(f"{gz.what}: the gzip stream does not hold a tar archive this snippet can walk: {e}; "
                         f"what it inflates to starts with {gz.read(0, 16).hex()}") from None
    except BudgetExceeded as e:     # the same error, with what the archive showed before the cap
        raise BudgetExceeded(f"{e}; {where}: no {asked} before the job's byte cap: a tar is listed only by walking "
                             f"it, and a member costs every compressed byte before it. Passed before the cap, in "
                             f"archive order, {offered()}") from e
    raise ValueError(f"{where} has no {asked}; set params.member or params.timepoint to one of its {offered()}")


class _Nifti:
    def __init__(self, archive: _Archive, member: str | None, timepoint: int | None, stored_values: bool,
                 pixdim_unit: Any, background: int | None) -> None:
        info = _find(archive, member, timepoint)
        self._where = f"{archive.url} member {info.name}"
        window = _Window(archive.gz, info.offset_data, info.size, self._where)
        # the member's content decides, not its name: a gzip stream (.nii.gz) is inflated, anything else is read
        # as the NIfTI file itself (.nii)
        self._zipped = window.read(0, 3) == MAGIC
        self._bytes_of: _Bytes = _Inflated(window, f"{self._where} (its own gzip stream)") if self._zipped else window
        h = self._bytes_of.read(0, HEADER)
        if len(h) < HEADER:
            raise ValueError(f"{self._where}: {len(h)} bytes{' inflated' if self._zipped else ''}, too short for a "
                             "NIfTI-1 header")
        order = next((o for o in "<>" if struct.unpack_from(o + "i", h, 0)[0] == HEADER), None)
        if order is None:
            two = 540 in (struct.unpack_from("<i", h, 0)[0], struct.unpack_from(">i", h, 0)[0])
            raise ValueError(f"{self._where}: " + ("NIfTI-2 is not supported" if two else
                                                   f"not a NIfTI-1 file (sizeof_hdr): it starts with {h[:8].hex()}"))
        if h[344:348] != b"n+1\0":
            raise ValueError(f"{self._where}: magic {h[344:348]!r}, only single-file NIfTI-1 ('n+1') is read")
        dim = struct.unpack_from(order + "8h", h, 40)
        datatype, bitpix = struct.unpack_from(order + "2h", h, 70)
        pixdim = struct.unpack_from(order + "8f", h, 76)
        vox_offset, slope, inter = struct.unpack_from(order + "3f", h, 108)
        if not 2 <= dim[0] <= 7 or min(dim[1:dim[0] + 1]) < 1:
            raise ValueError(f"{self._where}: bad dim {dim}")
        if any(n != 1 for n in dim[4:dim[0] + 1]):
            raise ValueError(f"{self._where}: dim {dim} has more than x, y, z; time and vector dimensions inside "
                             "one file are not read")
        if datatype not in DATATYPES:
            raise ValueError(f"{self._where}: unsupported datatype {datatype} (supported: {sorted(DATATYPES)})")
        self._stored = np.dtype(order + DATATYPES[datatype])
        if bitpix != self._stored.itemsize * 8:
            raise ValueError(f"{self._where}: bitpix {bitpix} does not fit datatype {datatype}")
        if not math.isfinite(vox_offset) or vox_offset < HEADER + 4 or vox_offset != int(vox_offset):
            raise ValueError(f"{self._where}: bad vox_offset {vox_offset}")
        self._data = int(vox_offset)        # offset of the first voxel in the NIfTI file

        # NIfTI stores x fastest: the file is a C-order (z, y, x) block
        self._n = (dim[3] if dim[0] >= 3 else 1, dim[2], dim[1])
        self.axes = "zyx" if dim[0] >= 3 else "yx"
        self.shape: tuple[int, ...] = self._n if dim[0] >= 3 else self._n[1:]
        need = self._data + math.prod(self._n) * self._stored.itemsize
        if not self._zipped and info.size < need:   # a gzip member says how long it is only at its end
            raise ValueError(f"{self._where}: the member is {info.size} bytes, its header says the data ends at "
                             f"{need}")

        # scl_slope 0 (or not finite) means "no scaling" in the standard; 1, 0 is the identity
        self._scale: tuple[float, float] | None = None
        if not stored_values and math.isfinite(slope) and slope != 0 and (slope, inter) != (1.0, 0.0):
            if not math.isfinite(inter):
                raise ValueError(f"{self._where}: scl_inter {inter} with scl_slope {slope}")
            self._scale = (slope, inter)
        native = self._stored.newbyteorder("=")
        small = native.itemsize <= 2 or native == np.float32
        self.dtype: np.dtype = native if self._scale is None else np.dtype(np.float32 if small else np.float64)
        # the id a label file gives to its background (ASTEC: 1, cells from 2) is returned as 0
        if background is not None and (self.dtype.kind not in "iu" or background > np.iinfo(self.dtype).max):
            raise ValueError(f"{self._where}: params.background is {background}, an id to return as 0, but the "
                             f"values are {self.dtype.name}"
                             + (f" (stored {native.name} with scl_slope {slope}, scl_inter {inter}; stored_values: "
                                "true returns the stored numbers)" if self._scale is not None else "")
                             + "; remove the param or give an id the type holds")
        self._background = background or None       # 0 is already the background

        # pixdim is float32: its shortest decimal (0.3, not 0.30000001192092896)
        zooms = {a: float(str(np.float32(p))) for a, p in zip("xyz", pixdim[1:4])}
        stated = UNIT_CODES.get(h[123] & 7, f"code {h[123] & 7}")
        if pixdim_unit is not None and pixdim_unit not in UNIT_NM:
            raise ValueError(f"{self._where}: params.pixdim_unit must be one of {sorted(UNIT_NM)} or absent (no "
                             f"voxel size reported), got {pixdim_unit!r}. The header's pixdim is x {zooms['x']}, "
                             f"y {zooms['y']}, z {zooms['z']} and its xyzt_units says the unit is {stated}; "
                             f"the volume is {dim[1]} x {dim[2]} x {dim[3]} voxels (x, y, z)")
        self.voxel_size_nm: dict[str, float] | None = None
        if pixdim_unit is not None:
            if not all(math.isfinite(zooms[a]) and zooms[a] > 0 for a in self.axes):
                raise ValueError(f"{self._where}: params.pixdim_unit is {pixdim_unit!r}, but the header's pixdim "
                                 f"(x {zooms['x']}, y {zooms['y']}, z {zooms['z']}) is no voxel size; remove the "
                                 "param")
            self.voxel_size_nm = {a: zooms[a] * UNIT_NM[pixdim_unit] for a in self.axes}
        # a read inflates from the kept state before its rows, SPACING at most: where a plane is no longer than
        # that, the plane is the cheapest unit; a larger plane is read by its rows
        self.access = "plane" if self._n[1] * self._n[2] * self._stored.itemsize <= SPACING else "chunk"

    def _bytes(self, start: int, n: int) -> bytes:
        """`n` bytes of the NIfTI file from `start`: all of them, or an error that says where the file ends."""
        data = self._bytes_of.read(start, start + n)
        if len(data) != n:
            self._bytes_of.read(start + len(data), start + n)     # raises here when a stream is cut, not ended
            raise ValueError(f"{self._where}: the NIfTI file is {start + len(data)} bytes and ends inside the "
                             f"voxel data: bytes {start}..{start + n} are wanted")
        return data

    def _rows(self, k: int, rows: np.ndarray, x: int | slice) -> np.ndarray:
        """Columns `x` of rows `rows` of plane k: one run of bytes from the first row to the last."""
        _, ny, nx = self._n
        if not rows.size:
            return np.empty((0, nx), self.dtype)[:, x]
        lo, hi = int(rows.min()), int(rows.max()) + 1
        row = nx * self._stored.itemsize
        start = self._data + (k * ny + lo) * row
        block = np.frombuffer(self._bytes(start, (hi - lo) * row), self._stored).reshape(hi - lo, nx)
        values = block[rows - lo][:, x].astype(self.dtype)
        if self._background is not None:
            values[values == self._background] = 0
        if self._scale is None:
            return values
        slope, inter = (self.dtype.type(v) for v in self._scale)
        return values * slope + inter

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        nz, ny, nx = self._n
        z, y, x = (region.get(a, slice(None)) if a in self.axes else 0 for a in "zyx")
        planes, rows = np.arange(nz)[z], np.arange(ny)[y]       # an int or a slice each, checked against the shape
        todo, wanted = np.atleast_1d(planes), np.atleast_1d(rows)
        out = np.empty((todo.size, wanted.size) + np.empty((0, nx), self.dtype)[:, x].shape[1:], self.dtype)
        for j in np.argsort(todo, kind="stable"):   # in rising order: each plane continues where the last ended
            out[j] = self._rows(int(todo[j]), wanted, x)
        if rows.ndim == 0:
            out = out[:, 0]
        return out[0] if planes.ndim == 0 else out


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one member of one archive, got {len(src.urls)} urls")
    url, p = src.urls[0], src.params
    member, timepoint, stored = p.get("member"), p.get("timepoint"), p.get("stored_values", False)
    background = p.get("background")
    if "::" in url[url.find("/", url.find("://") + 3):]:
        raise ValueError(f"{url}: the url is the archive's own; name the member with params.member or "
                         "params.timepoint (io reads `::` as a zip member)")
    if member is not None and not (isinstance(member, str) and member):
        raise ValueError(f"params.member must be the member's name in the archive or a pattern for it, got {member!r}")
    if timepoint is not None and (isinstance(timepoint, bool) or not isinstance(timepoint, int) or timepoint < 0):
        raise ValueError("params.timepoint must be the time point as a whole number (32 for a member named "
                         f"..._t032.nii.gz), got {timepoint!r}")
    if not isinstance(stored, bool):
        raise ValueError(f"params.stored_values must be true or false, got {stored!r}")
    if background is not None and (isinstance(background, bool) or not isinstance(background, int) or background < 0):
        raise ValueError("params.background must be the id the file gives to its background, a whole number "
                         f"(1 in an ASTEC segmentation), got {background!r}")
    return _Nifti(_archive(io, url), member, timepoint, stored, p.get("pixdim_unit"), background)
