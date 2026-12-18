"""One TIFF stack (multi-page or single page) that is a member of a zip, `<zip url>::<member>`, where the zip may
be longer than 4 GiB and written without zip64 records (macOS Archive Utility writes such zips).

Such a zip states every member's place in 32 bits, so the places past 4 GiB have wrapped: the directory says
`true offset mod 2^32`. `io` (and Python's zipfile, which it uses) then looks for the member at the wrong byte,
and `io.open` / `io.fetch` of the member url fail, or reach the member only when it lies in the zip's last 4 GiB.
This snippet therefore asks `io` for the zip itself, by range, and reads its directory on its own:

- the directory's true place is the end record's place minus the directory's length; how far that is from the
  place the end record states says how many times the zip has passed 4 GiB;
- a member's true place is its stated one plus a multiple of 2^32. The multiple is taken from the members before
  it in the directory (they lie in the zip in that order, each behind the one before) and is accepted only when
  the local file header at that byte has the member's name; otherwise the other multiples are tried, and when no
  byte holds the header, the error names every byte that was looked at;
- a stored member is then read at its place by range. A deflated one, which `io.fetch` cannot stage for the same
  reason, is inflated in place: the first pass over it (tifffile reading the IFDs at open) keeps a copy of the
  inflater's state every few MiB, and a later read starts from the copy before the bytes it needs. The inflated
  TIFF is never held in memory, and the member's length and CRC are checked when a pass reaches its end.

An ordinary zip, and one with zip64 records, are read the same way: their stated places are the true ones.

A plain multi-page TIFF's pages are z (`zyx`); the file's dtype is kept. A member the zip does not hold, or a url
without one, raises with the zip's TIFF files listed folder by folder."""
import io as stdio
import struct
import threading
import zlib
from bisect import bisect_right
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zip-member-wrapped-offsets-i766"
WRAP = 1 << 32      # what a place stated in 32 bits is short of the true one, some whole number of times
TAIL = 22 + 65535   # the end record and the longest comment behind it
DIRECTORY_MAX = 1 << 28   # bytes of a central directory this snippet will hold
BUFFER = 1 << 16    # bytes of the zip held between reads
READ = 1 << 16      # packed bytes of a deflated member given to the inflater at a time
BLOCK = 1 << 20     # inflated bytes taken from it at a time
STEP = 1 << 21      # inflated bytes between two kept inflater states ...
MARKS = 1024        # ... or more, so that a member of any length keeps at most this many
SHOWN = 40          # folders (or names) quoted in an error that lists what a zip holds
AXIS = {"Z": "z", "Q": "z", "I": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}   # tifffile letter -> czyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
METHODS = {0: "stored", 8: "deflate", 9: "deflate64", 12: "bzip2", 14: "lzma", 93: "zstd", 95: "xz",
           99: "AES-encrypted"}


class _Entry(NamedTuple):
    """One line of a zip's central directory."""
    name: str           # as zipfile and `harness list` spell it
    raw: bytes          # the name's bytes, which the member's local header repeats
    method: int         # 0 stored, 8 deflated
    flags: int
    crc: int
    packed: int         # bytes of the member's data in the zip
    size: int           # bytes of the file it holds
    stated: int         # where the directory says the local header is
    exact: bool         # `stated` came from a zip64 field: it is the true place


def _exactly(f: BinaryIO, pos: int, n: int) -> bytes:
    """The n bytes of `f` at `pos`, or fewer where the file ends."""
    f.seek(pos)
    parts, left = [], n
    while left:                         # a raw file may return fewer bytes than asked for
        piece = f.read(left)
        if not piece:
            break
        parts.append(piece)
        left -= len(piece)
    return b"".join(parts)


