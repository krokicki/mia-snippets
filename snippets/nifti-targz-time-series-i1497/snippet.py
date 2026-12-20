"""A time series kept as one single-file NIfTI-1 volume (`.nii.gz` or `.nii`) per time point, the members of one
tar.gz archive (or of a plain tar) at a plain URL, as one array `tzyx` (`tyx` for two-dimensional files) in the
files' own voxel order. Neither the archive nor a member is fetched whole, held in memory or written anywhere.

The frames are the members whose names end in `t<number>.nii.gz` (or `.nii`) and differ in that number alone. The
number is the time point: frame 0 is the lowest one, whatever the order of the members in the archive, so frame i
of a label archive is frame i of its raw archive when both hold the same time points (`first` and `last` say
which, and are checked). Every other member is passed over.

A tar.gz has no index, so the archive is walked once in a job, at the first open, from its first member to its
last: each member's tar header, and of each frame its 348-byte NIfTI header. The walk, the inflater states it
kept and the frames' own streams belong to the archive, not to an array: every array a job opens on one archive,
and every open of it, shares them (`_index`). Every frame's header must agree with the first time point's in dim
and data type; an archive where some do not fails with the names of all that differ and what each says. The
walk does not inflate what it has no use for where it can avoid it. gzip writes bytes that do not deflate, such as
a `.nii.gz` member, largely as stored blocks, which start on a byte and can be told by their length field; three
in a row hold the 32 kB a later block can refer back to, so the stream can be inflated from them with nothing
known of what lies before. Behind the header of a member of 32 MiB or more the walk enters the stream at such
blocks short of where the next header must lie (`_Inflated.hop`), and reads on from there: a 12 GB archive of
110 MB members costs its walk about 12 MiB a member. The offsets the hops give are checked at the stream's end
against the inflated length its trailer holds; where they do not agree, or where there are no stored blocks, the
archive is walked from its first byte to its last, every compressed byte of it.

As the archive's gzip stream is inflated it keeps the inflater's state (zlib's `copy()`: the 32 kB window and the
bit position) every 8 MiB of inflated bytes, and where each hop entered, with the offset the state stands at, so a
read of any frame later starts from the state before that member and not from the archive's first byte. A
`.nii.gz` member is a second gzip stream, indexed the same way as far as it was read. The compressed bytes come
from `io.open` (range requests in `io`'s blocks, cached by `io`, counted against the job's cap).

Every url is opened through `io` as it is given, so `io` holds the validators of the url the binding names. A url
`https://figshare.com/ndownloader/files/<id>` is Figshare's file `<id>`; figshare.com answers a client that is no
browser with an empty 202 (an AWS WAF challenge), which `io` can only take for a file of 0 bytes, and where it
does the file is read from Figshare's download host, `https://ndownloader.figshare.com/files/<id>`.

The NIfTI header is parsed here (no nibabel): either byte order, the integer and float datatypes, `scl_slope` and
`scl_inter`. No voxel size is reported on the header's word: the files this snippet was written for state mm for a
pixdim that is not in mm. `pixdim_unit` names the unit pixdim is in, and only then is a voxel size reported.
`background` returns the id a label stores for "no object" (ASTEC: 1) as 0.

`access` is `frame` wherever a gzip stream lies before the voxels (the archive's, a member's own, or both): the
first read of a frame inflates its stream from the member's first byte to the rows asked for, so a box costs up
to its whole frame, and no more than its frame. Plain `.nii` members of a plain tar are read by their rows
(`chunk`).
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
from collections import OrderedDict
from fnmatch import fnmatchcase
from typing import Any, BinaryIO, NamedTuple, Protocol

import numpy as np

from mia_harness.api import IO, Array, BudgetExceeded, NeedsFetch, Source

SPEC_VERSION = 1
NAME = "nifti-targz-time-series-i1497"

HEADER = 348                    # a NIfTI-1 header; a single file's voxels start at byte 352 or later
# NIfTI-1 datatype code -> numpy type; RGB (128, 2304), complex (32, 1792, 2048), binary (1) and float128 are refused
DATATYPES = {2: "u1", 4: "i2", 8: "i4", 16: "f4", 64: "f8", 256: "i1", 512: "u2", 768: "u4", 1024: "i8", 1280: "u8"}
UNIT_CODES = {1: "m", 2: "mm", 3: "um"}             # xyzt_units & 7; 0 is "unknown"
UNIT_NM = {"m": 1e9, "mm": 1e6, "um": 1e3}
UNKNOWN = "unknown"             # params.pixdim_unit, said aloud: as leaving it out, no voxel size is reported
# A frame's name: it ends in t<number>.nii.gz or .nii, the t at the start of the name or behind one of _ . -
# (vol_t045.nii.gz, t7.nii). The number is the time point.
TIME = re.compile(r"(?:^|(?<=[_.\-]))t([0-9]+)\.nii(?:\.gz)?$", re.IGNORECASE)

GZIP = 31                       # zlib wbits: a gzip header and trailer around the deflate stream
RAW = -15                       # zlib wbits: a deflate stream entered behind its gzip header (a hop)
HOP_MIN = 32 << 20              # inflated bytes the walk has to pass before it hops over them instead
MARGIN = 1 << 19                # compressed bytes a hop looks for its entry short of the header, and 1/64 of the way
LOOK = 4 << 20                  # compressed bytes searched at once for an entry, going back from there
REACH = 32 << 20                # how far back, at most
RUN = 3                         # stored deflate blocks in a row, 32 kB together, that a hop enters the stream at
MAGIC = b"\x1f\x8b\x08"         # how a gzip stream starts: the magic and the one method there is (deflate)
SPACING = 8 << 20               # inflated bytes between two kept inflater states, in every stream
STEP = 1 << 15                  # compressed bytes handed to zlib in one call; a kept state holds what is left of them
BLOCK = 1 << 20                 # compressed reads end on a multiple of this: the blocks io caches
MAX_READ = 32 << 20             # the most compressed bytes asked for at once: four 8 MiB range requests side by side
MAX_STATES = 1024               # kept inflater states of all the frames' own streams together (about 60 kB each)
NAMES_MAX = 200                 # member names an error lists
HEAD = 4096                     # first bytes of each frame's member the walk keeps: they hold its NIfTI header

# A Figshare file on figshare.com, the host of a Figshare record's download_url (and so of a binding's urls), and
# the same file on Figshare's download host. figshare.com answers the file's address there with `202`,
# `x-amzn-waf-action: challenge` and no body to a client that is no browser: the url is asked first, as every url
# is (io records a url's validators when it is asked, and a crop's provenance is the validators of the binding's
# urls), and where it gives 0 bytes the file is read from the download host.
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


class _Lost(Exception):
    """A walk that hopped over parts of the archive's gzip stream did not account for every byte of it, or met
    what a hop cannot pass: the archive is walked again from its first byte to its last, without hops."""


class _State(NamedTuple):
    """A point a gzip stream can be inflated from."""
    out: int        # inflated bytes before it
    at: int         # offset, in the bytes the stream is read from, of the next compressed byte
    z: Any          # a zlib decompress object standing there; copied before use, never advanced
    raw: bool = False   # reached by a hop: zlib sees no gzip trailer from here, so the stream's end is checked here


def _entry(data: bytes, within: int) -> int | None:
    """The offset, below `within`, of the last place in `data` where RUN stored deflate blocks or more follow one
    another and hold 32 kB or more together. A stored block starts on a byte: a zero (not the last block, type 0,
    padding), its length and the length's complement, then that many bytes as they are. Whatever a later block
    refers back to (32 kB at most) lies in these blocks, so a deflate stream can be inflated from the first of
    them with nothing known of what lies before."""
    last: int | None = None
    p = data.find(b"\0")
    while 0 <= p < within:
        q, held, n = p, 0, 0
        while q + 5 <= len(data) and data[q] == 0:
            size, check = struct.unpack_from("<HH", data, q + 1)
            if size ^ check != 0xFFFF:
                break
            q, held, n = q + 5 + size, held + size, n + 1
        if n >= RUN and held >= 1 << 15:
            last = p
        p = data.find(b"\0", q if n >= RUN else p + 1)
    return last


def _is_header(block: bytes) -> bool:
    """Whether 512 bytes are a tar header: its checksum holds."""
    try:
        tarfile.TarInfo.frombuf(block, tarfile.ENCODING, "surrogateescape")
    except tarfile.HeaderError:
        return False
    return True


class _Inflated:
    """What the gzip stream held by `below` inflates to, by offset, through an index of inflater states that
    grows as far as the reads go."""

    def __init__(self, below: _Bytes, what: str, hop: bool = False) -> None:
        self._below, self.what = below, what
        self._hop = hop                         # whether `hop` may enter the stream ahead (the archive's stream)
        self.hops = 0                           # how many times it did
        self._ratio = 1.0                       # compressed bytes per inflated byte over the last hop
        # sorted by `out`: one per SPACING inflated bytes as far as read, and one where each hop entered
        self._marks = [_State(0, 0, zlib.decompressobj(GZIP))]
        self._last = self._marks[0]             # where the latest read ended: the next rows often follow it
        self._end: int | None = None            # the inflated length, once a read has met the stream's end
        self._held: tuple[int, bytes, bool] = (0, b"", False)    # the compressed bytes last taken from below

    @property
    def states(self) -> int:
        return len(self._marks)

    def release(self) -> None:
        """Let go of the compressed bytes last taken: the stream is not the one being read any more."""
        self._held = (0, b"", False)

    def plain(self) -> "_Inflated":
        """The same stream with nothing known of it, read without hops."""
        return _Inflated(self._below, self.what)

    def hop(self, header: int) -> None:
        """The walk is about to read the tar header at inflated offset `header`, and no header lies between where
        the last read ended and it. Where that is HOP_MIN bytes or more, the stream is entered short of the header
        instead of being inflated up to it: the compressed offset of the header is estimated from the ratio of
        the last hop, the last run of stored blocks is looked for going back from a margin before it (a volume's
        last planes are empty and deflate twice, so the last megabytes before a header hold few), the stream is
        inflated from there until a tar header appears, and that header is taken for the one at `header`, which
        gives the entry its inflated offset. That holds whenever the entry lies before the header. An entry
        behind it (the ratio changed by more than the margin) finds a later header or none: none is no hop, and
        a later one makes every offset from there too small, which the stream's end shows (its trailer holds its
        inflated length: `read` and `finish`). No hop is always right: the next read then inflates the stream up
        to the header."""
        last = self._last
        gap = header - last.out
        if not self._hop or gap < HOP_MIN or self._end is not None:
            return
        aim = last.at + int(gap * self._ratio)
        stop = aim - gap // 64 - MARGIN
        floor = max(last.at, stop - REACH)
        at: int | None = None
        while at is None and stop - LOOK >= floor:
            # a run that begins before `stop` may end behind it
            at = _entry(self._below.read(stop - LOOK, stop + RUN * 65540), LOOK)
            stop -= LOOK
        if at is None:
            return
        at += stop
        found = self._enter(at, 2 * (aim - at) + 8 * MARGIN, header)
        if found is not None:
            before, met = found
            bisect.insort(self._marks, _State(header - before, at, zlib.decompressobj(RAW), True),
                          key=lambda m: m.out)
            self._ratio = (met - last.at) / gap
            self.hops += 1

    def _enter(self, at: int, most: int, header: int) -> tuple[int, int] | None:
        """Inflate the stream from the stored blocks at compressed offset `at`, `most` bytes at most, until a tar
        header appears: the inflated bytes before that header and the compressed offset it was met by. Where the
        stream ends first, what is left is the zero blocks that end a tar, and the trailer's length says where
        `header` lies in them. None where there is no header, or one too near the entry to be the one sent for."""
        z, got, pos, tail, look = zlib.decompressobj(RAW), bytearray(), at, b"", 0
        while len(got) < most:
            if not tail:
                tail = self._below.read(pos, (pos // BLOCK + 2) * BLOCK)
                if not tail:
                    return None
                pos += len(tail)
            try:
                got += z.decompress(tail, 8 * STEP)
            except zlib.error:
                return None
            tail = z.unconsumed_tail
            while True:     # a ustar header has its magic at byte 257
                i = got.find(b"ustar", look)
                if i < 0:
                    look = max(len(got) - 4, 0)
                    break
                if i + 255 > len(got):          # the header's 512 bytes are not all inflated yet
                    look = i
                    break
                if i >= 257 and _is_header(bytes(got[i - 257:i + 255])):
                    # the byte before the header is read with it, so the entry has to lie before both
                    return (i - 257, pos - len(tail)) if i - 257 >= 512 else None
                look = i + 1
            if z.eof:
                trailer = (z.unused_data + self._below.read(pos, pos + 8))[:8]
                if len(trailer) < 8:
                    return None
                ahead = (int.from_bytes(trailer[4:], "little") - header) & 0xFFFFFFFF   # from `header` to the end
                zeros = len(got) - len(got.rstrip(b"\0"))
                return (len(got) - ahead, pos) if ahead <= zeros and len(got) - ahead >= 512 else None
        return None

    def finish(self) -> None:
        """After a walk that hopped: read on to the stream's end, where its inflated length is checked against
        the offsets the hops gave (`read` raises _Lost where they differ)."""
        at = self._last.out
        while self.hops and self._end is None:
            got = len(self.read(at, at + BLOCK))
            if not got:
                raise _Lost(f"{self.what}: no end met behind inflated byte {at}")
            at += got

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
        out, at, z, raw = state.out, state.at, state.z.copy(), state.raw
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
                if raw:
                    raise _Lost(f"{self.what}: byte {at}, entered by a hop: {e}") from None
                raise ValueError(f"{self.what}: not a gzip stream at byte {at} "
                                 f"({out} bytes inflated before it): {e}") from None
            used = len(piece) - len(z.unused_data if z.eof else z.unconsumed_tail)
            if out >= start:
                kept.append(data)
            i, at, out = i + used, at + used, out + len(data)
            if z.eof and raw:
                # entered by a hop, so zlib has not seen the gzip header and does not check the trailer: its
                # last four bytes are the inflated length (mod 2**32), which every offset a hop gave rests on.
                # A hop that took a later tar header for its own made them too small. A further gzip member
                # behind this one is not passed either: the length is then this member's alone
                trailer = self._below.read(at, at + 10)
                if (len(trailer) < 8 or int.from_bytes(trailer[4:8], "little") != out & 0xFFFFFFFF
                        or trailer[8:] == MAGIC[:2]):
                    raise _Lost(f"{self.what}: the stream ends at inflated byte {out} by the hops, and its "
                                f"trailer {trailer.hex()} says otherwise")
                self._end = out
                break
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
            if out % SPACING == 0:
                k = bisect.bisect_left(marks, out, key=lambda m: m.out)
                if k == len(marks) or marks[k].out != out:
                    marks.insert(k, _State(out, at, z.copy(), raw))
        else:
            self._last = _State(out, at, z, raw)
        return b"".join(kept)


class _Seekable:
    """The tar as the seekable file tarfile walks: a seek costs nothing, and the read behind it inflates up to its
    bytes. So tarfile, which reads a member's 512-byte header and seeks past its data, has the data of every
    member inflated in one pass of large compressed reads, and never returned."""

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
        # tarfile reads here the byte before a member's header and then the header, both behind a seek past the
        # data of the member before: a gzip stream may hop there (the header starts on a multiple of 512)
        hop = getattr(self._tar, "hop", None)
        if hop is not None:
            hop(-(-self._pos // 512) * 512)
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
        return _Inflated(stored, f"{what} (the archive's gzip stream)", hop=True)
    if head[257:262] == b"ustar":
        return stored
    if not head:
        raise ValueError(f"{what}: the server gave an empty file (0 bytes), not an archive")
    raise ValueError(f"{what}: neither a gzip stream nor a tar: it starts with {head[:8].hex()}, a gzip stream with "
                     f"{MAGIC.hex()}. This snippet reads the NIfTI members of a .tar.gz or a .tar as a time series")


class _Member(NamedTuple):
    """A member the walk took for a frame: a regular file whose name ends in t<number>.nii(.gz)."""
    number: int     # the time point in its name
    name: str       # as the archive names it
    series: str     # its name with the number replaced by <N>: what the frames of one series share
    offset: int     # of its data in the tar
    size: int
    head: bytes     # its first HEAD bytes, as the tar holds them


class _Frame(NamedTuple):
    """One time point: where its member lies and what its header says."""
    member: _Member
    where: str                              # for error messages
    gz: bool                                # the member is a gzip stream of its own
    stored: np.dtype                        # the voxels as the file holds them
    data: int                               # vox_offset: where they start in the NIfTI file
    scale: tuple[float, float] | None       # scl_slope, scl_inter, where they are applied
    shape: tuple[int, ...]                  # (z, y, x) or (y, x)
    dtype: np.dtype                         # what a read returns
    zooms: tuple[float, ...]                # pixdim along the frame's axes, in the order of `shape`
    unit: str | None                        # the unit the header states for pixdim


def _name(name: str) -> str:
    """A member name as it is compared: `./a/vol.nii.gz` and `a/vol.nii.gz` are one member."""
    return posixpath.normpath(name)


def _listed(seen: list[str]) -> str:
    return ", ".join(seen[:NAMES_MAX]) + (f", ... ({len(seen)} in all)" if len(seen) > NAMES_MAX else "")


def _runs(numbers: list[int]) -> str:
    """Time points as the runs they form: `30-79 (50)`, `1-4, 6, 9-12 (9)`; they are sorted here."""
    numbers = sorted(numbers)
    runs: list[list[int]] = []
    for n in numbers:
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in runs) + f" ({len(numbers)})"


def _offers(series: dict[str, list[_Member]]) -> str:
    """The series an archive holds, each with its time points: what `members`, `first` and `last` choose from."""
    return "; ".join(f"{name}: time points {_runs([m.number for m in members])}"
                     for name, members in list(series.items())[:NAMES_MAX]) or "none"


def _walk(tar_bytes: _Bytes, url: str) -> tuple[list[_Member], list[str]]:
    """Every member of the archive that is named as a frame, in archive order, each with its first bytes, and the
    names and sizes of its other files. The whole archive is read: a tar is listed only by walking it, and a
    tar.gz only from its first byte. `._<name>` beside a file is the AppleDouble record macOS tar adds for it, not
    the file, and is no frame."""
    found: list[_Member] = []
    other: list[str] = []
    try:
        with tarfile.open(fileobj=_Seekable(tar_bytes), mode="r:") as tar:
            for info in tar:
                name = _name(info.name)
                base = posixpath.basename(name)
                if not info.isreg() or base.startswith("._"):
                    continue
                time = TIME.search(base) if not info.issparse() else None
                if time is None:
                    other.append(f"{name} ({info.size} bytes)")
                    continue
                series = name[:len(name) - len(base)] + base[:time.start(1)] + "<N>" + base[time.end(1):]
                # the member's first bytes, which lie where the walk stands: its header is read from them later
                head = tar_bytes.read(info.offset_data, info.offset_data + min(info.size, HEAD))
                found.append(_Member(int(time[1]), info.name, series, info.offset_data, info.size, head))
    except tarfile.TarError as e:
        if getattr(tar_bytes, "hops", 0):
            raise _Lost(f"{tar_bytes.what}: {e}") from None
        raise ValueError(f"{tar_bytes.what}: not a tar archive this snippet can walk: {e}; "
                         f"it starts with {tar_bytes.read(0, 16).hex()}") from None
    except BudgetExceeded as e:
        raise BudgetExceeded(
            f"{e}. {url}: the cap ended the walk of the archive. A tar.gz has no index: the frames of the series "
            "are found, counted and put in the order of their time points only by walking the archive from its "
            "first member to its last. The walk hops over a member of 32 MiB or more where the archive's gzip "
            "stream can be entered behind it (stored deflate blocks, as gzip writes for members that are "
            f"compressed themselves; {getattr(tar_bytes, 'hops', 0)} hops here) and costs every compressed byte "
            f"where it cannot. Up to there the walk met {len(found)} frames (time points "
            f"{_runs([m.number for m in found])}) and {len(other)} other files") from None
    return found, other


def _indexed(tar_bytes: _Bytes, url: str) -> tuple[_Bytes, list[_Member], list[str]]:
    """The walk of the archive, with hops where its gzip stream allows them and, where the hops did not account
    for every byte of the stream, again without: the bytes of the tar as the walk left them, and what it found."""
    try:
        found, other = _walk(tar_bytes, url)
        if isinstance(tar_bytes, _Inflated):
            tar_bytes.finish()
    except _Lost:
        assert isinstance(tar_bytes, _Inflated)
        tar_bytes = tar_bytes.plain()
        found, other = _walk(tar_bytes, url)
    return tar_bytes, found, other


class _Index:
    """One archive as a job knows it: the bytes of its tar with the inflater states the walk kept, what the walk
    found, and the gzip streams of the frames read so far. Every array on the archive shares it."""

    def __init__(self, tar_bytes: _Bytes, found: list[_Member], other: list[str]) -> None:
        self.tar, self.found, self.other = tar_bytes, found, other
        self.lock = threading.RLock()           # one read at a time: the arrays of one archive share its streams
        # a frame's own gzip stream, by the offset of its member in the tar, the latest read last
        self.streams: OrderedDict[int, _Inflated] = OrderedDict()


_INDEXES: "weakref.WeakKeyDictionary[IO, dict[str, _Index]]" = weakref.WeakKeyDictionary()     # per job's io
_OPENING = threading.Lock()


def _index(io: IO, url: str) -> _Index:
    """The index of the archive at `url`: one walk in a job, whatever number of arrays are opened on the archive
    and however often each is. A walk that fails is not kept: the next open walks again, from the bytes io
    holds."""
    with _OPENING:
        try:
            known = _INDEXES.setdefault(io, {})
        except TypeError:       # an io that cannot be a key: nothing is shared
            known = {}
        if url not in known:
            known[url] = _Index(*_indexed(_archive(io, url), url))
        return known[url]


def _chosen(found: list[_Member], other: list[str], url: str, pattern: str | None, first: int | None,
            last: int | None) -> list[_Member]:
    """The frames of the series, in the order of their time points: of the members named as frames those that
    `pattern` fits, which must be one series (names that differ in the number alone) with one member per time
    point, from `first` to `last` with none missing between."""
    series: dict[str, list[_Member]] = {}
    for m in found:
        if pattern is None or fnmatchcase(_name(m.name), pattern):
            series.setdefault(m.series, []).append(m)
    if not series:
        every: dict[str, list[_Member]] = {}
        for m in found:
            every.setdefault(m.series, []).append(m)
        if pattern is not None and every:
            raise ValueError(f"{url}: params.members = {pattern!r} fits no frame of the archive. Its frames, by "
                             f"series (<N> is the time point): {_offers(every)}")
        raise ValueError(f"{url} has no member named as a frame of a time series: a name that ends in t<number>"
                         f".nii.gz or .nii, such as vol_t045.nii.gz. Its {len(other)} files: "
                         f"{_listed(other) or 'none'}")
    if len(series) > 1:
        raise ValueError(f"{url} holds {len(series)} series{'' if pattern is None else f' that {pattern!r} fits'}, "
                         "and an array is one of them (the members whose names differ in the time point alone); "
                         "set params.members to an fnmatch pattern that fits the names of one. They are (<N> is "
                         f"the time point): {_offers(series)}")
    (name, members), = series.items()
    by_number: dict[int, list[_Member]] = {}
    for m in members:
        by_number.setdefault(m.number, []).append(m)
    twice = {n: ms for n, ms in sorted(by_number.items()) if len(ms) > 1}
    if twice:
        raise ValueError(f"{url}: series {name} has more than one member for time point(s) {_runs(list(twice))}: "
                         + "; ".join(f"{n}: " + ", ".join(m.name for m in ms) for n, ms in list(twice.items())[:20])
                         + ". A time point is one member; set params.members to a pattern that fits one of each")
    numbers = sorted(by_number)
    has = f"series {name} holds time points {_runs(numbers)}"
    for key, value in (("first", first), ("last", last)):
        if value is not None and value not in by_number:
            raise ValueError(f"{url}: params.{key} = {value} is not a time point of the archive: {has}. first and "
                             "last are numbers as the member names give them, both among these")
    lo, hi = numbers[0] if first is None else first, numbers[-1] if last is None else last
    if lo > hi:
        raise ValueError(f"{url}: params.first = {lo} is behind params.last = {hi}; {has}")
    missing = [n for n in range(lo, hi + 1) if n not in by_number]
    if missing:
        raise ValueError(f"{url}: {has}, and time point(s) {_runs(missing)} between {lo} and {hi} have no member. "
                         "Frame i of the array is time point first + i, so a series with a hole is not read as "
                         "one array; set params.first and params.last to a run without one")
    return [by_number[n][0] for n in range(lo, hi + 1)]


def _frame(tar_bytes: _Bytes, url: str, member: _Member, stored_values: bool) -> _Frame:
    """What the NIfTI header of `member` says, from the first bytes the walk kept of it. A `.nii.gz` member is
    inflated as far as its header."""
    where = f"{url} member {member.name}"
    gz = member.head[:3] == MAGIC
    h = member.head[:HEADER]
    if gz:
        try:
            h = zlib.decompressobj(GZIP).decompress(member.head, HEADER)
        except zlib.error:
            h = b""
        if len(h) < HEADER:     # not within the bytes kept, or not a stream zlib takes: the stream itself says which
            h = _Inflated(_Part(tar_bytes, member.offset, member.size, where),
                          f"{where} (the member's gzip stream)").read(0, HEADER)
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
                         f"{dim[1:dim[0] + 1]}); a member is one time point, and time and vector dimensions "
                         "inside a member are not read")
    if datatype not in DATATYPES:
        raise ValueError(f"{where}: unsupported datatype {datatype} (supported: {sorted(DATATYPES)})")
    stored = np.dtype(order + DATATYPES[datatype])
    if bitpix != stored.itemsize * 8:
        raise ValueError(f"{where}: bitpix {bitpix} does not fit datatype {datatype}")
    if not math.isfinite(vox_offset) or vox_offset < HEADER + 4 or vox_offset != int(vox_offset):
        raise ValueError(f"{where}: bad vox_offset {vox_offset}; a single-file NIfTI-1 has its voxels at byte "
                         f"{HEADER + 4} or later")
    # NIfTI stores x fastest: the file is a C-order (z, y, x) block
    shape = (dim[3], dim[2], dim[1]) if dim[0] >= 3 else (dim[2], dim[1])
    need = int(vox_offset) + math.prod(shape) * stored.itemsize
    if not gz and member.size < need:   # a gzip member's length is known only at its end: `read` checks it
        raise ValueError(f"{where}: the member is {member.size} bytes, its header says the data ends at {need}")
    # scl_slope 0 (or not finite) means "no scaling" in the standard; 1, 0 is the identity
    scale: tuple[float, float] | None = None
    if not stored_values and math.isfinite(slope) and slope != 0 and (slope, inter) != (1.0, 0.0):
        if not math.isfinite(inter):
            raise ValueError(f"{where}: scl_inter {inter} with scl_slope {slope}")
        scale = (slope, inter)
    native = stored.newbyteorder("=")
    small = native.itemsize <= 2 or native == np.float32
    dtype = native if scale is None else np.dtype(np.float32 if small else np.float64)
    zooms = tuple(pixdim[1:4][::-1][-len(shape):])
    return _Frame(member, where, gz, stored, int(vox_offset), scale, shape, dtype, zooms, UNIT_CODES.get(h[123] & 7))


def _voxel_size(frame: _Frame, pixdim_unit: str | None) -> dict[str, float] | None:
    """pixdim in nm per axis, in the unit `pixdim_unit` names; None without one, whatever unit the header states."""
    unit = None if pixdim_unit == UNKNOWN else pixdim_unit
    if unit is None:
        return None
    if not all(math.isfinite(v) and v > 0 for v in frame.zooms):
        raise ValueError(f"{frame.where}: params.pixdim_unit is {pixdim_unit!r}, but the header's pixdim along "
                         f"{', '.join('zyx'[-len(frame.shape):])} is {_pixdim(frame)}, which is no voxel size; "
                         "remove the param")
    # pixdim is float32: its shortest decimal (0.3, not 0.30000001192092896) times the unit
    return {a: float(str(np.float32(v))) * UNIT_NM[unit] for a, v in zip("zyx"[-len(frame.shape):], frame.zooms)}


def _pixdim(frame: _Frame) -> str:
    """pixdim as the header gives it, in the order of the frame's axes."""
    return ", ".join(str(np.float32(v)) for v in frame.zooms)


