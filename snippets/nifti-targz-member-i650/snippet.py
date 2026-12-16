"""One single-file NIfTI-1 volume (`.nii.gz` or `.nii`) that is a named member of a tar.gz archive (or of a plain
tar) at a plain URL, as `zyx` in the file's own voxel order (`yx` for a two-dimensional file). Neither the archive
nor the member is fetched whole, held in memory or written anywhere.

A `.nii.gz` in a tar.gz lies under two gzip streams, and a gzip stream has no index and starts only at its first
byte. Each of the two builds its own index while it is read: as it is inflated it keeps the inflater's state
(zlib's `copy()`, about 40 kB: the 32 kB window and the bit position) every 8 MiB of inflated bytes, with the
offset the state stands at in the bytes below. The member's stream takes its compressed bytes by offset from what
the archive's stream inflates to, and that one from `io.open` (range requests in `io`'s blocks, cached by `io`,
counted against the job's cap). A read of rows that lie behind a kept state starts both streams from their nearest
state before them; rows ahead of every state extend the indexes up to them. Nothing behind the last row read is
asked for, so the archive is read at most up to the member's end.

Every url is opened through `io` as it is given, so `io` holds the validators of the url the binding names. A url
`https://figshare.com/ndownloader/files/<id>` is Figshare's file `<id>`; figshare.com answers a client that is no
browser with an empty 202 (an AWS WAF challenge), which `io` can only take for a file of 0 bytes, and where it
does the file is read from Figshare's download host, `https://ndownloader.figshare.com/files/<id>`.

The 348-byte header is parsed here (no nibabel): either byte order, the integer and float datatypes, `scl_slope`
and `scl_inter`, voxel size from `pixdim` and `xyzt_units`. `background` returns the id a label stores for "no
object" (ASTEC: 1) as 0.
"""
import bisect
import math
import posixpath
import re
import struct
import tarfile
import zlib
from fnmatch import fnmatchcase
from typing import Any, BinaryIO, NamedTuple, Protocol

import numpy as np

from mia_harness.api import IO, Array, BudgetExceeded, NeedsFetch, Source

SPEC_VERSION = 1
NAME = "nifti-targz-member-i650"

HEADER = 348                    # a NIfTI-1 header; a single file's voxels start at byte 352 or later
# NIfTI-1 datatype code -> numpy type; RGB (128, 2304), complex (32, 1792, 2048), binary (1) and float128 are refused
DATATYPES = {2: "u1", 4: "i2", 8: "i4", 16: "f4", 64: "f8", 256: "i1", 512: "u2", 768: "u4", 1024: "i8", 1280: "u8"}
UNIT_CODES = {1: "m", 2: "mm", 3: "um"}             # xyzt_units & 7; 0 is "unknown"
UNIT_NM = {"m": 1e9, "mm": 1e6, "um": 1e3}
UNKNOWN = "unknown"             # params.pixdim_unit: the header's unit is not believed, and no voxel size is reported
SUFFIXES = (".nii.gz", ".nii")  # what the default member (no params.member) ends in

GZIP = 31                       # zlib wbits: a gzip header and trailer around the deflate stream
MAGIC = b"\x1f\x8b\x08"         # how a gzip stream starts: the magic and the one method there is (deflate)
SPACING = 8 << 20               # inflated bytes between two kept inflater states, in both streams
STEP = 1 << 18                  # compressed bytes handed to zlib in one call
BLOCK = 1 << 20                 # compressed reads end on a multiple of this: the blocks io caches
MAX_READ = 32 << 20             # the most compressed bytes asked for at once: four 8 MiB range requests side by side
NAMES_MAX = 200                 # member names an error lists