class _Zip:
    """A zip's central directory, read from the zip's end through a seekable file over the whole zip, and the
    true place of each member's local header."""

    def __init__(self, base: BinaryIO, url: str):
        self.base, self.url = base, url
        self.length = base.seek(0, 2)
        tail = _exactly(base, max(0, self.length - TAIL), TAIL)
        at = self._end_record(tail)
        if at < 0:
            raise ValueError(f"{url} is not a zip: no end-of-central-directory record in its last {len(tail)} "
                             f"bytes (it starts with {_exactly(base, 0, 8)!r}); the url names the zip that holds "
                             "the TIFF, '<zip url>::<member>'")
        end = self.length - len(tail) + at                  # where the end record is
        count, length, stated = struct.unpack("<H2L", tail[at + 10:at + 20])
        self.zip64 = tail[max(0, at - 20):at][:4] == b"PK\x06\x07"
        if self.zip64:                                      # the places are stated in 64 bits: nothing wrapped
            where = struct.unpack("<Q", tail[at - 12:at - 4])[0]
            record = _exactly(base, where, 56)
            if len(record) != 56 or record[:4] != b"PK\x06\x06":
                raise ValueError(f"{url}: its zip64 locator points at byte {where}, which holds no zip64 end record")
            count, length, stated = struct.unpack("<3Q", record[32:56])
            self.start = stated
        else:
            self.start = end - length                       # the directory lies before the end record
        self.stated = stated
        self.turns, rest = divmod(self.start - stated, WRAP)
        if self.start < 0 or rest or length > DIRECTORY_MAX:
            raise ValueError(
                f"{url}: its end record (at byte {end} of {self.length}) states a central directory of {length} "
                f"bytes at byte {stated}, and the bytes before the end record start at {self.start}: that is not "
                f"the stated place plus a multiple of 2^32, so this is not a zip whose offsets wrapped at 4 GiB "
                f"(data before the zip, or a damaged one), or its directory is longer than {DIRECTORY_MAX} bytes")
        raw = _exactly(base, self.start, length)
        self.entries: dict[str, _Entry] = {}
        self._guess: dict[str, int] = {}                    # name -> where its header is, from the members before
        pos, behind = 0, 0
        while pos < len(raw):
            fixed = raw[pos:pos + 46]
            if len(fixed) != 46 or fixed[:4] != b"PK\x01\x02":
                raise ValueError(f"{url}: byte {self.start + pos} is not a central directory entry "
                                 f"({fixed[:4]!r}); the directory is {length} bytes from byte {self.start}")
            flags, method = struct.unpack("<2H", fixed[8:12])
            crc, packed, size = struct.unpack("<3L", fixed[16:28])
            n_name, n_extra, n_comment = struct.unpack("<3H", fixed[28:34])
            place = struct.unpack("<L", fixed[42:46])[0]
            name = raw[pos + 46:pos + 46 + n_name]
            extra = raw[pos + 46 + n_name:pos + 46 + n_name + n_extra]
            pos += 46 + n_name + n_extra + n_comment
            exact = self.zip64
            wide = _zip64_field(extra)
            if wide is not None:                            # the 64-bit values of those stated as 0xFFFFFFFF
                try:
                    if size == WRAP - 1:
                        size, wide = struct.unpack("<Q", wide[:8])[0], wide[8:]
                    if packed == WRAP - 1:
                        packed, wide = struct.unpack("<Q", wide[:8])[0], wide[8:]
                    if place == WRAP - 1:
                        place, exact = struct.unpack("<Q", wide[:8])[0], True
                except struct.error:
                    raise ValueError(f"{url}: the zip64 field of {name!r} is cut short") from None
            entry = _Entry(name.decode("utf-8" if flags & 0x800 else "cp437"), name, method, flags, crc, packed,
                           size, place, exact)
            # in the zip's own order a member starts behind the one before it: the least multiple that does
            turns = 0 if exact or not self.turns else max(0, -(-(behind - place) // WRAP))
            self._guess[entry.name] = place + turns * WRAP
            behind = self._guess[entry.name] + 30 + n_name + packed
            self.entries[entry.name] = entry                # of two entries with one name the later, as zipfile
        if not self.zip64 and len(self._guess) % 65536 != count % 65536:
            raise ValueError(f"{url}: its end record states {count} members and its directory holds "
                             f"{len(self._guess)}")

    @staticmethod
    def _end_record(tail: bytes) -> int:
        """Where in the zip's last bytes its end record starts: the last one whose comment ends with the file,
        else the last one; -1 without any."""
        last = at = tail.rfind(b"PK\x05\x06")
        while at >= 0:
            if at + 22 <= len(tail) and at + 22 + struct.unpack("<H", tail[at + 20:at + 22])[0] == len(tail):
                return at
            at = tail.rfind(b"PK\x05\x06", 0, at)
        return last if last >= 0 and last + 22 <= len(tail) else -1

    def data(self, entry: _Entry) -> int:
        """Where the member's data starts: behind its local file header, found at the member's stated place plus
        the multiple of 2^32 at which that header is the member's own."""
        where = f"{self.url}::{entry.name}"
        if entry.flags & 1:
            raise ValueError(f"{where} is encrypted")
        if entry.method not in (0, 8):
            raise ValueError(f"{where} is packed with zip method {entry.method} "
                             f"({METHODS.get(entry.method, 'unknown')}); this snippet reads stored and deflated "
                             "members")
        if entry.exact or not self.turns:
            places = [entry.stated]
        else:
            fits = [entry.stated + k * WRAP for k in range(self.turns + 1)
                    if entry.stated + k * WRAP + 30 + len(entry.raw) + entry.packed <= self.start]
            first = self._guess[entry.name]
            places = [p for p in fits if p == first] + [p for p in fits if p != first]
        for place in places:
            head = _exactly(self.base, place, 30 + len(entry.raw))
            if len(head) != 30 + len(entry.raw) or head[:4] != b"PK\x03\x04" or head[30:] != entry.raw:
                continue
            method, = struct.unpack("<H", head[8:10])
            crc, packed, size = struct.unpack("<3L", head[14:26])
            said = (crc, packed, size)      # zero with a data descriptor behind the data, 0xFFFFFFFF with zip64
            want = (entry.crc, entry.packed, entry.size)
            if method != entry.method or any(s != w and s not in (0, WRAP - 1) for s, w in zip(said, want)):
                continue                    # another member of that name (an older copy the directory dropped)
            n_name, n_extra = struct.unpack("<2H", head[26:30])
            start = place + 30 + n_name + n_extra
            if start + entry.packed > self.start:
                continue
            return start
        tried = ", ".join(str(p) for p in places) or "none (no place leaves room for it before the directory)"
        raise ValueError(
            f"{where}: no local file header with that name where the zip's directory puts it. The directory (at "
            f"byte {self.start} of {self.length}, stated as {self.stated}"
            + (f", so the zip has passed 4 GiB {self.turns} time(s) without zip64 records" if self.turns else "")
            + f") states byte {entry.stated} for it; bytes looked at: {tried}")

    def offers(self) -> str:
        """What the zip holds, for an error: its TIFF files folder by folder, each folder with the number of its
        files, their sizes and its first and last name."""
        files = [e for e in self.entries.values() if not e.name.endswith("/")]
        folders: dict[str, list[_Entry]] = {}
        for e in sorted((e for e in files if _is_tiff(e.name)), key=lambda e: e.name):
            folders.setdefault(e.name.rpartition("/")[0], []).append(e)
        lines = []
        for folder, held in folders.items():
            names = [e.name.rpartition("/")[2] for e in held]
            sizes = sorted(e.size for e in held)
            said = f"{sizes[0]:,} B" if sizes[0] == sizes[-1] else f"{sizes[0]:,} to {sizes[-1]:,} B"
            span = repr(names[0]) if len(names) == 1 else f"{names[0]!r} .. {names[-1]!r}"
            lines.append(f"{(folder + '/') if folder else '(top level)'}: {len(held)} ({said}): {span}")
        out = (f"its {sum(len(h) for h in folders.values())} TIFF files, by folder (a member's name is the folder "
               f"and the file name together): " + _quote(lines, "; ")) if lines else "it holds no .tif or .tiff file"
        others = sorted(e.name for e in files if not _is_tiff(e.name) and not _is_sidecar(e.name))
        if others:
            out += f". Other members: {_quote([repr(n) for n in others], ', ')}"
        return out


def _zip64_field(extra: bytes) -> bytes | None:
    """The data of the zip64 extended information field (id 1) among an entry's extra fields, or None."""
    pos = 0
    while pos + 4 <= len(extra):
        kind, n = struct.unpack("<2H", extra[pos:pos + 4])
        if kind == 1:
            return extra[pos + 4:pos + 4 + n]
        pos += 4 + n
    return None


def _quote(items: list[str], sep: str) -> str:
    return sep.join(items[:SHOWN]) + (f"{sep}... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _is_sidecar(name: str) -> bool:
    return name.startswith("__MACOSX/") or name.rpartition("/")[2].startswith("._")     # macOS resource forks


def _is_tiff(name: str) -> bool:
    return name.lower().endswith((".tif", ".tiff")) and not _is_sidecar(name)


class _Member(stdio.RawIOBase):
    """A seekable, read-only file of `_length` bytes whose bytes `_take` hands out. The first error a read
    raises is kept in `failed`: tifffile takes an OSError met while it walks a file's IFDs for the end of the
    file and goes on with the pages it has, so whoever opened the TIFF looks here afterwards."""

    def __init__(self, length: int):
        self._length, self._pos = length, 0
        self.failed: BaseException | None = None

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

    def _take(self, start: int, end: int) -> bytes:
        raise NotImplementedError

    def read(self, n: int | None = -1) -> bytes:
        end = self._length if n is None or n < 0 else min(self._length, self._pos + n)
        if end <= self._pos:
            return b""
        try:
            data = self._take(self._pos, end)
            if len(data) != end - self._pos:
                raise OSError(f"{len(data)} of the {end - self._pos} bytes from byte {self._pos} of the zip member "
                              "were read: the zip ends early")
        except BaseException as e:
            self.failed = self.failed or e
            raise
        self._pos = end
        return data

    def readall(self) -> bytes:
        return self.read(-1)

    def readinto(self, b) -> int:
        view = memoryview(b).cast("B")      # tifffile reads into arrays of wider items
        data = self.read(len(view))
        view[:len(data)] = data
        return len(data)


class _Part(_Member):
    """Bytes [offset, offset + length) of a seekable file as a file of its own. The place in the base file is set
    before every read."""

    def __init__(self, base: BinaryIO, offset: int, length: int):
        super().__init__(length)
        self._base, self._offset = base, offset

    def _take(self, start: int, end: int) -> bytes:
        return _exactly(self._base, self._offset + start, end - start)


class _Cursor:
    """An inflater somewhere in the stream: `out` inflated bytes are behind it, the last of them in `block`, and
    `fed` packed bytes have been handed to it (those it has not used yet are its `unconsumed_tail`)."""

    def __init__(self, inflater, out: int, fed: int):
        self.inflater, self.out, self.fed, self.block = inflater, out, fed, b""


class _Inflated(_Member):
    """A deflated zip member as a seekable file that holds neither its packed nor its inflated bytes.

    The stream is inflated forwards in blocks of at most BLOCK bytes. Whenever a pass comes `step` inflated bytes
    past the last kept state, a copy of the inflater (zlib's `copy`: its 32 KiB window and its place in the
    stream) is kept with the offsets it stands at. A read behind the cursor, or far ahead of it, starts from a
    copy of the kept state before it. The first pass to reach the member's end checks its length and CRC against
    the zip's directory entry."""

    def __init__(self, packed: BinaryIO, size: int, crc: int, name: str):
        super().__init__(size)
        self._packed, self._want, self._name = packed, crc, name
        self._step = max(STEP, -(-size // MARKS))
        self._marks: list[tuple[int, int, object]] = [(0, 0, zlib.decompressobj(-15))]   # (out, fed, inflater)
        self._at = [0]                      # the marks' inflated offsets, for bisect
        self._cursor = _Cursor(self._marks[0][2].copy(), 0, 0)
        self._crc, self._summed = 0, 0      # the CRC of the first `_summed` inflated bytes

    def _advance(self, c: _Cursor) -> None:
        """One more block from the cursor's inflater."""
        d = c.inflater
        if d.eof:
            raise OSError(f"zip member {self._name!r} inflates to {c.out} bytes, its directory entry says "
                          f"{self._length}")
        data = d.unconsumed_tail
        if not data:
            self._packed.seek(c.fed)
            data = self._packed.read(READ)
            if not data:
                raise OSError(f"zip member {self._name!r}: its deflate stream ends after {c.out} inflated bytes, "
                              f"its directory entry says {self._length}")
            c.fed += len(data)
        try:
            c.block = d.decompress(data, BLOCK)
        except zlib.error as e:
            raise OSError(f"zip member {self._name!r}: not a deflate stream at inflated byte {c.out} ({e})") from None
        start, c.out = c.out, c.out + len(c.block)
        if c.out > self._length:
            raise OSError(f"zip member {self._name!r} inflates to more than the {self._length} bytes its directory "
                          "entry says")
        if start <= self._summed < c.out:           # the first pass over these bytes
            self._crc = zlib.crc32(c.block[self._summed - start:], self._crc)
            self._summed = c.out
            if self._summed == self._length and self._crc != self._want:
                raise OSError(f"zip member {self._name!r} inflates to CRC {self._crc:08x}, its directory entry "
                              f"says {self._want:08x}")
        if c.out >= self._at[-1] + self._step and c.out < self._length:
            self._marks.append((c.out, c.fed, d.copy()))
            self._at.append(c.out)

    def _take(self, start: int, end: int) -> bytes:
        parts, pos = [], start
        while pos < end:
            c = self._cursor
            out, fed, kept = self._marks[bisect_right(self._at, pos) - 1]
            if pos < c.out - len(c.block) or out > c.out:           # behind the cursor, or a kept state is nearer
                c = self._cursor = _Cursor(kept.copy(), out, fed)
            if pos >= c.out:
                self._advance(c)
                continue
            first = pos - (c.out - len(c.block))
            piece = c.block[first:first + end - pos]
            parts.append(piece)
            pos += len(piece)
        return b"".join(parts)


class _Tiff:
    def __init__(self, tif: tifffile.TiffFile, fh: _Member, base: BinaryIO, access: str, where: str, axes: object):
        self.tif, self._fh, self._base, self.access, self._where = tif, fh, base, access, where
        s = tif.series[0]
        self._sound()               # before the pages are counted: a failed read ends tifffile's walk of the IFDs
        page = tuple(s.keyframe.shape)
        if tuple(s.shape[len(s.shape) - len(page):]) != page:
            raise ValueError(f"{where}: series shape {tuple(s.shape)} does not end in its page shape {page}")
        outer = tuple(s.shape[:len(s.shape) - len(page)])       # the dims that index pages
        planes = int(np.prod(outer))
        if s.is_truncated or len(s.pages) != planes:
            raise ValueError(f"{where}: tifffile's series 0 has shape {tuple(s.shape)} (axes {s.axes!r}), {planes} "
                             f"planes, but {len(s.pages)} pages (one IFD for several planes, as ImageJ writes a "
                             "stack over 4 GiB); this snippet reads a page per plane")
        tag = s.keyframe.tags.get("Orientation")
        try:
            turned = int(tag.value) if tag is not None else 1
        except (TypeError, ValueError):
            turned = 1
        if 2 <= turned <= 8:
            raise ValueError(f"{where}: its TIFF Orientation tag is {turned}: the file says its rows or columns "
                             "are not stored from the top left. This snippet presents pages as they are stored "
                             "and does not turn them, so it refuses the file instead of laying it mirrored over "
                             "its pair")
        self.dtype = np.dtype(s.dtype)
        self._outer, self._ndim = outer, len(s.shape)
        self._keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"]
        shape = tuple(s.shape[i] for i in self._keep)
        offered = f"tifffile reads {where} as axes {s.axes!r}, shape {tuple(s.shape)}"
        if axes is None:
            axes = "".join(AXIS.get(s.axes[i], "?") for i in self._keep)
            if "?" in axes or len(set(axes)) != len(axes):
                raise ValueError(f"{offered}, which does not map to czyx; set params.axes, one letter for each of "
                                 f"the {len(shape)} axes {shape} (with a reason in the binding)")
        elif not isinstance(axes, str) or len(axes) != len(shape):
            raise ValueError(f"params.axes {axes!r} must be one czyx letter for each of the {len(shape)} axes "
                             f"{shape} that are left when the axes of size 1 other than y and x are dropped; "
                             f"{offered}")
        self.axes, self.shape = axes, shape     # check_array (run by the harness) checks the letters
        self.voxel_size_nm = _voxel_size(tif, axes)
        self._lock = threading.Lock()
        self._last: tuple[int, np.ndarray] | None = None        # the last page decoded

    def __del__(self):          # the harness never closes arrays; the zip's handle goes with the array
        self.tif.close()
        self._base.close()

    def _sound(self) -> None:
        """Raise what a read of the member raised, if one did and tifffile went on without it."""
        if self._fh.failed is not None:
            raise self._fh.failed

    def _page(self, k: int) -> np.ndarray:
        with self._lock:        # the file has one place, and a deflated member one cursor
            if self._last is None or self._last[0] != k:
                self._sound()
                page = self.tif.asarray(key=k, series=0)
                self._sound()
                self._last = (k, page)
            return self._last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx: list[int | slice] = [0] * self._ndim               # dropped size-1 axes are index 0
        for i, a in zip(self._keep, self.axes):
            idx[i] = region.get(a, slice(None))
        n = len(self._outer)
        keys = np.arange(int(np.prod(self._outer))).reshape(self._outer)[tuple(idx[:n])]
        inner = tuple(idx[n:])
        pages = [self._page(int(k))[inner] for k in np.ravel(keys)]
        if not pages:
            return np.empty(np.shape(keys) + np.empty(self.tif.series[0].keyframe.shape, bool)[inner].shape,
                            self.dtype)
        return np.stack(pages).reshape(np.shape(keys) + pages[0].shape)


def _voxel_size(tif: tifffile.TiffFile, axes: str) -> dict[str, float] | None:
    """From OME PhysicalSize* or ImageJ unit/spacing + X/YResolution; None when the file doesn't say (a plain
    TIFF's resolution tags describe print size, not voxels)."""
    out = {}
    if tif.is_ome:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        for a in "zyx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if a in axes and v and unit in NM:
                out[a] = float(v) * NM[unit]
    elif tif.is_imagej and tif.imagej_metadata.get("unit") in NM:
        scale, tags = NM[tif.imagej_metadata["unit"]], tif.pages[0].tags
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = tags[tag].value if tag in tags else (0, 0)
            if num:
                out[a] = den / num * scale
        if "z" in axes and tif.imagej_metadata.get("spacing"):
            out["z"] = float(tif.imagej_metadata["spacing"]) * scale
    return out or None


def _split(url: str) -> tuple[str, str | None]:
    """(zip url, member or None), as `io` splits a url: at the first "::" of its path, not of an IPv6 host."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return (url, None) if at < 0 else (url[:at], url[at + 2:])


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one TIFF, '<zip url>::<member>'; got {len(src.urls)} urls")
    zip_url, member = _split(src.urls[0])
    try:
        base, ranged = io.open(zip_url), True       # the zip itself: its members' places are worked out here
    except NeedsFetch:                              # a server without Range: the whole zip, if the job's cap allows
        base, ranged = open(io.fetch(zip_url), "rb"), False
    if isinstance(base, stdio.RawIOBase):           # range reads: a buffer serves the small reads, and carries a
        base = stdio.BufferedReader(base, BUFFER)   # read at most that far past what was asked for
    else:
        ranged = False                              # a zip the cache holds whole
    try:
        z = _Zip(base, zip_url)
        entry = z.entries.get(member) if member else None
        if entry is None or entry.name.endswith("/"):
            said = (f"has no member {member!r}" if member else
                    "is a zip, and the url names no member of it: write '<zip url>::<member>'")
            raise ValueError(f"{zip_url} {said}; {z.offers()}")
        where = f"{zip_url}::{member}"
        packed = _Part(base, z.data(entry), entry.packed)
        stored = entry.method == 0
        fh = packed if stored else _Inflated(packed, entry.size, entry.crc, where)
        try:
            tif = tifffile.TiffFile(fh)
        except tifffile.TiffFileError as e:
            if fh.failed is not None:               # the member could not be read: that, not what tifffile made of it
                raise fh.failed from None
            raise ValueError(f"{where} is not a TIFF file ({e}); {z.offers()}") from None
        # a stored member of a zip read by range costs the planes asked for; anything else cost the whole file
        return _Tiff(tif, fh, base, "plane" if ranged and stored else "file", where, src.params.get("axes"))
    except BaseException:
        base.close()
        raise
