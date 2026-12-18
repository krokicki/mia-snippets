"""Single-channel TIFF stacks with a time axis (ImageJ hyperstacks and time series, OME-TIFF, plain multi-page
files) that are members of a zip, where that zip is usually itself a member of another zip: the url is
`<outer zip url>::<inner zip member>` (or a plain zip url) and `params.member` is the name of one TIFF in that zip
or an fnmatch glob over its members.

Every file is time points x planes x y x x by its own header (TZYX, TYX, ZYX, YX). The array is `zyx`: the planes
of the chosen files laid end to end, files in name order, and in a file time point by time point with z fastest.
`params.t` keeps one time point of every file, so that one TZYX file is a true z stack.

A deflated inner zip cannot be read by range, so it is staged whole with `io.fetch`. The TIFFs in it are deflated
too and up to several GB inflated, and nothing may be written beside `io`'s staging, so a member is read in place:
the deflate stream is inflated forwards in blocks, a copy of the inflater's state is kept every few MiB of the
first pass, and a later read starts from the copy before the bytes it needs. An ImageJ stack is read as ImageJ
reads it, from the first IFD and its description alone (the planes follow each other from the first strip), so
opening inflates the head of each file, not the file, and a read inflates up to the rows it is asked for."""
import io as stdio
import struct
import threading
import zipfile
import zlib
from bisect import bisect_right
from collections import OrderedDict
from fnmatch import fnmatchcase
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-timelapse-nested-zip-glob-i887"
READ = 1 << 16      # packed bytes of a deflated member given to the inflater at a time
BLOCK = 1 << 20     # inflated bytes taken from it at a time
STEP = 1 << 22      # inflated bytes between two kept inflater states ...
MARKS = 512         # ... or more, so that a member of any length keeps at most this many (about 40 KiB each)
OPEN = 8            # members whose stream (and kept states) stay open at once
SHOWN = 40          # names or folders quoted in an error that lists what a zip holds
GLOB = "*?["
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

    def readinto(self, b) -> int:
        view = memoryview(b).cast("B")      # tifffile reads into arrays of wider items
        data = self.read(len(view))
        view[:len(data)] = data
        return len(data)


class _File:
    """One TIFF of the array: `t` time points of `z` planes of `page` (ny, nx). `offsets[k]` is where plane k
    (k = time point * z + plane) starts in the file when its bytes are stored as they are returned, one run a
    plane; otherwise `pages[k]` is its page in tifffile's series 0, decoded by tifffile."""

    def __init__(self, info: zipfile.ZipInfo, t: int, z: int, page: tuple[int, int], stored: np.dtype,
                 offsets: np.ndarray | None, pages: np.ndarray | None, voxel: dict[str, float], said: str):
        self.info, self.t, self.z, self.page, self.stored = info, t, z, page, stored
        self.offsets, self.pages, self.voxel, self.said = offsets, pages, voxel, said


def _quote(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f", ... ({len(names) - SHOWN} more)" if len(names) > SHOWN else "")


def _is_tiff(name: str) -> bool:
    return name.rpartition("/")[2].lower().endswith((".tif", ".tiff"))


def _sidecar(name: str) -> bool:
    """A macOS resource fork (`__MACOSX/...`, `._x.tif`): never an image, and no glob takes it."""
    return name.startswith("__MACOSX/") or name.rpartition("/")[2].startswith("._")


def _groups(files: list[tuple[str, str]]) -> str:
    """`files` as (kind, name): each kind once, with how many files are of it and the first one's name."""
    kinds: dict[str, list[str]] = {}
    for kind, name in files:
        kinds.setdefault(kind, []).append(name)
    return _quote([f"{kind}: {len(names)} file{'s' * (len(names) > 1)}, e.g. {names[0]!r}"
                   for kind, names in kinds.items()])