# A Figshare file on figshare.com, the host of a Figshare record's download_url (and so of a binding's urls), and
# the same file on Figshare's download host (the address the issue's report reads these archives at). figshare.com
# answers the file's address there with `202`, `x-amzn-waf-action: challenge` and no body to a client that is no
# browser (seen 2026-12-16): the url is asked first, as every url is (io records a url's validators when it is
# asked, and a crop's provenance is the validators of the binding's urls), and where it gives 0 bytes the file is
# read from the download host.
FIGSHARE = "figshare.com"
FIGSHARE_HOST = re.compile(r"https?://figshare\.com(?::[0-9]+)?(?:[/?#]|$)", re.IGNORECASE)   # any url on it
FIGSHARE_FILE = re.compile(r"https://figshare\.com/ndownloader/files/([0-9]+)")
FIGSHARE_DOWNLOAD = "https://ndownloader.figshare.com/files/{id}"


class _Bytes(Protocol):
    """Bytes by offset: the archive as its server stores it, what a gzip stream inflates to, or a part of either."""
    what: str       # for error messages

    def read(self, start: int, stop: int) -> bytes: ...     # [start, stop), short only at the end of the bytes


class _Stored:
    """The archive's own bytes, through io."""

    def __init__(self, io: IO, url: str, what: str) -> None:
        self._io, self._url, self.what = io, url, what
        try:
            self._fh: BinaryIO = io.open(url)
        except NeedsFetch:      # a server without Content-Length: the archive has to be staged whole
            self._fh = self._whole()
        self._size = self._fh.seek(0, 2)

    def _whole(self) -> BinaryIO:
        return open(self._io.fetch(self._url), "rb")

    def read(self, start: int, stop: int) -> bytes:
        stop = min(stop, self._size)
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


class _Part:
    """`size` bytes of `below` from `offset` on: a member's bytes inside the tar."""

    def __init__(self, below: _Bytes, offset: int, size: int, what: str) -> None:
        self._below, self._offset, self._size, self.what = below, offset, size, what

    def read(self, start: int, stop: int) -> bytes:
        stop = min(stop, self._size)
        return self._below.read(self._offset + start, self._offset + stop) if stop > start else b""


class _State(NamedTuple):
    """A point a gzip stream can be inflated from."""
    out: int        # inflated bytes before it
    at: int         # offset, in the bytes the stream is read from, of the next compressed byte
    z: Any          # a zlib decompress object standing there; copied before use, never advanced


