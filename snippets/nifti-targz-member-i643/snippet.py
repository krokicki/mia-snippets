"""One single-file NIfTI-1 volume that is a member of a tar.gz archive, as `zyx` in the file's own voxel order:
a `.nii.gz` member (a gzip stream inside the archive's gzip stream) or a plain `.nii` one, told apart by the
member's first bytes. Neither the archive nor the member is fetched whole, held in memory or written anywhere.

A gzip stream has no index and starts only at its first byte. Both streams here build their own index while
they are read: as a stream is inflated it keeps the inflater's state (zlib's `copy()`, about 40 kB: the 32 kB
window and the bit position) every 8 MiB of inflated bytes, with the offset in the bytes below it that the state
stands at. The archive's stream takes its compressed bytes from `io.open` (range requests in `io`'s 1 MiB
blocks, cached by `io`, counted against the job's cap); the member's stream takes its compressed bytes, by
offset, from what the archive's inflates to. A read of rows that lie behind a kept state starts both streams
from their nearest state before them, so it inflates 8 MiB of each at most; rows ahead of every state extend the
indexes up to them, and nothing behind the last row read is asked for.

The 348-byte NIfTI-1 header is parsed here (no nibabel). The voxel size is reported only when the binding states
the unit of `pixdim`: the header's own `xyzt_units` is not relied on (see README).

The url is the archive's own, read as it is given. One form is read at a second address: the file link of a
Figshare page, https://figshare.com/ndownloader/files/<id>, where figshare.com does not serve the archive there
(it answers a client that is no browser with a challenge: status 202 and no bytes). The archive is then read at
https://ndownloader.figshare.com/files/<id>, Figshare's own download address of the file with that id.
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
NAME = "nifti-targz-member-i643"

HEADER = 348
# NIfTI-1 datatype code -> numpy type; RGB (128, 2304), complex (32, 1792, 2048), binary (1) and float128 are refused
DATATYPES = {2: "u1", 4: "i2", 8: "i4", 16: "f4", 64: "f8", 256: "i1", 512: "u2", 768: "u4", 1024: "i8", 1280: "u8"}
UNIT_CODES = {1: "m", 2: "mm", 3: "um"}     # xyzt_units & 7; 0 is "unknown"
UNIT_NM = {"m": 1e9, "mm": 1e6, "um": 1e3}  # the values of the `pixdim_unit` param
SUFFIXES = (".nii.gz", ".nii")              # what the default member (no params.member) ends in

GZIP = 31                       # zlib wbits: a gzip header and trailer around the deflate stream
MAGIC = b"\x1f\x8b\x08"         # how a gzip stream starts: the magic and the one method there is (deflate)
SPACING = 8 << 20               # inflated bytes between two kept inflater states, in either stream
STEP = 1 << 18                  # compressed bytes handed to zlib in one call
BLOCK = 1 << 20                 # compressed reads end on a multiple of this: the blocks io caches
MAX_READ = 32 << 20             # the most compressed bytes asked for at once: four 8 MiB range requests side by side
NAMES_MAX = 200                 # member names an error lists

# The link a Figshare page gives for one of its files, and the address Figshare's API gives as that file's
# download_url: the same id on the download host. A binding's urls are on the record's hosts, which for a record
# that gives the page (https://figshare.com/articles/...) are figshare.com alone, so the link is what it binds.
FIGSHARE_LINK = re.compile(r"https://figshare\.com/ndownloader/files/(\d+)/?")
FIGSHARE_FORM = "https://figshare.com/ndownloader/files/<id>"
FIGSHARE_FILE = "https://ndownloader.figshare.com/files/{}"


class _Bytes(Protocol):
    """Bytes by offset: the archive as its server stores it, what it inflates to, or one member of that."""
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


class _State(NamedTuple):
    """A point a gzip stream can be inflated from."""
    out: int        # inflated bytes before it
    at: int         # offset, in the bytes the stream is read from, of the next compressed byte
    z: Any          # a zlib decompress object standing there; copied before use, never advanced


class _Inflated:
    """What the gzip stream held by `below` inflates to, by offset, through an index of inflater states that
    grows as far as the reads go. `below` is the archive (for the tar) or a member of the tar (for a .nii.gz)."""

    def __init__(self, below: _Bytes, what: str) -> None:
        self._below, self.what = below, what
        self._marks = [_State(0, 0, zlib.decompressobj(GZIP))]   # one per SPACING inflated bytes, as far as read
        self._last = self._marks[0]             # where the latest read ended: the next rows often follow it
        self._end: int | None = None            # the inflated length, once a read has met the stream's end

    def _compressed(self, at: int, out: int, stop: int, missed: int) -> tuple[memoryview, bool, int]:
        """Compressed bytes from `at` on, whether they are the last there are, and `missed` for the next call of
        the same read. As many as the inflated bytes up to `stop` take at the ratio seen so far, between one
        block and MAX_READ: a far target is fetched in few large reads, and a near one is not overshot by more
        than a block. The ratio so far says little where it changes (empty planes deflate to a thousandth, the
        planes behind them to much more), and a block at a time would be a request a block: a read whose
        estimate fell short (`missed`, the bytes it took) takes twice that next, so a read asks for at most
        twice the compressed bytes it needed. Before a block is inflated there is no ratio, and one block is
        taken to see it."""
        guess = int((stop - out) * at / out) if out >= BLOCK else 1
        want = min(max(guess, 2 * missed, 1), MAX_READ)
        end = -(-(at + want) // BLOCK) * BLOCK
        data = self._below.read(at, end)
        return memoryview(data), len(data) < end - at, len(data) if guess < MAX_READ and out >= BLOCK else missed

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
                self._below.read(at, at + 1)    # bytes below that are themselves cut short say so here
                raise ValueError(f"{self.what}: the gzip stream is cut short: its {at} bytes inflate to {out}, "
                                 "and the stream has not ended")
            if out % SPACING == 0 and out > marks[-1].out:
                marks.append(_State(out, at, z.copy()))
        else:
            self._last = _State(out, at, z)
        return b"".join(kept)


class _Member:
    """The bytes of one tar member: `size` bytes from `offset` of what the archive inflates to."""

    def __init__(self, tar: _Inflated, offset: int, size: int, what: str) -> None:
        self._tar, self._offset, self._size, self.what = tar, offset, size, what

    def read(self, start: int, stop: int) -> bytes:
        stop = min(stop, self._size)
        if stop <= start:
            return b""
        return self._tar.read(self._offset + start, self._offset + stop)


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


def _name(name: str) -> str:
    """A member name as it is compared: `./a/t001.nii.gz` and `a/t001.nii.gz` are one member."""
    return posixpath.normpath(name)


def _find(gz: _Inflated, url: str, member: str | None) -> tarfile.TarInfo:
    """The tar header of the member to read: the first regular member that `member` names (its name, or an fnmatch
    pattern), or without it the first one ending in SUFFIXES. The archive is inflated up to that header and no
    further; only an archive without such a member is inflated to its end, and the error then lists what it holds."""
    want = None if member is None else _name(member)
    asked = f"no member {member!r}" if member is not None else f"no member ending in {SUFFIXES}"
    seen: list[str] = []        # the files a binding can name, in archive order
    hidden = 0                  # AppleDouble records among the regular members: not offered

    def listed() -> str:
        more = f", ... ({len(seen)} in all)" if len(seen) > NAMES_MAX else ""
        extra = f"; {hidden} AppleDouble records (._<name>) are not listed" if hidden else ""
        return (", ".join(seen[:NAMES_MAX]) + more or "none") + extra

    try:
        with tarfile.open(fileobj=_Seekable(gz), mode="r:") as tar:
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
                hidden += info.isreg() and not real
    except BudgetExceeded as e:     # the walk ended at the job's byte cap: what it met is what the job can reach
        raise BudgetExceeded(f"{e}; {url} was walked that far and has {asked} among its first {len(seen)} files, "
                             f"which are, in archive order: {listed()}") from None
    except tarfile.TarError as e:
        raise ValueError(f"{url}: the gzip stream does not hold a tar archive this snippet can walk: {e}; "
                         f"what it inflates to starts with {gz.read(0, 16).hex()}") from None
    raise ValueError(f"{url} has {asked}; set params.member to one of its {len(seen)} files, in archive order "
                     f"(a later one costs every compressed byte before it): {listed()}")


class _Nifti:
    def __init__(self, tar: _Inflated, url: str, member: str | None, stored_values: bool,
                 pixdim_unit: object, background: int | None) -> None:
        info = _find(tar, url, member)
        self._where = where = f"{url} member {info.name}"
        inside = _Member(tar, info.offset_data, info.size, where)
        self._gz = inside.read(0, len(MAGIC)) == MAGIC      # the member's content decides, not its name
        self._bytes: _Bytes = _Inflated(inside, f"{where} (the member's own gzip stream)") if self._gz else inside
        h = self._bytes.read(0, HEADER)
        if len(h) < HEADER:
            raise ValueError(f"{where}: {len(h)} bytes{' inflated' if self._gz else ''}, too short for a "
                             f"NIfTI-1 header; they start with {h[:16].hex()}")
        order = next((o for o in "<>" if struct.unpack_from(o + "i", h, 0)[0] == HEADER), None)
        if order is None:
            two = 540 in (struct.unpack_from("<i", h, 0)[0], struct.unpack_from(">i", h, 0)[0])
            raise ValueError(f"{where}: " + ("NIfTI-2 is not supported" if two else
                                             f"not a NIfTI-1 file (sizeof_hdr): it starts with {h[:16].hex()}"))
        if h[344:348] != b"n+1\0":
            raise ValueError(f"{where}: magic {h[344:348]!r}, only single-file NIfTI-1 ('n+1') is read")
        dim = struct.unpack_from(order + "8h", h, 40)
        datatype, bitpix = struct.unpack_from(order + "2h", h, 70)
        pixdim = struct.unpack_from(order + "8f", h, 76)
        vox_offset, slope, inter = struct.unpack_from(order + "3f", h, 108)
        if not 2 <= dim[0] <= 7 or min(dim[1:dim[0] + 1]) < 1:
            raise ValueError(f"{where}: bad dim {dim}")
        if any(n != 1 for n in dim[4:dim[0] + 1]):
            raise ValueError(f"{where}: dim {dim} has more than x, y, z; time and vector dimensions are not read")
        if datatype not in DATATYPES:
            raise ValueError(f"{where}: unsupported datatype {datatype} (supported: {sorted(DATATYPES)})")
        self._stored = np.dtype(order + DATATYPES[datatype])
        if bitpix != self._stored.itemsize * 8:
            raise ValueError(f"{where}: bitpix {bitpix} does not fit datatype {datatype}")
        if not math.isfinite(vox_offset) or vox_offset < HEADER + 4 or vox_offset != int(vox_offset):
            raise ValueError(f"{where}: bad vox_offset {vox_offset}")
        self._data = int(vox_offset)

        nx, ny = dim[1], dim[2]         # NIfTI stores x fastest: the file is a C-order (z, y, x) block
        self._ny, self._nx = ny, nx
        self.axes = "zyx" if dim[0] >= 3 else "yx"
        self.shape: tuple[int, ...] = (dim[3], ny, nx) if dim[0] >= 3 else (ny, nx)
        self._end = self._data + math.prod(self.shape) * self._stored.itemsize
        if not self._gz and info.size < self._end:      # a gzip member's length is known only by inflating it
            raise ValueError(f"{where}: the member is {info.size} bytes, its header says the data ends at "
                             f"{self._end} ({' x '.join(map(str, self.shape))} {self._stored.name} from byte "
                             f"{self._data})")

        # scl_slope 0 (or not finite) means "no scaling" in the standard; 1, 0 is the identity
        self._scale: tuple[float, float] | None = None
        if not stored_values and math.isfinite(slope) and slope != 0 and (slope, inter) != (1.0, 0.0):
            if not math.isfinite(inter):
                raise ValueError(f"{where}: scl_inter {inter} with scl_slope {slope}")
            self._scale = (slope, inter)
        native = self._stored.newbyteorder("=")
        small = native.itemsize <= 2 or native == np.float32
        self.dtype: np.dtype = native if self._scale is None else np.dtype(np.float32 if small else np.float64)
        # the id a label file gives its background is returned as 0; every other value as it is
        if background is not None:
            if self.dtype.kind not in "iu":
                why = (f"the header's scl_slope {slope:g} and scl_inter {inter:g} make them floats; set "
                       "stored_values: true to read the stored integers" if self._scale is not None
                       else "the file stores floats")
                raise ValueError(f"{where}: params.background {background} names an id, and the values are "
                                 f"{self.dtype.name}: {why}")
            lim = np.iinfo(self.dtype)
            if not lim.min <= background <= lim.max:
                raise ValueError(f"{where}: params.background {background} is not a value of the file's "
                                 f"{self.dtype.name} ({lim.min}..{lim.max})")
        self._background = background

        # The voxel size is pixdim times the unit the binding states, and None without one. What the header
        # says about the unit is shown where the param does not fit, and decides nothing: the files this was
        # written for leave xyzt_units unset or say mm for a pixdim that would make an embryo 0.2 m long.
        # pixdim is float32: its shortest decimal (0.4, not 0.4000000059604645) times the unit
        zooms = {a: float(str(np.float32(v))) for a, v in zip("xyz", pixdim[1:4])}
        code = h[123] & 7
        if pixdim_unit is not None and not (isinstance(pixdim_unit, str) and pixdim_unit in UNIT_NM):
            says = f"{code} ({UNIT_CODES[code]})" if code in UNIT_CODES else f"{code} (no unit stated)"
            raise ValueError(f"{where}: params.pixdim_unit must be one of {sorted(UNIT_NM)} or absent (no voxel "
                             f"size reported), got {pixdim_unit!r}; the header has pixdim x, y, z = {zooms['x']}, "
                             f"{zooms['y']}, {zooms['z']} and xyzt_units spatial code {says}")
        self.voxel_size_nm: dict[str, float] | None = None
        if pixdim_unit is not None:
            if not all(math.isfinite(zooms[a]) and zooms[a] > 0 for a in self.axes):
                raise ValueError(f"{where}: params.pixdim_unit {pixdim_unit!r} is set, but the header's pixdim "
                                 f"x, y, z = {zooms['x']}, {zooms['y']}, {zooms['z']} is no voxel size; remove "
                                 "the param")
            self.voxel_size_nm = {a: zooms[a] * UNIT_NM[str(pixdim_unit)] for a in self.axes}
        # a read inflates from the kept state before its rows, SPACING at most: where a plane is no longer than
        # that, the plane is the cheapest unit; a larger plane is read by its rows
        self.access = "plane" if ny * nx * self._stored.itemsize <= SPACING else "chunk"

    def _run(self, start: int, n: int) -> bytes:
        """`n` bytes of the NIfTI file from `start`: all of them, or an error that says where it ends."""
        data = self._bytes.read(start, start + n)
        if len(data) != n:
            self._bytes.read(start + len(data), start + n)      # raises here when a stream is cut, not ended
            raise ValueError(f"{self._where}: the file{' inflates to' if self._gz else ' is'} "
                             f"{start + len(data)} bytes and ends inside the voxel data: its header says the data "
                             f"ends at {self._end}")
        return data

    def _rows(self, k: int, rows: np.ndarray, x: int | slice) -> np.ndarray:
        """Columns `x` of rows `rows` of plane k: one run of the file's bytes from the first row to the last."""
        ny, nx = self._ny, self._nx
        if not rows.size:
            return np.empty((0, nx), self.dtype)[:, x]
        lo, hi = int(rows.min()), int(rows.max()) + 1
        row = nx * self._stored.itemsize
        start = self._data + (k * ny + lo) * row
        block = np.frombuffer(self._run(start, (hi - lo) * row), self._stored).reshape(hi - lo, nx)
        picked = block[rows - lo][:, x]
        if self._scale is None:
            out = picked.astype(self.dtype)
            if self._background is not None:
                out[out == self._background] = 0
            return out
        slope, inter = (self.dtype.type(v) for v in self._scale)
        return picked.astype(self.dtype) * slope + inter

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self._ny, self._nx
        nz = self.shape[0] if "z" in self.axes else 1
        z = region.get("z", slice(None)) if "z" in self.axes else 0
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        planes, rows = np.arange(nz)[z], np.arange(ny)[y]       # an int or a slice each, checked against the shape
        todo, wanted = np.atleast_1d(planes), np.atleast_1d(rows)
        out = np.empty((todo.size, wanted.size) + np.empty((0, nx), self.dtype)[:, x].shape[1:], self.dtype)
        for j in np.argsort(todo, kind="stable"):   # in rising order: each plane continues where the last ended
            out[j] = self._rows(int(todo[j]), wanted, x)
        if rows.ndim == 0:
            out = out[:, 0]
        return out[0] if planes.ndim == 0 else out


