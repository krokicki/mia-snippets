"""One TIFF stack (multi-page or single page) that is a member of a zip, where that zip is itself a member of
another zip: the url is `<outer zip url>::<inner zip member>` and `params.member` names the TIFF in the inner
zip. Read with tifffile; a plain multi-page TIFF's pages are z (`zyx`), and the file's dtype is kept, signed
integers included (int32 instance ids).

A deflated inner zip cannot be read by range, so it is staged whole with `io.fetch` (inflated and CRC-checked by
the harness). The TIFF inside it is usually deflated too, and nothing may be written beside `io`'s staging, so
it is read in place: a deflate stream has no index, and this snippet makes one in memory. The first pass over the
member (tifffile reading the IFDs at open) keeps a copy of the inflater's state every few MiB; a later read
starts from the copy before the bytes it needs and inflates up to them. A page therefore costs its own bytes plus
at most one such step, the inflated TIFF is never held in memory, and the member's length and CRC are checked
when the pass reaches its end. A stored member is read at its offset.

Without `member`, or with one the zip does not hold, the error lists the inner zip's members with their sizes."""
import io as stdio
import struct
import threading
import zipfile
import zlib
from bisect import bisect_right
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-nested-zip-member-krokicki-241"
READ = 1 << 14      # packed bytes of a deflated member given to the inflater at a time
BLOCK = 1 << 20     # inflated bytes taken from it at a time
STEP = 1 << 21      # inflated bytes between two kept inflater states ...
MARKS = 1024        # ... or more, so that a member of any length keeps at most this many
SHOWN = 40          # names quoted in an error that lists what a zip holds
AXIS = {"Z": "z", "Q": "z", "I": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}   # tifffile letter -> czyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
METHODS = {zipfile.ZIP_STORED: "stored", zipfile.ZIP_DEFLATED: "deflate", 9: "deflate64", 12: "bzip2",
           14: "lzma", 93: "zstd", 95: "xz", 99: "AES-encrypted"}


class _Part(stdio.RawIOBase):
    """Bytes [offset, offset + length) of a seekable file as a file of its own. The place in the base file is set
    before every read, so several parts share one base."""

    def __init__(self, base: BinaryIO, offset: int, length: int):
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

    def readinto(self, b) -> int:
        view = memoryview(b).cast("B")      # tifffile reads into arrays of wider items
        data = self.read(len(view))
        view[:len(data)] = data
        return len(data)


class _Cursor:
    """An inflater somewhere in the stream: `out` inflated bytes are behind it, the last of them in `block`, and
    `fed` packed bytes have been handed to it (those it has not used yet are its `unconsumed_tail`)."""

    def __init__(self, inflater, out: int, fed: int):
        self.inflater, self.out, self.fed, self.block = inflater, out, fed, b""