class _Inflated:
    """What the gzip stream held by `below` inflates to, by offset, through an index of inflater states that
    grows as far as the reads go."""

    def __init__(self, below: _Bytes, what: str) -> None:
        self._below, self.what = below, what
        self._marks = [_State(0, 0, zlib.decompressobj(GZIP))]   # one per SPACING inflated bytes, as far as read
        self._last = self._marks[0]             # where the latest read ended: the next rows often follow it
        self._end: int | None = None            # the inflated length, once a read has met the stream's end
        self._held: tuple[int, bytes, bool] = (0, b"", False)    # the compressed bytes last taken from below

    def _compressed(self, at: int, out: int, stop: int, fed: tuple[int, int] | None,
                    least: int = 1) -> tuple[memoryview, bool]:
        """Compressed bytes from `at` on, and whether they are the last there are. Those taken last are kept, and
        given again from `at` where they hold `least` bytes from there or the last there are: the next rows of a
        plane lie in them. Otherwise as many are taken as the inflated bytes up to `stop` need, between one block
        and MAX_READ, so that a far target is fetched in few large reads and a near one is not overshot by more
        than a block and the error of the estimate. The estimate is the ratio of the bytes this read took last
        (`fed`: where they began, compressed and inflated), which is the ratio where the stream now stands: the
        empty planes at the start of a label deflate to a thousandth, the planes behind them to much more. A
        read that has taken none yet uses the ratio of the stream so far. Before a block is inflated there is no
        ratio, and one block is taken to see it."""
        held_at, held, held_dry = self._held
        if held_at <= at and (at + least <= held_at + len(held) or held_dry and at <= held_at + len(held)):
            return memoryview(held)[at - held_at:], held_dry
        if fed is not None and at > fed[0]:
            guess = int((stop - out) * (at - fed[0]) / max(out - fed[1], 1)) + 1
        else:
            guess = int((stop - out) * at / out) + 1 if out >= BLOCK else 1
        end = -(-(at + min(guess, MAX_READ)) // BLOCK) * BLOCK
        data = self._below.read(at, end)
        self._held = (at, data, len(data) < end - at)
        return memoryview(data), len(data) < end - at

    def read(self, start: int, stop: int) -> bytes:
        """Inflated bytes [start, stop), short only where the stream ends before `stop`. A stream that is cut
        short gives the bytes before the cut, and raises when asked for bytes from the cut on."""
        if self._end is not None:
            stop = min(stop, self._end)
        if stop <= start:
            return b""
        marks = self._marks
        state = marks[bisect.bisect_right(marks, start, key=lambda m: m.out) - 1]
        if state.out < self._last.out <= start:
            state = self._last
        out, at, z = state.out, state.at, state.z.copy()
        buf, i, dry = memoryview(b""), 0, False     # dry: nothing compressed lies behind buf
        fed: tuple[int, int] | None = None          # where the bytes in buf began: compressed, inflated
        kept: list[bytes] = []
        while out < stop:
            if i >= len(buf) and not dry:
                (buf, dry), i, fed = self._compressed(at, out, stop, fed), 0, (at, out)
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
                    (buf, dry), i, fed = self._compressed(at, out, stop, fed, 2), 0, (at, out)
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
    """The tar as the seekable file tarfile walks: a seek costs nothing, and the read behind it inflates up to its
    bytes. So tarfile, which reads a member's 512-byte header and seeks past its data, has the data of a member
    that is not wanted inflated in one pass of large compressed reads, and never returned."""

    def __init__(self, tar: _Bytes) -> None:
        self._tar, self._pos = tar, 0

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        if whence != 0 or pos < 0:
            raise OSError(f"seek({pos}, {whence}): only a position from the start is taken")
        self._pos = pos
        return pos

    def read(self, n: int) -> bytes:
        data = self._tar.read(self._pos, self._pos + n)
        self._pos += len(data)
        return data


def _archive(io: IO, url: str) -> _Bytes:
    """The bytes of the tar: what the file's gzip stream inflates to, or the file itself when it is a plain tar.
    The url is opened as it is given; a Figshare file that figshare.com gives 0 bytes of is then read from
    Figshare's download host."""
    file = FIGSHARE_FILE.fullmatch(url)
    if file is None and FIGSHARE_HOST.match(url):
        raise ValueError(f"{url}: not a file of {FIGSHARE}. A Figshare file is https://{FIGSHARE}/ndownloader/files/"
                         "<id>, <id> being the file's number in the article's file listing (the number its download "
                         f"link ends in); where {FIGSHARE} gives no bytes of it, it is read from "
                         f"{FIGSHARE_DOWNLOAD.format(id='<id>')}. An article's page names no file")
    what = url
    stored = _Stored(io, url, what)
    head = stored.read(0, 512)
    if not head and file is not None:
        address = FIGSHARE_DOWNLOAD.format(id=file[1])
        what = f"{url} (0 bytes there: read from {address})"
        stored = _Stored(io, address, what)
        head = stored.read(0, 512)
    if head[:3] == MAGIC:
        return _Inflated(stored, f"{what} (the archive's gzip stream)")
    if head[257:262] == b"ustar":
        return stored
    if not head:
        raise ValueError(f"{what}: the server gave an empty file (0 bytes), not an archive")
    raise ValueError(f"{what}: neither a gzip stream nor a tar: it starts with {head[:8].hex()}, a gzip stream with "
                     f"{MAGIC.hex()}. This snippet reads a NIfTI member of a .tar.gz or a .tar; a NIfTI file at its "
                     "own URL is read by nifti-http")


def _name(name: str) -> str:
    """A member name as it is compared: `./a/vol.nii.gz` and `a/vol.nii.gz` are one member."""
    return posixpath.normpath(name)


def _listed(seen: list[str]) -> str:
    return ", ".join(seen[:NAMES_MAX]) + (f", ... ({len(seen)} in all)" if len(seen) > NAMES_MAX else "")


def _find(tar_bytes: _Bytes, url: str, member: str | None) -> tarfile.TarInfo:
    """The tar header of the member to read: the first regular member that `member` names (its name, or an fnmatch
    pattern), or without it the first one ending in SUFFIXES. The archive is read up to that header and no further;
    only an archive without such a member is read to its end, and the error then lists what it holds. Where the
    job's byte cap ends the walk first, the BudgetExceeded lists the files the walk passed: those the cap reaches."""
    want = None if member is None else _name(member)
    asked = f"no member {member!r}" if member is not None else f"no member ending in {SUFFIXES}"
    seen: list[str] = []
    try:
        with tarfile.open(fileobj=_Seekable(tar_bytes), mode="r:") as tar:
            for info in tar:
                name = _name(info.name)
                plain = info.isreg() and not info.issparse()
                if want is not None and name == want and not plain:
                    raise ValueError(f"{url}: member {info.name!r} is not a regular file stored in one piece "
                                     f"(tar type {info.type!r}{', sparse' if info.issparse() else ''}"
                                     f"{', a link to ' + repr(info.linkname) if info.linkname else ''})")
                # `._<name>` beside a file is the AppleDouble record macOS tar adds for it, not the file: only
                # its exact name reads it
                real = not posixpath.basename(name).startswith("._")
                if plain and (name == want or real and (
                        name.lower().endswith(SUFFIXES) if want is None else fnmatchcase(name, want))):
                    return info
                if info.isreg() and real:
                    seen.append(f"{name} ({info.size} bytes)")
    except tarfile.TarError as e:
        raise ValueError(f"{tar_bytes.what}: not a tar archive this snippet can walk: {e}; "
                         f"it starts with {tar_bytes.read(0, 16).hex()}") from None
    except BudgetExceeded as e:
        # the last file seen is the one the walk was passing when the cap ended it
        passed = (f"it passed {len(seen) - 1} files whole, which a job with this cap can read: "
                  f"{_listed(seen[:-1]) or 'none'}; and began {seen[-1]}" if seen else "it passed no file")
        raise BudgetExceeded(f"{e}. {url}: the cap ended the walk of the archive before it met a member for "
                             f"params.member = {member!r}: a tar.gz is walked from its first byte, and a member "
                             f"costs every compressed byte before it. Up to there {passed}") from None
    raise ValueError(f"{url} has {asked}; set params.member to one of its {len(seen)} files: "
                     f"{_listed(seen) or 'none'}")


class _Nifti:
    def __init__(self, tar_bytes: _Bytes, url: str, member: str | None, stored_values: bool,
                 pixdim_unit: str | None, background: int | None) -> None:
        info = _find(tar_bytes, url, member)
        self._where = where = f"{url} member {info.name}"
        part = _Part(tar_bytes, info.offset_data, info.size, where)
        gz = part.read(0, 3) == MAGIC
        self._file: _Bytes = _Inflated(part, f"{where} (the member's gzip stream)") if gz else part
        h = self._file.read(0, HEADER)
        if len(h) < HEADER:
            raise ValueError(f"{where}: {len(h)} bytes{' inflated' if gz else ''}, too short for a NIfTI-1 header")
        order = next((o for o in "<>" if struct.unpack_from(o + "i", h, 0)[0] == HEADER), None)
        if order is None:
            two = 540 in (struct.unpack_from("<i", h, 0)[0], struct.unpack_from(">i", h, 0)[0])
            raise ValueError(f"{where}: " + ("a NIfTI-2 file (sizeof_hdr 540), which this snippet does not read" if two
                                             else f"not a NIfTI-1 file: it starts with {h[:8].hex()}, not with "
                                                  f"sizeof_hdr {HEADER}"))
        if h[344:348] != b"n+1\0":
            pair = h[344:348] == b"ni1\0"
            raise ValueError(f"{where}: magic {h[344:348]!r}" + (", the header of a .hdr/.img pair, whose voxels are "
                             "in another file" if pair else "") + "; only single-file NIfTI-1 ('n+1') is read")
        dim = struct.unpack_from(order + "8h", h, 40)
        datatype, bitpix = struct.unpack_from(order + "2h", h, 70)
        pixdim = struct.unpack_from(order + "8f", h, 76)
        vox_offset, slope, inter = struct.unpack_from(order + "3f", h, 108)
        if not 2 <= dim[0] <= 7 or min(dim[1:dim[0] + 1]) < 1:
            raise ValueError(f"{where}: bad dim {dim}")
        if any(n != 1 for n in dim[4:dim[0] + 1]):
            raise ValueError(f"{where}: dim {dim} has more than x, y, z ({dim[0]} dimensions of sizes "
                             f"{dim[1:dim[0] + 1]}); time and vector dimensions are not read")
        if datatype not in DATATYPES:
            raise ValueError(f"{where}: unsupported datatype {datatype} (supported: {sorted(DATATYPES)})")
        self._stored = np.dtype(order + DATATYPES[datatype])
        if bitpix != self._stored.itemsize * 8:
            raise ValueError(f"{where}: bitpix {bitpix} does not fit datatype {datatype}")
        if not math.isfinite(vox_offset) or vox_offset < HEADER + 4 or vox_offset != int(vox_offset):
            raise ValueError(f"{where}: bad vox_offset {vox_offset}; a single-file NIfTI-1 has its voxels at byte "
                             f"{HEADER + 4} or later")
        self._data = int(vox_offset)

        nx, ny = dim[1], dim[2]         # NIfTI stores x fastest: the file is a C-order (z, y, x) block
        self._nz, self._ny, self._nx = (dim[3] if dim[0] >= 3 else 1), ny, nx
        self.axes = "zyx" if dim[0] >= 3 else "yx"
        self.shape: tuple[int, ...] = (self._nz, ny, nx) if dim[0] >= 3 else (ny, nx)
        need = self._data + self._nz * ny * nx * self._stored.itemsize
        if not gz and info.size < need:     # a gzip member's length is known only at its end: `read` checks it
            raise ValueError(f"{where}: the member is {info.size} bytes, its header says the data ends at {need}")

        # scl_slope 0 (or not finite) means "no scaling" in the standard; 1, 0 is the identity
        self._scale: tuple[float, float] | None = None
        if not stored_values and math.isfinite(slope) and slope != 0 and (slope, inter) != (1.0, 0.0):
            if not math.isfinite(inter):
                raise ValueError(f"{where}: scl_inter {inter} with scl_slope {slope}")
            self._scale = (slope, inter)
        native = self._stored.newbyteorder("=")
        small = native.itemsize <= 2 or native == np.float32
        self.dtype: np.dtype = native if self._scale is None else np.dtype(np.float32 if small else np.float64)

        # a label whose stored background is not 0 (ASTEC writes 1 outside the embryo): that id is returned as 0
        self._background = background
        if background is not None:
            if self.dtype.kind not in "iu":
                raise ValueError(f"{where}: params.background names an id, but the array is {self.dtype.name}"
                                 f"{' (scl_slope ' + str(slope) + ', scl_inter ' + str(inter) + ' applied)' if self._scale else ''}"
                                 ", not an integer type; remove the param")
            if not np.iinfo(self.dtype).min <= background <= np.iinfo(self.dtype).max:
                raise ValueError(f"{where}: params.background {background} is not a value of {self.dtype.name}")

        stated = UNIT_CODES.get(h[123] & 7)
        unit = stated if pixdim_unit is None else None if pixdim_unit == UNKNOWN else pixdim_unit
        zooms = dict(zip("xyz", pixdim[1:4]))
        self.voxel_size_nm: dict[str, float] | None = None
        if unit is not None and all(math.isfinite(zooms[a]) and zooms[a] > 0 for a in self.axes):
            # pixdim is float32: its shortest decimal (0.3, not 0.30000001192092896) times the unit
            self.voxel_size_nm = {a: float(str(np.float32(zooms[a]))) * UNIT_NM[unit] for a in self.axes}
        # a read inflates from the kept state before its rows, SPACING at most: where a plane is no longer than
        # that, the plane is the cheapest unit; a larger plane is read by its rows
        self.access = "plane" if ny * nx * self._stored.itemsize <= SPACING else "chunk"

    def _bytes(self, start: int, n: int) -> bytes:
        """`n` bytes of the NIfTI file from `start`: all of them, or an error that says where the file ends."""
        data = self._file.read(start, start + n)
        if len(data) != n:
            self._file.read(start + len(data), start + n)   # raises here when a gzip stream is cut, not ended
            raise ValueError(f"{self._where}: the file is {start + len(data)} bytes and ends inside the voxel data: "
                             f"bytes {start}..{start + n} are wanted")
        return data

    def _rows(self, k: int, rows: np.ndarray, x: int | slice) -> np.ndarray:
        """Columns `x` of rows `rows` of plane k: one run of the file's bytes from the first row to the last."""
        if not rows.size:
            return np.empty((0, self._nx), self.dtype)[:, x]
        lo, hi = int(rows.min()), int(rows.max()) + 1
        row = self._nx * self._stored.itemsize
        start = self._data + (k * self._ny + lo) * row
        block = np.frombuffer(self._bytes(start, (hi - lo) * row), self._stored).reshape(hi - lo, self._nx)
        values = block[rows - lo][:, x].astype(self.dtype)
        if self._background is not None:
            values[values == self._background] = 0
        if self._scale is None:
            return values
        slope, inter = (self.dtype.type(v) for v in self._scale)
        return values * slope + inter

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        if "z" not in self.axes:
            z = 0
        planes, rows = np.arange(self._nz)[z], np.arange(self._ny)[y]   # an int or a slice each, checked here
        todo, wanted = np.atleast_1d(planes), np.atleast_1d(rows)
        out = np.empty((todo.size, wanted.size) + np.empty((0, self._nx), self.dtype)[:, x].shape[1:], self.dtype)
        for j in np.argsort(todo, kind="stable"):   # in rising order: each plane continues where the last ended
            out[j] = self._rows(int(todo[j]), wanted, x)
        if rows.ndim == 0:
            out = out[:, 0]
        return out[0] if planes.ndim == 0 else out


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one member of one archive, got {len(src.urls)} urls")
    url, member = src.urls[0], src.params.get("member")
    stored, unit = src.params.get("stored_values", False), src.params.get("pixdim_unit")
    background = src.params.get("background")
    if "::" in url[url.find("/", url.find("://") + 3):]:
        raise ValueError(f"{url}: the url is the archive's own; name the member with params.member "
                         "(io reads `::` as a zip member)")
    if member is not None and not (isinstance(member, str) and member):
        raise ValueError(f"params.member must be the member's name in the archive or a pattern for it, got {member!r}")
    if not isinstance(stored, bool):
        raise ValueError(f"params.stored_values must be true or false, got {stored!r}")
    if unit is not None and unit not in (*UNIT_NM, UNKNOWN):
        raise ValueError(f"params.pixdim_unit must be one of {sorted(UNIT_NM)} (the unit pixdim is in, whatever the "
                         f"header's xyzt_units says) or {UNKNOWN!r} (report no voxel size), got {unit!r}")
    if background is not None and (isinstance(background, bool) or not isinstance(background, int)):
        raise ValueError(f"params.background must be a whole number, the stored id that marks no object, "
                         f"got {background!r}")
    return _Nifti(_archive(io, url), url, member, stored, unit, background)