def _starts(archive: _Stored) -> str:
    """What a file that is not the archive holds, for an error: its size and first bytes."""
    head = archive.read(0, 8)
    return f"starts with {head.hex()} ({archive.size} bytes)" if head else "is empty (0 bytes)"


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one member of one archive, got {len(src.urls)} urls")
    url, member = src.urls[0], src.params.get("member")
    stored, unit = src.params.get("stored_values"), src.params.get("pixdim_unit")
    background = src.params.get("background")
    if "::" in url[url.find("/", url.find("://") + 3):]:
        raise ValueError(f"{url}: the url is the archive's own; name the member with params.member "
                         "(io reads `::` as a zip member)")
    if member is not None and not (isinstance(member, str) and member):
        raise ValueError(f"params.member must be the member's name in the archive or a pattern for it, got {member!r}")
    if stored is not None and not isinstance(stored, bool):
        raise ValueError(f"params.stored_values must be true, false or absent, got {stored!r}")
    if background is not None and (isinstance(background, bool) or not isinstance(background, int)):
        raise ValueError(f"params.background must be one whole number, the id the label gives its background, or "
                         f"absent, got {background!r}")
    # The bound url is opened first, whatever it is: its validators are the array's source in the harness's
    # provenance, and where it serves the archive (or a job holds the archive in its cache under it), it is read.
    archive, where, other = _Stored(io, url), url, ""
    link = FIGSHARE_LINK.fullmatch(url)
    if link is not None and archive.read(0, len(MAGIC)) != MAGIC:
        # figshare.com did not serve the file its link names: it answers a client that is no browser with a
        # challenge (status 202, no bytes), whatever the path. The file is read at its download address.
        other = f"{url} {_starts(archive)}, so the file it names is read at its download address; "
        file = FIGSHARE_FILE.format(link[1])
        archive, where = _Stored(io, file), f"{url} (read at {file})"
    if archive.read(0, len(MAGIC)) != MAGIC:
        page = (f". A file of a Figshare page is bound by its link there, {FIGSHARE_FORM}"
                if link is None and url.startswith("https://figshare.com/") else "")
        raise ValueError(f"{other}{archive.what}: not a gzip file: it {_starts(archive)}, a gzip stream with "
                         f"{MAGIC.hex()}. This snippet reads a tar inside gzip (.tar.gz), not a bare .nii.gz "
                         f"(nifti-http reads that), a plain .tar or another compression{page}")
    return _Nifti(_Inflated(archive, f"{where} (the archive's gzip stream)"), where, member, bool(stored), unit,
                  background)