class _Series:
    def __init__(self, index: _Index, url: str, pattern: str | None, first: int | None, last: int | None,
                 stored_values: bool, pixdim_unit: str | None, background: int | None) -> None:
        self._tar, self._lock, self._streams = index.tar, index.lock, index.streams
        members = _chosen(index.found, index.other, url, pattern, first, last)
        with self._lock:        # a header that lies behind the bytes the walk kept is read from the shared stream
            self._frames = [_frame(self._tar, url, m, stored_values) for m in members]
        one = self._frames[0]
        if pixdim_unit is not None and pixdim_unit not in (*UNIT_NM, UNKNOWN):
            axes = ", ".join("zyx"[-len(one.shape):])
            raise ValueError(f"params.pixdim_unit must be one of {sorted(UNIT_NM)}, the unit the header's pixdim is "
                             f"in, or be left out (or {UNKNOWN!r}: no voxel size is reported), got {pixdim_unit!r}. "
                             f"{one.where}: pixdim along {axes} is {_pixdim(one)}, the header states the unit "
                             f"{one.unit or 'not at all'}, and the volume is {' x '.join(map(str, one.shape))} "
                             "voxels: a unit is right when pixdim times the voxels is the size of what was imaged")
        size = _voxel_size(one, pixdim_unit)
        # every frame against the first time point: all that differ are named, each with what it says
        differ: list[str] = []
        for f in self._frames[1:]:
            said = [f"{what} {mine}" for what, mine, theirs in (
                ("dim (z, y, x)", f.shape, one.shape), ("data type", f.dtype.name, one.dtype.name),
                ("voxel size in nm", _voxel_size(f, pixdim_unit), size)) if mine != theirs]
            if said:
                differ.append(f"{f.member.name} (time point {f.member.number}): {', '.join(said)}")
        if differ:
            voxel = "" if size is None else f", voxel size in nm {size}"
            raise ValueError(f"{url}: {len(differ)} of the {len(self._frames)} frames do not agree with "
                             f"{one.member.name}, the first time point ({one.member.number}), whose dim (z, y, x) "
                             f"is {one.shape} and data type {one.dtype.name}{voxel} (the data type with scl_slope "
                             f"and scl_inter where a header sets them). They are: {'; '.join(differ[:NAMES_MAX])}"
                             f"{f'; ... ({len(differ)} in all)' if len(differ) > NAMES_MAX else ''}. The frames of "
                             "one array are on one grid and of one type: this archive's members are not one series "
                             "as they are; params.first and params.last take a run of time points that agree")
        self._nz = one.shape[0] if len(one.shape) == 3 else 1
        self._ny, self._nx = one.shape[-2:]
        self.axes = "t" + "zyx"[-len(one.shape):]
        self.shape: tuple[int, ...] = (len(self._frames), *one.shape)
        self.dtype: np.dtype = one.dtype
        self.voxel_size_nm: dict[str, float] | None = size
        # a label whose stored background is not 0 (ASTEC writes 1 outside the embryo): that id is returned as 0
        self._background = background
        if background is not None:
            if self.dtype.kind not in "iu":
                raise ValueError(f"{one.where}: params.background names an id, but the array is {self.dtype.name}"
                                 f"{' (scl_slope and scl_inter applied)' if one.scale else ''}, not an integer "
                                 "type; remove the param")
            if not np.iinfo(self.dtype).min <= background <= np.iinfo(self.dtype).max:
                raise ValueError(f"{one.where}: params.background {background} is not a value of {self.dtype.name}")
        # Behind a gzip stream (the archive's, the member's own, or both) the first read of a frame inflates from
        # the member's first byte to the rows asked for, and a later one from a kept state: what a read costs is
        # its frame at most and never more, whatever the box. Plain .nii members of a plain tar are read by rows
        gzip = isinstance(self._tar, _Inflated) or any(f.gz for f in self._frames)
        self.access = "frame" if gzip else "chunk"

    def _file(self, i: int) -> _Bytes:
        """The NIfTI file of frame i by offset. A gzip member's stream is kept with its states by the archive's
        index, for every array on the archive, the latest read last; the streams read longest ago are let go where all of them hold more than MAX_STATES states (such a
        frame is then inflated from its member's first byte again, from bytes io holds)."""
        frame = self._frames[i]
        part = _Part(self._tar, frame.member.offset, frame.member.size, frame.where)
        if not frame.gz:
            return part
        streams, key = self._streams, frame.member.offset
        latest = next(reversed(streams), key)
        if latest != key:
            streams[latest].release()
        if key not in streams:
            streams[key] = _Inflated(part, f"{frame.where} (the member's gzip stream)")
        streams.move_to_end(key)
        while len(streams) > 1 and sum(s.states for s in streams.values()) > MAX_STATES:
            streams.popitem(last=False)
        return streams[key]

    def _bytes(self, i: int, start: int, n: int) -> bytes:
        """`n` bytes of frame i's NIfTI file from `start`: all of them, or an error that says where the file ends."""
        file = self._file(i)
        data = file.read(start, start + n)
        if len(data) != n:
            file.read(start + len(data), start + n)     # raises here when a gzip stream is cut, not ended
            raise ValueError(f"{self._frames[i].where}: the file is {start + len(data)} bytes and ends inside the "
                             f"voxel data: bytes {start}..{start + n} are wanted")
        return data

    def _rows(self, i: int, k: int, rows: np.ndarray, x: int | slice) -> np.ndarray:
        """Columns `x` of rows `rows` of plane k of frame i: one run of the file's bytes from the first row to the
        last."""
        if not rows.size:
            return np.empty((0, self._nx), self.dtype)[:, x]
        frame = self._frames[i]
        lo, hi = int(rows.min()), int(rows.max()) + 1
        row = self._nx * frame.stored.itemsize
        start = frame.data + (k * self._ny + lo) * row
        block = np.frombuffer(self._bytes(i, start, (hi - lo) * row), frame.stored).reshape(hi - lo, self._nx)
        values = block[rows - lo][:, x].astype(self.dtype)
        if self._background is not None:
            values[values == self._background] = 0
        if frame.scale is None:
            return values
        slope, inter = (self.dtype.type(v) for v in frame.scale)
        return values * slope + inter

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        t, z, y, x = (region.get(a, slice(None)) for a in "tzyx")
        if "z" not in self.axes:
            z = 0
        # an int or a slice each, checked here
        frames, planes, rows = np.arange(len(self._frames))[t], np.arange(self._nz)[z], np.arange(self._ny)[y]
        times, todo, wanted = np.atleast_1d(frames), np.atleast_1d(planes), np.atleast_1d(rows)
        columns = np.empty((0, self._nx), self.dtype)[:, x].shape[1:]
        out = np.empty((times.size, todo.size, wanted.size) + columns, self.dtype)
        with self._lock:
            for i, frame in enumerate(times):
                for j in np.argsort(todo, kind="stable"):   # rising: each plane continues where the last ended
                    out[i, j] = self._rows(int(frame), int(todo[j]), wanted, x)
        if rows.ndim == 0:
            out = out[:, :, 0]
        if planes.ndim == 0:
            out = out[:, 0]
        return out[0] if frames.ndim == 0 else out


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the frames of one archive, got {len(src.urls)} urls; the url is the "
                         "archive's own, and its members are the frames")
    url, pattern = src.urls[0], src.params.get("members")
    first, last = src.params.get("first"), src.params.get("last")
    stored, unit = src.params.get("stored_values", False), src.params.get("pixdim_unit")
    background = src.params.get("background")
    if "::" in url[url.find("/", url.find("://") + 3):]:
        raise ValueError(f"{url}: the url is the archive's own; the frames are its members, chosen by "
                         "params.members where the archive holds more than one series (io reads `::` as a zip "
                         "member)")
    if pattern is not None and not (isinstance(pattern, str) and pattern):
        raise ValueError(f"params.members must be an fnmatch pattern for the names of the frames, got {pattern!r}")
    for key, value in (("first", first), ("last", last)):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
            raise ValueError(f"params.{key} must be a time point, the whole number in a member's name "
                             f"(30 for ..._t030.nii.gz), got {value!r}")
    if not isinstance(stored, bool):
        raise ValueError(f"params.stored_values must be true or false, got {stored!r}")
    if unit is not None and not isinstance(unit, str):
        raise ValueError(f"params.pixdim_unit must be one of {sorted(UNIT_NM)}, the unit the header's pixdim is in, "
                         f"or be left out (no voxel size is reported), got {unit!r}")
    if background is not None and (isinstance(background, bool) or not isinstance(background, int)):
        raise ValueError(f"params.background must be a whole number, the stored id that marks no object, "
                         f"got {background!r}")
    return _Series(_index(io, url), url, pattern, first, last, stored, unit, background)