def _offers(z: zipfile.ZipFile) -> str:
    """What a zip holds, for an error: its TIFF files with their sizes, by folder when there are many."""
    files = sorted((i for i in z.infolist() if not i.is_dir() and not _sidecar(i.filename)), key=lambda i: i.filename)
    tiffs = [i for i in files if _is_tiff(i.filename)]
    others = [i.filename for i in files if not _is_tiff(i.filename)]
    if not tiffs:
        out = "it holds no .tif or .tiff file"
    elif len(tiffs) <= SHOWN:
        out = "its TIFF files are: " + ", ".join(f"{i.filename!r} ({i.file_size:,} B)" for i in tiffs)
    else:
        folders: dict[str, list[zipfile.ZipInfo]] = {}
        for i in tiffs:
            folders.setdefault(i.filename.rpartition("/")[0], []).append(i)
        out = f"it holds {len(tiffs)} TIFF files, by folder: " + _quote(
            [f"{(d + '/') if d else '(top level)'!r} {len(m)} (e.g. {m[0].filename!r}, {m[0].file_size:,} B)"
             for d, m in folders.items()])
    if others:
        out += f"; other members: {_quote([repr(n) for n in others])}"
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
        raise ValueError(f"the url names the zip that holds the TIFFs, '<outer zip url>::<inner zip member>', and "
                         f"params.member names the TIFFs in it: write the url as {outer}::{inner} and set "
                         f"params.member to {rest!r}; got {url}")
    if any(ch in inner for ch in GLOB):
        raise ValueError(f"the url names one zip, and the glob over its TIFFs goes into params.member; got {url}")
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
        raise ValueError(f"{url} is not a zip ({e}); the url names the zip that holds the TIFFs, and params.member "
                         "the TIFFs in it") from None


def _select(z: zipfile.ZipFile, url: str, member: object) -> list[zipfile.ZipInfo]:
    """The members `params.member` names: the one of that name, else those its glob matches, sorted by name."""
    if isinstance(member, str) and member in z.NameToInfo and not z.NameToInfo[member].is_dir():
        return [z.NameToInfo[member]]
    if isinstance(member, str) and any(ch in member for ch in GLOB):
        found = sorted((i for i in z.infolist() if not i.is_dir() and not _sidecar(i.filename)
                        and fnmatchcase(i.filename, member)), key=lambda i: i.filename)
        if found:
            return found
        said = f"{member!r} matches no file"
    else:
        said = "is not set" if member is None else f"{member!r} is not a file"
    raise ValueError(f"params.member {said} in {url}; it is the full name of one TIFF in that zip, or a glob over "
                     f"the names (fnmatch; `*` also crosses `/`), e.g. 'folder/*.tif'; {_offers(z)}")


def _stream(base: BinaryIO, info: zipfile.ZipInfo, where: str) -> BinaryIO:
    """A member's bytes as a seekable file."""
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
        return packed
    return _Inflated(packed, info.file_size, info.CRC, where)


def _next_ifd(fh: BinaryIO, tif: tifffile.TiffFile, offset: int) -> int:
    """The offset of the IFD that follows the one at `offset` (0: none), from its own last word."""
    order = "<" if tif.byteorder == "<" else ">"
    count, entry, word = ("Q", 20, "Q") if tif.is_bigtiff else ("H", 12, "I")   # entry count, entry bytes, offset
    fh.seek(offset)
    n = struct.unpack(order + count, fh.read(struct.calcsize(count)))[0]
    fh.seek(offset + struct.calcsize(count) + entry * n)
    return struct.unpack(order + word, fh.read(struct.calcsize(word)))[0]


def _run(page: tifffile.TiffPage | tifffile.TiffFrame, nbytes: int) -> int | None:
    """Where a page's image starts when it is one run of `nbytes` bytes in the file, else None."""
    offsets, counts = page.dataoffsets, page.databytecounts
    if not offsets or sum(counts) != nbytes:
        return None
    if any(offsets[i] + counts[i] != offsets[i + 1] for i in range(len(offsets) - 1)):
        return None
    return int(offsets[0])


