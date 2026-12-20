"""A time series kept as multi-page TIFFs that are members of one zip, usually deflated, as ONE array with a
`t` axis: the urls are `<zip url>::<member>` or `<zip url>::<glob>`, and `params.pages` says what the pages of a
file are.

- `pages: t`: every page is a frame. The array is `tyx`: the pages of the file in page order (of several files:
  file after file, in the order of the number in their names).
- `pages: z`: a file is one time point and its pages are that time point's planes. The array is `tzyx`, frame i
  being the file with the i-th smallest number in its name.

The files are single-channel, uncompressed, and their pages follow each other from the first strip (as ImageJ and
tifffile write them): an ImageJ stack of over 4 GB, which has one IFD and counts its images in its description,
is read like any other. That layout is checked from each file's first IFD, never assumed.

A deflated member has no place to start reading but its beginning, so nothing is inflated that a read does not
need. Opening reads the zip's directory and the first IFD of one file of each size (the first block of its
deflate stream). A read inflates the member it touches up to the rows it wants, through a seekable inflater that
keeps a copy of its state every few MiB, so a later read starts from the state before it and not from the
member's beginning. Neither the packed nor the inflated member is ever held whole, in memory or on disk."""
import io as stdio
import json
import re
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

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "tiff-zip-time-series-inflate-i1285"
READ = 1 << 16      # packed bytes given to the inflater at a time
BLOCK = 1 << 20     # inflated bytes taken from it at a time
STEP = 1 << 23      # inflated bytes between two kept inflater states ...
MARKS = 256         # ... or more, so that a member of any length keeps at most this many (about 40 KiB each)
GRID = 1 << 20      # `io` fetches and keeps a file in blocks of this size: a read of packed bytes ends on one
PIECE = 8 * GRID    # one range request of `io`
AHEAD = 4 * PIECE   # the most packed bytes asked for in one read: four requests side by side
SPARE = 1 << 17     # packed bytes asked for beyond the estimate of what a read needs (and 1/16 of the estimate)
OPEN = 8            # members whose stream (and kept states) stay open at once
NEAR = 1 << 20      # a first IFD further into its file than this is behind the pixels
TAIL = 1 << 26      # the most bytes behind a file's last page that are inflated to check the member's CRC
SHOWN = 40          # kinds of files quoted in an error that lists what a zip holds
GLOB = "*?["
PAGES = {"t": "every page is a frame: the array is tyx, the pages in page order, files in the order of the number "
              "in their names",
         "z": "a file is one time point and its pages are its planes: the array is tzyx, a file per frame in the "
              "order of the number in the names"}
METHODS = {zipfile.ZIP_STORED: "stored", zipfile.ZIP_DEFLATED: "deflate", 9: "deflate64", 12: "bzip2",
           14: "lzma", 93: "zstd", 95: "xz", 99: "AES-encrypted"}