class _Inflated(stdio.RawIOBase):
    """A deflated zip member as a seekable file that holds neither its packed nor its inflated bytes.

    The stream is inflated forwards in blocks of at most BLOCK bytes. Whenever a pass comes `step` inflated bytes
    past the last kept state, a copy of the inflater (zlib's `copy`: its 32 KiB window and its place in the
    stream) is kept with the offsets it stands at. A read behind the cursor, or far ahead of it, starts from a
    copy of the kept state before it. The first pass to reach the member's end checks its length and CRC against
    the zip's directory entry."""

    def __init__(self, packed: BinaryIO, size: int, crc: int, name: str):
        self._packed, self._size, self._want, self._name = packed, size, crc, name
        self._step = max(STEP, -(-size // MARKS))
        self._marks: list[tuple[int, int, object]] = [(0, 0, zlib.decompressobj(-15))]   # (out, fed, inflater)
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
            self._packed.seek(c.fed)
            data = self._packed.read(READ)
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

    def readinto(self, b) -> int:
        view = memoryview(b).cast("B")      # tifffile reads into arrays of wider items
        data = self.read(len(view))
        view[:len(data)] = data
        return len(data)


def _quote(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f", ... ({len(names) - SHOWN} more)" if len(names) > SHOWN else "")


def _is_tiff(name: str) -> bool:
    base = name.rpartition("/")[2]
    return base.lower().endswith((".tif", ".tiff")) and not base.startswith("._")   # ._x.tif: a macOS sidecar


def _offers(z: zipfile.ZipFile) -> str:
    """What a zip holds, for an error: its TIFF files first, each with its size, then the other files."""
    files = [i for i in z.infolist() if not i.is_dir()]
    tiffs = sorted((i for i in files if _is_tiff(i.filename)), key=lambda i: i.filename)
    others = sorted((i for i in files if not _is_tiff(i.filename)), key=lambda i: i.filename)
    shown = [f"{i.filename!r} ({i.file_size:,} B)" for i in tiffs]
    out = f"its TIFF files are: {_quote(shown)}" if shown else "it holds no .tif or .tiff file"
    if others:
        out += f"; other members: {_quote([repr(i.filename) for i in others])}"
    return out


def _open_zip(url: str, io: IO) -> tuple[BinaryIO, zipfile.ZipFile, bool]:
    """(the zip's bytes, its directory, whether they are read by range) for the zip at `url`, a plain url or
    `<outer zip url>::<inner zip member>`: by range when it can be, else staged whole with `io.fetch` (a deflated
    inner zip, a server without Range)."""
    path = url.find("/", url.find("://") + 3)       # as `io` splits: "::" in the path, not in an IPv6 host
    at = url.find("::", path) if path >= 0 else -1
    outer, inner = (url, "") if at < 0 else (url[:at], url[at + 2:])
    if "::" in inner:
        inner, _, rest = inner.partition("::")
        raise ValueError(f"the url names the zip that holds the TIFF, '<outer zip url>::<inner zip member>', and "
                         f"params.member names the TIFF in it: write the url as {outer}::{inner} and set "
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
        hint = (f"; it looks like the TIFF itself: this snippet reads a TIFF in a zip in a zip, and a TIFF that is "
                f"a member of the url's zip is tiff-zip-member-krokicki-17's" if inner and _is_tiff(inner) else "")
        raise ValueError(f"{url} is not a zip ({e}); the url names the zip that holds the TIFF{hint}") from None


def _member_file(base: BinaryIO, z: zipfile.ZipFile, url: str, member: object) -> tuple[BinaryIO, bool]:
    """(the TIFF's bytes as a seekable file, whether the member is stored) for the member named `member`."""
    if not isinstance(member, str) or member not in z.NameToInfo or z.NameToInfo[member].is_dir():
        said = "is not set" if member is None else f"{member!r} is not a file"
        raise ValueError(f"params.member {said} in {url}; it is the full name of one TIFF in that zip, and "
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
    packed = _Part(base, info.header_offset + 30 + name_len + extra_len, info.compress_size)
    if info.compress_type == zipfile.ZIP_STORED:
        return packed, True
    return _Inflated(packed, info.file_size, info.CRC, where), False


class _Tiff:
    def __init__(self, tif: tifffile.TiffFile, base: BinaryIO, access: str, where: str, axes: object):
        self.tif, self._base, self.access, self._where = tif, base, access, where
        s = tif.series[0]
        page = tuple(s.keyframe.shape)
        if tuple(s.shape[len(s.shape) - len(page):]) != page:
            raise ValueError(f"{where}: series shape {tuple(s.shape)} does not end in its page shape {page}")
        outer = tuple(s.shape[:len(s.shape) - len(page)])       # the dims that index pages
        planes = int(np.prod(outer))
        if s.is_truncated or len(s.pages) != planes:
            raise ValueError(f"{where}: tifffile's series 0 has shape {tuple(s.shape)} (axes {s.axes!r}), {planes} "
                             f"planes, but {len(s.pages)} pages (one IFD for several planes, as ImageJ writes a "
                             "stack over 4 GiB); this snippet reads a page per plane")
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

    def _page(self, k: int) -> np.ndarray:
        with self._lock:        # the file has one place, and a deflated member one cursor
            if self._last is None or self._last[0] != k:
                self._last = (k, self.tif.asarray(key=k, series=0))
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


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one TIFF: one url, the zip that holds it, and params.member; got "
                         f"{len(src.urls)} urls")
    url = src.urls[0]
    base, z, ranged = _open_zip(url, io)
    try:
        fh, stored = _member_file(base, z, url, src.params.get("member"))
        where = f"{url}::{src.params['member']}"
        try:
            tif = tifffile.TiffFile(fh)
        except tifffile.TiffFileError as e:
            raise ValueError(f"{where} is not a TIFF file ({e}); {_offers(z)}") from None
        # a stored member of a zip read by range costs the planes asked for; anything else cost the whole file
        return _Tiff(tif, base, "plane" if ranged and stored else "file", where, src.params.get("axes"))
    except BaseException:
        base.close()
        raise