def _voxel(tif: tifffile.TiffFile, first: tifffile.TiffPage, z: int) -> dict[str, float]:
    """nm per pixel as the file states it: OME PhysicalSize*, or ImageJ's unit with X/YResolution and spacing. A
    plain TIFF's resolution tags are a print size, not a pixel size. z only for a file that has z planes."""
    out: dict[str, float] = {}
    if tif.is_ome:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        for a in "zyx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if v and unit in NM and float(v) > 0:
                out[a] = float(v) * NM[unit]
    elif tif.is_imagej and (tif.imagej_metadata or {}).get("unit") in NM:
        scale = NM[tif.imagej_metadata["unit"]]
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = first.tags[tag].value if tag in first.tags else (0, 0)
            if num and den:
                out[a] = den / num * scale
        spacing = tif.imagej_metadata.get("spacing")
        if isinstance(spacing, (int, float)) and spacing > 0:
            out["z"] = float(spacing) * scale
    if z == 1:
        out.pop("z", None)
    return out


def _scan(fh: BinaryIO, tif: tifffile.TiffFile, info: zipfile.ZipInfo, where: str) -> _File:
    """What one TIFF holds, from its headers: no pixel is decoded."""
    first = tif.pages.first
    if first.dtype is None or len(first.shape) != 2:
        raise ValueError(f"{where}: its pages are {first.shape} (axes {first.axes!r}, {first.samplesperpixel} "
                         f"samples a pixel, {first.bitspersample} bits); this snippet reads single-channel "
                         "(grey or palette-indexed) pages")
    page, nbytes = (int(first.shape[0]), int(first.shape[1])), int(first.nbytes)
    stored = np.dtype(first.dtype).newbyteorder("<" if tif.byteorder == "<" else ">")
    final = bool(first.is_final)       # uncompressed, one run, no predictor: the bytes are the pixels
    if tif.is_imagej:
        # ImageJ reads its own stacks from the first IFD and the description: `images` planes follow each other
        # from the first strip, channels fastest, then slices, then frames. The other IFDs, where there are any,
        # come after the pixels: reading them would inflate the whole member.
        meta = tif.imagej_metadata or {}
        frames, slices, channels = (int(meta.get(k, 1)) for k in ("frames", "slices", "channels"))
        if channels > 1:
            raise ValueError(f"{where} is an ImageJ stack of {channels} channels (frames={frames}, "
                             f"slices={slices}); this snippet reads single-channel files")
        if "frames" not in meta and "slices" not in meta:
            slices = int(meta.get("images", 1))         # a stack without a hyperstack line: its images are slices
        planes = frames * slices
        start = _run(first, nbytes)
        if final and start is not None and min(frames, slices) >= 1 and start + planes * nbytes <= info.file_size:
            follows = _next_ifd(fh, tif, first.offset)
            if follows == 0 and planes >= 1 or follows >= start + planes * nbytes and planes > 1:
                offsets = start + nbytes * np.arange(planes, dtype=np.int64)
                said = f"ImageJ frames={frames} slices={slices}"
                return _File(info, frames, slices, page, stored, offsets, None, _voxel(tif, first, slices), said)
    s = tif.series[0]                   # every other layout: tifffile's series (it reads the IFDs it needs)
    keep = [(a, int(n)) for a, n in zip(s.axes, s.shape) if n > 1 or a in "YX"]
    axes, shape = "".join(a for a, _ in keep), tuple(n for _, n in keep)
    said = f"tifffile axes {s.axes!r} shape {tuple(s.shape)}"
    outer = axes[:-2]
    if axes[-2:] != "YX" or shape[-2:] != page or outer.count("T") > 1 or len(outer) > 2 or (
            len(outer) == 2 and "T" not in outer) or any(a in "CS" for a in outer):
        raise ValueError(f"{where}: {said}; this snippet reads single-channel files of at most a time axis (T) and "
                         "one plane axis before y and x")
    grid = np.arange(int(np.prod(shape[:-2]))).reshape(shape[:-2])
    if outer in ("T", "TZ", "TI", "TQ"):
        t = shape[0]
    elif len(outer) == 2:               # the time axis is the fast one (OME DimensionOrder XYTZC)
        t, grid = shape[1], grid.T
    else:                               # no time axis, or pages the file does not name
        t = 1
    order = np.ravel(grid)
    z = len(order) // t
    pages = list(s.pages)
    if len(pages) == 1 and len(order) > 1:      # one IFD for every plane (a series tifffile calls truncated)
        start = _run(first, nbytes)
        if not final or start is None or start + len(order) * nbytes > info.file_size:
            raise ValueError(f"{where}: {said} in one IFD whose data is not {len(order)} uncompressed planes in a "
                             f"row ({info.file_size:,} B in the file)")
        offsets = (start + nbytes * order).astype(np.int64)
        return _File(info, t, z, page, stored, offsets, None, _voxel(tif, first, z), said)
    if len(pages) != len(order) or any(p is None or p.parent is not tif for p in pages):
        raise ValueError(f"{where}: {said}, {len(order)} planes, but {len(pages)} pages in this file (pages kept "
                         "in other files, or several planes a page); this snippet reads a page per plane")
    runs = [_run(p, nbytes) for p in pages] if final else [None]
    if all(r is not None for r in runs):
        return _File(info, t, z, page, stored, np.array(runs, np.int64)[order], None, _voxel(tif, first, z), said)
    return _File(info, t, z, page, stored, None, order, _voxel(tif, first, z), said)