class _Part(stdio.RawIOBase):
    """Bytes [offset, offset + length) of a seekable file as a file of its own (a stored member). The place in the
    base file is set before every read, so several parts share one base."""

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
    the zip's directory entry; a read of a file's last page goes on to that end (`finish`).

    The packed bytes are `packed` bytes of `base` from `where`. They are asked for in one read as far as the
    inflated offset a read ends at is expected to need them (`aim`, when the caller knows it will go further),
    by the member's own ratio and a little more, and where a stream is read on and on, an eighth of what is
    behind the cursor: `io` turns a long read into range requests of 8 MiB, four at a time, where reads of the
    inflater's own size would each be a request of 1 MiB."""

    def __init__(self, base: BinaryIO, where: int, packed: int, size: int, crc: int, name: str):
        self._base, self._where, self._packed, self._size, self._want, self._name = base, where, packed, size, crc, name
        self._step = max(STEP, -(-size // MARKS))
        self._marks: list[tuple[int, int, object]] = [(0, 0, zlib.decompressobj(-15))]   # (out, fed, inflater)
        self._at = [0]                      # the marks' inflated offsets, for bisect
        self._cursor = _Cursor(self._marks[0][2].copy(), 0, 0)
        self._crc, self._summed, self._pos = 0, 0, 0     # the CRC of the first `_summed` inflated bytes
        self._held: tuple[int, bytes] = (0, b"")         # packed bytes in memory: (their offset, the bytes)
        self._far = 0                       # packed bytes asked of the base so far: those are in `io`'s block cache
        self.aim = 0                        # the inflated offset the caller will read up to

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

    def _more(self, c: _Cursor, upto: int) -> bytes:
        """The next packed bytes for the cursor's inflater, which is to reach the inflated offset `upto`."""
        at, held = self._held
        if not at <= c.fed < at + len(held):
            left = self._packed - c.fed
            if left <= 0:
                raise OSError(f"zip member {self._name!r}: its deflate stream ends after {c.out} inflated bytes, "
                              f"its directory entry says {self._size}")
            want = 1                        # bytes fetched before: to the end of their block of the cache
            if c.fed >= self._far:
                need = (max(upto, self.aim, c.out) - c.out) * self._packed / max(self._size, 1)
                want = min(AHEAD, max(int(need * 17 / 16) + SPARE, min(PIECE, c.fed // 8)))
            start = self._where + c.fed
            stop = min(self._where + self._packed, -(-(start + want) // GRID) * GRID)
            self._base.seek(start)
            held = self._base.read(stop - start)
            if not held:
                raise OSError(f"zip member {self._name!r}: the zip ends inside its deflate stream")
            at, self._held, self._far = c.fed, (c.fed, held), max(self._far, c.fed + len(held))
        data = held[c.fed - at:c.fed - at + READ]
        c.fed += len(data)
        return data

    def _advance(self, c: _Cursor, upto: int) -> None:
        """One more block from the cursor's inflater."""
        d = c.inflater
        if d.eof:
            raise OSError(f"zip member {self._name!r} inflates to {c.out} bytes, its directory entry says {self._size}")
        data = d.unconsumed_tail or self._more(c, upto)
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
                self._advance(c, end)
                continue
            first = self._pos - (c.out - len(c.block))
            piece = c.block[first:first + end - self._pos]
            parts.append(piece)
            self._pos += len(piece)
        at, held = self._held
        if len(held) > GRID:                # a long read is not kept: what the cursor has not had of it, if little
            rest = held[max(0, self._cursor.fed - at):]
            self._held = (max(at, self._cursor.fed), rest) if len(rest) <= GRID else (0, b"")
        return b"".join(parts)

    def readall(self) -> bytes:
        return self.read(-1)

    def readinto(self, b) -> int:
        view = memoryview(b).cast("B")      # tifffile reads into arrays of wider items
        data = self.read(len(view))
        view[:len(data)] = data
        return len(data)

    def finish(self) -> None:
        """Inflate what is left behind the place of the last read, when no pass has been there: the member's
        length and CRC are checked at its end."""
        while self._summed < self._size and self._pos < self._size:
            self.read(BLOCK)


class _Head:
    """What a file's first IFD says: its `page` (ny, nx), the dtype as `stored`, the offset `start` of the first
    page's pixels, the `count` of pages that follow each other from there, `says` what the header calls the
    pages ('t', 'z' or None), and `said`, the header's words for an error."""

    def __init__(self, page: tuple[int, int], stored: np.dtype, start: int, count: int, says: str | None, said: str):
        self.page, self.stored, self.start, self.count, self.says, self.said = page, stored, start, count, says, said
        self.nbytes = page[0] * page[1] * stored.itemsize

    def kind(self) -> str:
        return f"{self.count} page{'s' * (self.count != 1)} of {self.page[0]} x {self.page[1]} " \
               f"{self.stored.newbyteorder('=').name}"


def _quote(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f", ... ({len(names) - SHOWN} more)" if len(names) > SHOWN else "")


def _is_tiff(name: str) -> bool:
    return name.rpartition("/")[2].lower().endswith((".tif", ".tiff"))


def _sidecar(name: str) -> bool:
    """A macOS resource fork (`__MACOSX/...`, `._x.tif`): never an image, and no glob takes it."""
    return name.startswith("__MACOSX/") or name.rpartition("/")[2].startswith("._")


def _kinds(infos: list[zipfile.ZipInfo]) -> str:
    """Files by the pattern of their names (every run of digits as `#`): how many there are of each, their sizes
    and the first one's name. A zip of many numbered files is a few lines, and a glob is read off them."""
    kinds: dict[str, list[zipfile.ZipInfo]] = {}
    for i in infos:
        kinds.setdefault(re.sub(r"\d+", "#", i.filename), []).append(i)
    out = []
    for pattern, members in kinds.items():
        sizes = sorted({i.file_size for i in members})
        size = f"{sizes[0]:,} B" if len(sizes) == 1 else f"{sizes[0]:,} to {sizes[-1]:,} B"
        out.append(f"{pattern!r}: {len(members)} file{'s' * (len(members) > 1)} of {size}, e.g. "
                   f"{members[0].filename!r}")
    return _quote(out)


def _offers(z: zipfile.ZipFile) -> str:
    """What a zip holds, for an error: its TIFF files by name pattern, with their uncompressed sizes."""
    files = sorted((i for i in z.infolist() if not i.is_dir() and not _sidecar(i.filename)), key=lambda i: i.filename)
    tiffs = [i for i in files if _is_tiff(i.filename)]
    others = [i for i in files if not _is_tiff(i.filename)]
    out = f"its {len(tiffs)} TIFF files are, with # for a number: {_kinds(tiffs)}" if tiffs else (
        "it holds no .tif or .tiff file")
    if others:
        out += f"; other members: {_kinds(others)}"
    return out


def _split(url: str) -> tuple[str, str]:
    """(zip url, member name or glob) of `<zip url>::<member>`, split as `io` splits it."""
    path = url.find("/", url.find("://") + 3)       # "::" in the path, not in an IPv6 host
    at = url.find("::", path) if path >= 0 else -1
    if at < 0 or not url[at + 2:]:
        raise ValueError(f"{NAME} reads TIFFs that are members of a zip: a url is `<zip url>::<member>` or "
                         f"`<zip url>::<glob>`; got {url}")
    return url[:at], url[at + 2:]


def _open_zip(url: str, io: IO) -> tuple[BinaryIO, zipfile.ZipFile]:
    """(the zip's bytes, its directory) for the zip at `url`, read by range."""
    base = io.open(url)
    try:
        if isinstance(base, stdio.RawIOBase):   # range reads: one buffer of a block serves zipfile's small reads
            buffered = stdio.BufferedReader(base, GRID)
            z = zipfile.ZipFile(buffered)
            buffered.detach()                   # the members are read from `base` itself, in long reads
        else:
            z = zipfile.ZipFile(base)
    except zipfile.BadZipFile as e:
        base.close()
        raise ValueError(f"{url} is not a zip ({e}); a url is `<zip url>::<member or glob>`") from None
    except BaseException:
        base.close()
        raise
    return base, z


def _select(z: zipfile.ZipFile, url: str, members: list[str]) -> list[zipfile.ZipInfo]:
    """The files the urls name: for each, the member of that name, else those its glob matches."""
    found: dict[str, zipfile.ZipInfo] = {}
    for member in members:
        if member in z.NameToInfo and not z.NameToInfo[member].is_dir():
            hits = [z.NameToInfo[member]]
        elif any(ch in member for ch in GLOB):
            hits = [i for i in z.infolist() if not i.is_dir() and not _sidecar(i.filename)
                    and fnmatchcase(i.filename, member)]
        else:
            hits = []
        other = [i for i in hits if not _is_tiff(i.filename)]
        if not hits or other:
            said = f"matches {len(other)} file{'s' * (len(other) > 1)} not named .tif or .tiff ({_kinds(other)})" if (
                other) else "matches no file" if any(ch in member for ch in GLOB) else "is not a file"
            raise ValueError(f"{member!r} {said} in {url}; a url names one TIFF in that zip in full, or a glob over "
                             f"the names (fnmatch; `*` also crosses `/`), e.g. '{url}::*/stack_*.tif'; {_offers(z)}")
        for i in hits:
            found[i.filename] = i
    return sorted(found.values(), key=lambda i: i.filename)


def _order(infos: list[zipfile.ZipInfo], url: str) -> tuple[list[zipfile.ZipInfo], list[int]]:
    """The files in the order they were taken, and the number of each: the one number in their names that differs
    from file to file, read as a number (`frame_2` before `frame_10`). Names that differ in anything else, or in
    two numbers, do not say their order and are refused."""
    if len(infos) == 1:
        return infos, [0]
    parts = [re.split(r"(\d+)", i.filename) for i in infos]     # text, digits, text, ..., text
    hint = (f"; the files of one series are named alike but for one number, which orders them. The urls match in "
            f"{url}, with # for a number: {_kinds(infos)}")
    if len({tuple(p[0::2]) for p in parts}) > 1:
        raise ValueError(f"the {len(infos)} files differ in more than a number in their names, which says nothing "
                         f"of their order{hint}")
    varying = [j for j in range(1, len(parts[0]), 2) if len({p[j] for p in parts}) > 1]
    if len(varying) != 1:
        raise ValueError(f"the {len(infos)} files differ in {len(varying)} numbers of their names "
                         f"({infos[0].filename!r}, {infos[-1].filename!r}): which of them is time is not "
                         f"said{hint}")
    numbers = [int(p[varying[0]]) for p in parts]
    if len(set(numbers)) != len(numbers):
        raise ValueError(f"two of the {len(infos)} files have the same number in their names{hint}")
    order = sorted(range(len(infos)), key=numbers.__getitem__)
    return [infos[j] for j in order], [numbers[j] for j in order]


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
    data = info.header_offset + 30 + name_len + extra_len
    if info.compress_type == zipfile.ZIP_STORED:
        return stdio.BufferedReader(_Part(base, data, info.compress_size), READ)
    return _Inflated(base, data, info.compress_size, info.file_size, info.CRC, where)


def _first_ifd(fh: BinaryIO, where: str) -> int:
    """The offset of the file's first IFD, from its first 16 bytes."""
    fh.seek(0)
    lead = fh.read(16)
    order = {b"II": "<", b"MM": ">"}.get(lead[:2])
    magic = struct.unpack(order + "H", lead[2:4])[0] if order and len(lead) == 16 else 0
    if magic == 42:
        return struct.unpack(order + "I", lead[4:8])[0]
    if magic == 43:
        return struct.unpack(order + "Q", lead[8:16])[0]
    raise ValueError(f"{where} is not a TIFF file (it starts with {lead[:4]!r})")


def _next_ifd(fh: BinaryIO, tif: tifffile.TiffFile, offset: int) -> int:
    """The offset of the IFD that follows the one at `offset` (0: none), from its own last word."""
    order = "<" if tif.byteorder == "<" else ">"
    count, entry, word = ("Q", 20, "Q") if tif.is_bigtiff else ("H", 12, "I")   # entry count, entry bytes, offset
    fh.seek(offset)
    n = struct.unpack(order + count, fh.read(struct.calcsize(count)))[0]
    fh.seek(offset + struct.calcsize(count) + entry * n)
    return struct.unpack(order + word, fh.read(struct.calcsize(word)))[0]


def _run(page: tifffile.TiffPage, nbytes: int) -> int | None:
    """Where a page's image starts when it is one run of `nbytes` bytes in the file, else None."""
    offsets, counts = page.dataoffsets, page.databytecounts
    if not offsets or sum(counts) != nbytes:
        return None
    if any(offsets[i] + counts[i] != offsets[i + 1] for i in range(len(offsets) - 1)):
        return None
    return int(offsets[0])


def _shape(description: str) -> list[int]:
    """The shape that tifffile wrote into a first page's description (`{"shape": [2000, 128, 128]}`), else []."""
    try:
        said = json.loads(description).get("shape") if description.startswith("{") else None
    except (ValueError, AttributeError):
        return []
    return list(said) if isinstance(said, list) and all(type(n) is int for n in said) else []


def _head(fh: BinaryIO, info: zipfile.ZipInfo, where: str) -> _Head:
    """What the first IFD of the TIFF in `fh` says, and whether it is a file this snippet reads: single-channel
    uncompressed pages that follow each other from the first strip, the other IFDs (if any) behind them. Only
    the head of the file is read."""
    at = _first_ifd(fh, where)
    if at > NEAR:
        raise ValueError(f"{where}: its first IFD is at byte {at:,} of {info.file_size:,}, behind its pixels: "
                         "reading it would inflate the member that far. This snippet reads files that start with "
                         "their first IFD, the pages behind it")
    fh.seek(0)                  # tifffile takes the stream's place for the start of the file
    try:
        tif = tifffile.TiffFile(fh)
    except tifffile.TiffFileError as e:
        raise ValueError(f"{where} is not a TIFF file ({e})") from None
    try:
        first = tif.pages.first
        if first.dtype is None or len(first.shape) != 2:
            raise ValueError(f"{where}: its pages are {first.shape} (axes {first.axes!r}, {first.samplesperpixel} "
                             f"samples a pixel, {first.bitspersample} bits); this snippet reads single-channel "
                             "(grey or palette-indexed) pages")
        stored = np.dtype(first.dtype).newbyteorder("<" if tif.byteorder == "<" else ">")
        page, nbytes = (int(first.shape[0]), int(first.shape[1])), int(first.nbytes)
        start = _run(first, nbytes) if first.is_final else None
        if start is None:
            raise ValueError(f"{where}: its pages are not plain pixels in one run (TIFF compression "
                             f"{int(first.compression)}, predictor {int(first.predictor)}, "
                             f"{len(first.dataoffsets)} strips or tiles of {sum(first.databytecounts):,} B for a page "
                             f"of {nbytes:,} B); this snippet reads uncompressed pages")
        if tif.is_ome:
            raise ValueError(f"{where} is an OME-TIFF: its axes and the order of its planes are in its OME-XML, "
                             "which this snippet does not read")
        follows = _next_ifd(fh, tif, first.offset)
        room = info.file_size - start
        if tif.is_imagej:
            # ImageJ reads its own stacks from the first IFD and the description: `images` pages follow each
            # other from the first strip. A stack of over 4 GB has no other IFD; a smaller one has them behind
            # the pixels, where reading them would inflate the whole member.
            meta = tif.imagej_metadata or {}
            count, frames, slices, channels = (int(meta.get(k, 1)) for k in ("images", "frames", "slices", "channels"))
            said = "ImageJ " + " ".join(f"{k}={meta[k]}" for k in ("images", "channels", "slices", "frames") if k in meta)
            if channels > 1:
                raise ValueError(f"{where} is a stack of several channels ({said}); this snippet reads "
                                 "single-channel files")
            if frames > 1 and slices > 1:
                raise ValueError(f"{where} is a hyperstack of time points and planes in one file ({said}); this "
                                 "snippet reads files whose pages are one run, frames or planes")
            if count < 1 or ("frames" in meta or "slices" in meta) and frames * slices != count:
                raise ValueError(f"{where}: its header contradicts itself ({said})")
            if count * nbytes > room or 0 < follows < start + count * nbytes:
                raise ValueError(f"{where}: {said}, each {nbytes:,} B, do not lie in one run behind byte {start} "
                                 f"(the file is {info.file_size:,} B and its second IFD is at byte {follows}); "
                                 "this snippet reads files whose pixels are one run")
            says = "t" if frames > 1 else "z" if count > 1 else None
            return _Head(page, stored, start, count, says, said)
        shaped = _shape(first.description)
        lead = shaped[:-2] if tuple(shaped[-2:]) == page else shaped[:-3] if (
            tuple(shaped[-3:-1]) == page and shaped[-1] == 1) else []
        said = f"tifffile description shape {shaped}" if shaped else "a plain multi-page TIFF"
        if sum(n > 1 for n in lead) > 1:
            raise ValueError(f"{where}: {said}, more than one axis before y and x in one file; this snippet reads "
                             "files whose pages are one run, frames or planes")
        if follows == 0:        # one IFD: one page, or a series whose planes are counted in the description alone
            count = int(np.prod(lead)) if lead else 1
            if count < 1 or count * nbytes > room or room - count * nbytes >= nbytes:
                raise ValueError(f"{where} has one IFD for a page of {nbytes:,} B and {room:,} B from its first "
                                 f"strip on ({said}): how many pages it holds is not said")
            return _Head(page, stored, start, count, None, said)
        least = 36 if tif.is_bigtiff else 18        # the bytes of an IFD of one tag
        count, odd = divmod(follows - start, nbytes) if follows > start else (0, 0)
        if count < 2 or odd >= min(nbytes, 16) or info.file_size - follows < (count - 1) * least or (
                lead and int(np.prod(lead)) != count):
            raise ValueError(f"{where}: its first page's pixels are {nbytes:,} B from byte {start} and its second "
                             f"IFD is at byte {follows} of {info.file_size:,} ({said}): the pages do not follow "
                             "each other from the first strip with the other IFDs behind them (an IFD before each "
                             "page, or pages apart); this snippet reads files whose pixels are one run")
        return _Head(page, stored, start, count, None, said)
    finally:
        tif.close()


class _Series:
    """The files as one array with a time axis: `tyx` (every page a frame) or `tzyx` (a file per time point)."""

    voxel_size_nm = None    # none is reported: see the README

    def __init__(self, base: BinaryIO, infos: list[zipfile.ZipInfo], numbers: list[int], url: str, pages: object):
        self._base, self._infos, self._url = base, infos, url
        self.numbers = numbers              # the number in each file's name, in the order of the array
        self._lock = threading.Lock()
        self._open: OrderedDict[int, BinaryIO] = OrderedDict()
        self._heads: dict[int, _Head] = {}
        self._counts = self._count()
        model = self._model
        if pages is None:
            pages = model.says
        if pages not in PAGES:
            choices = "; ".join(f"{k!r}: {v}" for k, v in PAGES.items())
            said = "is not set, and the file does not say what its pages are" if pages is None else (
                f"is {pages!r}")
            raise ValueError(f"params.pages {said}. {len(infos)} file{'s' * (len(infos) > 1)} of {model.kind()} "
                             f"({self._where(0)}: {model.said}). It can be {choices}")
        self._starts = [0]                  # with pages 't', file k holds the frames [starts[k], starts[k + 1])
        for n in self._counts:
            self._starts.append(self._starts[-1] + n)
        if pages == "z":
            if len(set(self._counts)) > 1:
                by: dict[int, list[str]] = {}
                for i, n in zip(infos, self._counts):
                    by.setdefault(n, []).append(i.filename)
                said = "; ".join(f"{n} pages: {len(names)} files, e.g. {names[0]!r}" for n, names in by.items())
                raise ValueError(f"pages 'z' makes every file a time point of as many planes, and the files in "
                                 f"{url} differ: {said}. Narrow the glob to the files of one series")
            self.axes, self.access = "tzyx", "frame"       # a read costs the way into its time point's file
            self.shape = (len(infos), self._counts[0], *model.page)
        else:
            self.axes, self.access = "tyx", "plane"        # a read costs the way to its frame
            self.shape = (self._starts[-1], *model.page)
        self.dtype = model.stored.newbyteorder("=")

    def __del__(self):          # the harness never closes arrays; the zip's handle goes with the array
        base = getattr(self, "_base", None)
        if base is not None:
            base.close()

    def _where(self, k: int) -> str:
        return f"{self._url}::{self._infos[k].filename}"

    def _handle(self, k: int) -> BinaryIO:
        """File k's stream; the OPEN files read last stay open, with the inflater states kept for them."""
        fh = self._open.pop(k, None)
        if fh is None:
            fh = _stream(self._base, self._infos[k], self._where(k))
        self._open[k] = fh
        while len(self._open) > OPEN:
            self._open.popitem(last=False)
        return fh

    def _count(self) -> list[int]:
        """The pages of each file. The first IFD of one file of each size is read; the files of the same size (in
        the zip's directory) are taken to be laid out alike, which each one's own first IFD is checked against
        when it is first read."""
        models: dict[int, _Head] = {}
        for k, info in enumerate(self._infos):
            if info.file_size not in models:
                models[info.file_size] = self._heads[k] = _head(self._handle(k), info, self._where(k))
        self._model = first = self._heads[0]
        for k, head in self._heads.items():
            if (head.page, head.stored) != (first.page, first.stored):
                raise ValueError(f"the urls match files of several kinds in {self._url}: {self._infos[0].filename!r} "
                                 f"is {first.kind()}, {self._infos[k].filename!r} is {head.kind()}. The files of "
                                 f"one array share a page size and a dtype: narrow the glob. It matches: "
                                 f"{_kinds(self._infos)}")
        return [models[i.file_size].count for i in self._infos]

    def _start(self, k: int) -> int:
        """Where file k's first page starts, from its own first IFD, which is checked the first time."""
        head = self._heads.get(k)
        if head is None:
            head, m = _head(self._handle(k), self._infos[k], self._where(k)), self._model
            if (head.page, head.stored, head.count) != (m.page, m.stored, self._counts[k]):
                raise ValueError(f"{self._where(k)} ({self._infos[k].file_size:,} B) is {head.kind()} by its first "
                                 f"IFD, and was taken for {self._counts[k]} of {m.page[0]} x {m.page[1]} "
                                 f"{m.stored.newbyteorder('=').name} like the file of its size that was opened; "
                                 "the frames of this array would not be where it says. Narrow the glob to files of "
                                 f"one kind. It matches: {_kinds(self._infos)}")
            self._heads[k] = head
        return head.start

    def _rows(self, k: int, page: int, lo: int, hi: int, last: int) -> np.ndarray:
        """Rows [lo, hi) of page `page` of file k; this read goes as far as the page `last` of it."""
        start, m = self._start(k), self._model
        row = m.page[1] * m.stored.itemsize
        fh = self._handle(k)
        if isinstance(fh, _Inflated):
            fh.aim = start + last * m.nbytes + hi * row
        fh.seek(start + page * m.nbytes + lo * row)
        data = fh.read((hi - lo) * row)
        if len(data) != (hi - lo) * row:
            raise OSError(f"{self._where(k)}: page {page} ends after {len(data)} of {(hi - lo) * row} bytes")
        end = start + self._counts[k] * m.nbytes
        if isinstance(fh, _Inflated) and page == self._counts[k] - 1 and hi == m.page[0] and (
                self._infos[k].file_size - end <= TAIL):
            fh.finish()         # the end of the last page: what is behind it is little, and the CRC is at its end
        return np.frombuffer(data, m.stored).reshape(hi - lo, m.page[1])

    def _pick(self, axis: str, n: int, index: object) -> tuple[list[int], bool]:
        """(the indices along an axis, whether the axis stays in the result)."""
        if isinstance(index, slice):
            return list(range(n)[index]), True
        try:
            return [range(n)[int(index)]], False
        except (IndexError, TypeError, ValueError):
            files = ""
            if axis == "t" and self.axes == "tzyx":
                files = f" (the files numbered {_quote([str(v) for v in self.numbers])})"
            raise IndexError(f"{axis} {index!r} is outside this array: {axis} can be 0 to {n - 1}{files}; axes "
                             f"{self.axes}, shape {list(self.shape)}") from None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        extra = sorted(set(region) - set(self.axes))
        if extra:
            raise ValueError(f"a region of this array names {', '.join(self.axes)}; got {extra}")
        ny, nx = self.shape[-2:]
        ys = np.arange(ny)[region.get("y", slice(None))]
        xs = region.get("x", slice(None))
        patch = np.empty((ny, nx), bool)[region.get("y", slice(None)), xs].shape
        ts, keep_t = self._pick("t", self.shape[0], region.get("t", slice(None)))
        if self.axes == "tzyx":
            zs, keep_z = self._pick("z", self.shape[1], region.get("z", slice(None)))
            places = [(t, z) for t in ts for z in zs]
            outer = ((len(ts),) if keep_t else ()) + ((len(zs),) if keep_z else ())
        else:
            places = [(k, t - self._starts[k]) for t in ts for k in [bisect_right(self._starts, t) - 1]]
            outer = (len(ts),) if keep_t else ()
        if not places or np.size(ys) == 0:
            return np.empty(outer + patch, self.dtype)
        lo, hi = int(np.min(ys)), int(np.max(ys)) + 1
        last: dict[int, int] = {}
        for k, p in places:
            last[k] = max(p, last.get(k, 0))
        out = np.empty((len(places),) + patch, self.dtype)
        with self._lock:        # the zip has one place, and a deflated member one cursor
            for j, (k, p) in enumerate(places):
                out[j] = self._rows(k, p, lo, hi, last[k])[ys - lo][..., xs]
        return out.reshape(outer + patch)


def open_array(src: Source, io: IO) -> Array:
    if not src.urls:
        raise ValueError(f"{NAME} needs a url, `<zip url>::<member or glob>`")
    split = [_split(u) for u in src.urls]
    url = split[0][0]
    if any(z != url for z, _ in split):
        raise ValueError(f"{NAME} reads the files of one zip; the urls name several: "
                         f"{_quote(sorted({z for z, _ in split}))}")
    base, z = _open_zip(url, io)
    try:
        infos, numbers = _order(_select(z, url, [m for _, m in split]), url)
        return _Series(base, infos, numbers, url, src.params.get("pages"))
    except BaseException:
        base.close()
        raise