class _Run:
    """The planes of the files, end to end, as zyx."""

    axes = "zyx"

    def __init__(self, base: BinaryIO, files: list[_File], names: list[str], t: int | None, access: str,
                 url: str, voxel: dict[str, float] | None):
        self._base, self._files, self._names, self._t, self.access, self._url = base, files, names, t, access, url
        counts = [f.z if t is not None else f.t * f.z for f in files]
        self._starts = np.concatenate(([0], np.cumsum(counts))).astype(np.int64)    # file k: [starts[k], starts[k+1])
        self.shape = (int(self._starts[-1]), *files[0].page)
        self.dtype = np.dtype(files[0].stored).newbyteorder("=")
        self.voxel_size_nm = voxel
        self._lock = threading.Lock()
        self._open: OrderedDict[int, tuple[BinaryIO, tifffile.TiffFile | None]] = OrderedDict()
        self._last: tuple[int, int, np.ndarray] | None = None       # the last page decoded: (file, plane, pixels)

    def __del__(self):          # the harness never closes arrays; the zip's handle goes with the array
        for _, tif in getattr(self, "_open", {}).values():
            if tif is not None:
                tif.close()
        self._base.close()

    def _handle(self, k: int, parse: bool) -> tuple[BinaryIO, tifffile.TiffFile | None]:
        """File k's stream, and its TiffFile when `parse` is set; the OPEN files read last stay open."""
        fh, tif = self._open.pop(k, (None, None))
        if fh is None:
            fh = _stream(self._base, self._files[k].info, f"{self._url}::{self._names[k]}")
        if parse and tif is None:
            tif = tifffile.TiffFile(fh)
        self._open[k] = (fh, tif)
        while len(self._open) > OPEN:
            _, (_, old) = self._open.popitem(last=False)
            if old is not None:
                old.close()
        return fh, tif

    def _rows(self, k: int, plane: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of plane `plane` of file k."""
        f = self._files[k]
        ny, nx = f.page
        if f.offsets is not None:
            fh, _ = self._handle(k, False)
            row = nx * f.stored.itemsize
            fh.seek(int(f.offsets[plane]) + lo * row)
            data = fh.read((hi - lo) * row)
            if len(data) != (hi - lo) * row:
                raise OSError(f"{self._url}::{self._names[k]}: plane {plane} ends after {len(data)} of "
                              f"{(hi - lo) * row} bytes")
            return np.frombuffer(data, f.stored).reshape(hi - lo, nx)
        if self._last is None or self._last[:2] != (k, plane):
            _, tif = self._handle(k, True)
            pixels = tif.series[0].pages[int(f.pages[plane])].asarray()
            self._last = (k, plane, np.asarray(pixels).reshape(ny, nx))
        return self._last[2][lo:hi]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        nz, ny, nx = self.shape
        zs = np.arange(nz)[region.get("z", slice(None))]
        ys = np.arange(ny)[region.get("y", slice(None))]
        xs = region.get("x", slice(None))
        shape = np.empty((ny, nx), bool)[region.get("y", slice(None)), xs].shape
        if np.size(zs) == 0 or np.size(ys) == 0:
            return np.empty(np.shape(zs) + shape, self.dtype)
        lo, hi = int(np.min(ys)), int(np.max(ys)) + 1
        planes = []
        with self._lock:        # the zip has one place, and a deflated member one cursor
            for g in np.ravel(zs):
                k = int(np.searchsorted(self._starts, g, side="right")) - 1
                f, p = self._files[k], int(g - self._starts[k])
                rows = self._rows(k, p if self._t is None else self._t * f.z + p, lo, hi)
                planes.append(rows[ys - lo][..., xs].astype(self.dtype, copy=False))
        if np.ndim(zs) == 0:
            return np.array(planes[0])          # a copy: never a view of the page kept in `_last`
        return np.stack(planes)


def _common_voxel(files: list[_File]) -> dict[str, float] | None:
    """The pixel sizes that every file states, and states alike (a file without z planes states no z)."""
    out = {}
    for a in "zyx":
        values = [f.voxel.get(a) for f in files]
        if all(v is not None for v in values) and max(values) - min(values) <= 1e-6 * max(values):
            out[a] = float(values[0])
    return out or None


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} takes one url, the zip that holds the TIFFs ('<outer zip url>::<inner zip "
                         f"member>' or a plain zip url), and params.member for the TIFFs in it; got "
                         f"{len(src.urls)} urls")
    url, t = src.urls[0], src.params.get("t")
    if t is not None and (isinstance(t, bool) or not isinstance(t, int) or t < 0):
        raise ValueError(f"params.t {t!r} must be a whole number from 0: the one time point to keep of every file")
    base, z, ranged = _open_zip(url, io)
    try:
        infos = _select(z, url, src.params.get("member"))
        names = [i.filename for i in infos]
        files: list[_File] = []
        kept: list[tuple[BinaryIO, tifffile.TiffFile]] = []
        for info in infos:
            where = f"{url}::{info.filename}"
            fh = _stream(base, info, where)
            try:
                tif = tifffile.TiffFile(fh)
            except tifffile.TiffFileError as e:
                hint = "; params.member chooses the TIFFs: narrow its glob" if len(infos) > 1 else ""
                raise ValueError(f"{where} is not a TIFF file ({e}){hint}; {_offers(z)}") from None
            files.append(_scan(fh, tif, info, where))
            kept.append((fh, tif))
            if len(kept) > OPEN:
                kept.pop(0)[1].close()
        kinds = [(f"{f.page[0]} x {f.page[1]} {np.dtype(f.stored).newbyteorder('=').name}", n)
                 for f, n in zip(files, names)]
        if len({k for k, _ in kinds}) > 1:
            raise ValueError(f"params.member {src.params.get('member')!r} matches files of several page sizes or "
                             f"dtypes in {url}, which do not make one array: {_groups(kinds)}; narrow the glob to "
                             "one kind (one array per kind)")
        if t is not None and any(t >= f.t for f in files):
            least = min(f.t for f in files)
            have = _groups([(f"{f.t} time point(s), {f.z} plane(s) each ({f.said})", n) for f, n in zip(files, names)])
            raise ValueError(f"params.t {t} is outside the time points of a file in {url}: {have}; t can be 0 to "
                             f"{least - 1} for all of them (a file without a time axis has the one time point 0); "
                             "leave t out to have every time point")
        stored = all(i.compress_type == zipfile.ZIP_STORED for i in infos)
        raw = all(f.offsets is not None for f in files)
        access = "file" if not ranged else "plane" if stored and raw else "chunk"
        voxel = None if src.params.get("ignore_voxel_size") else _common_voxel(files)
        run = _Run(base, files, names, t, access, url, voxel)
        for k, pair in zip(range(len(files) - len(kept), len(files)), kept):
            run._open[k] = pair
        return run
    except BaseException:
        base.close()
        raise
