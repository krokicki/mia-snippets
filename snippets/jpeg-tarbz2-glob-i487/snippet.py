"""One JPEG per member from the members of bzip2-compressed tar archives (`.tar.bz2`) chosen by a glob over
their names, stacked along z in the order of their names. A colour JPEG's samples are a `c` axis (`zcyx`, RGB),
a grey one is a plane (`zyx`). An array has one shape, so where the chosen JPEGs differ in height and width,
`params.shape` names the size whose members are the array, and the error raised without it lists the sizes.

A tar.bz2 has no index of members, and its bytes cannot be asked for by member, so each url is staged whole
with `io.fetch`. bzip2 is a row of blocks that inflate independently (about 900 kB of the tar each), so
`open_array` inflates every block once, to list the tar and to read each member's JPEG header, and keeps
where each block starts; `read` then inflates only the blocks that hold the member it is asked for.
"""
import bz2
import io as stdio
import re
import tarfile
import weakref
from bisect import bisect_right
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

BLOCK = 0x314159265359      # the 48 bits that start a bzip2 block, at any bit of the file
END = 0x177245385090        # the 48 bits that end a bzip2 stream; the stream's CRC follows
PIECE = 4 << 20             # bytes of the archive searched for those bits at a time
TRIES = 4                   # how many following marks are tried as a block's end (a mark may be chance bits)
KEPT = 4                    # inflated blocks kept in memory
HEAD = 4096                 # bytes of a member read first for its JPEG header; more when the header is longer
EXTENSIONS = (".jpg", ".jpeg", ".jpe")     # the names chosen without params.members, in any case
SHOWN = 6                   # member names quoted per folder in an error
FOLDERS = 8                 # folders, or sizes, quoted in an error
# the JPEG processes libjpeg decodes to 8-bit samples, by their start-of-frame marker
PROCESSES = {0xC0: "baseline", 0xC1: "extended sequential", 0xC2: "progressive", 0xC9: "arithmetic sequential",
             0xCA: "arithmetic progressive"}
OTHER_PROCESSES = {0xC3: "lossless", 0xC5: "differential sequential", 0xC6: "differential progressive",
                   0xC7: "differential lossless", 0xCB: "arithmetic lossless",
                   0xCD: "arithmetic differential sequential", 0xCE: "arithmetic differential progressive",
                   0xCF: "arithmetic differential lossless"}
MAGIC = ((b"\x1f\x8b", "a gzip file (a tar.gz?)"), (b"PK\x03\x04", "a zip file"), (b"\xfd7zXZ\x00", "an xz file"),
         (b"\x28\xb5\x2f\xfd", "a zstd file"), (b"7z\xbc\xaf\x27\x1c", "a 7z file"), (b"Rar!", "a rar file"))
Region = dict[str, int | slice]


def _marks(path: Path) -> list[tuple[int, bool]]:
    """(bit offset, starts a block) of every block start and stream end in the file, in file order. bzip2 packs
    bits, so a mark begins at any bit of a byte: the file is searched once per bit shift."""
    wanted = ((BLOCK.to_bytes(6, "big"), True), (END.to_bytes(6, "big"), False))
    found: set[tuple[int, bool]] = set()
    with open(path, "rb") as fh:
        base, tail = 0, b""
        while piece := fh.read(PIECE):
            buf = tail + piece
            a = np.frombuffer(buf, np.uint8)
            for shift in range(8):
                shifted = buf if shift == 0 else ((a[:-1] << shift) | (a[1:] >> (8 - shift))).tobytes()
                for magic, block in wanted:
                    at = shifted.find(magic)
                    while at >= 0:
                        found.add(((base + at) * 8 + shift, block))
                        at = shifted.find(magic, at + 1)
            tail = buf[-6:]     # a mark that starts in the last bytes is found with the next piece
            base += len(buf) - len(tail)
    return sorted(found)


class _Inflated:
    """The inflated bytes of one bzip2 file, read at any offset. The blocks are inflated in file order, each
    once, to learn where its bytes lie in the inflated file; after that a read inflates the blocks it touches."""

    def __init__(self, path: Path, address: str):
        self.address = address
        self._fh = open(path, "rb")
        head = self._fh.read(512)
        if len(head) < 4 or head[:3] != b"BZh" or head[3:4] not in b"123456789":
            what = next((name for magic, name in MAGIC if head.startswith(magic)),
                        "a plain tar" if head[257:262] == b"ustar" else "not a bzip2 file")
            raise ValueError(f"{address} is {what} (header={head[:8]!r}); this snippet reads a bzip2-compressed tar "
                             "(.tar.bz2) only")
        self._marks = _marks(path)
        self._next = 0                              # index in _marks of the next block to add
        self._bits: list[tuple[int, int]] = []      # per block: its first bit and the bit after its last
        self._starts: list[int] = []                # per block: the offset of its first inflated byte
        self._size = 0                              # inflated bytes of the blocks added so far
        self._kept: dict[int, bytes] = {}           # the blocks inflated last

    def _inflate(self, first: int, end: int) -> bytes:
        """The block in bits [first, end) of the file, inflated: its bits are moved to a byte boundary and made
        a bzip2 stream of one block, whose stream CRC is the block's own. bz2 checks that CRC."""
        bits = end - first
        if bits < 80:
            raise ValueError("too short for a block")
        lo, hi = first // 8, (end + 7) // 8
        self._fh.seek(lo)
        n = (int.from_bytes(self._fh.read(hi - lo), "big") >> (hi * 8 - end)) & ((1 << bits) - 1)
        crc = (n >> (bits - 80)) & 0xFFFFFFFF       # the 32 bits behind the block's 48-bit mark
        n = (((n << 48) | END) << 32) | crc
        bits += 80
        return bz2.decompress(b"BZh9" + (n << (-bits % 8)).to_bytes((bits + 7) // 8, "big"))

    def _grow(self) -> bool:
        """Add the next block to the index; False when the file has no further block."""
        marks = self._marks
        while self._next < len(marks) and not marks[self._next][1]:
            self._next += 1         # a stream's end; a further stream's first block may follow
        if self._next >= len(marks):
            return False
        first = marks[self._next][0]
        for k in range(self._next + 1, min(self._next + 1 + TRIES, len(marks))):
            try:
                data = self._inflate(first, marks[k][0])
            except (OSError, ValueError, EOFError):
                continue            # this mark is chance bits inside the block's data, not its end
            self._next = k
            if data:
                self._bits.append((first, marks[k][0]))
                self._starts.append(self._size)
                self._size += len(data)
                self._keep(len(self._bits) - 1, data)
            return True
        raise ValueError(f"{self.address}: the bzip2 block at bit {first} does not inflate (a damaged file, or "
                         "one cut short)")

    def _keep(self, i: int, data: bytes) -> None:
        self._kept.pop(i, None)
        self._kept[i] = data
        while len(self._kept) > KEPT:
            del self._kept[next(iter(self._kept))]

    def _block(self, i: int) -> bytes:
        data = self._kept.get(i)
        if data is None:
            data = self._inflate(*self._bits[i])
        self._keep(i, data)         # the block used last is the one kept longest
        return data

    def size(self) -> int:
        while self._grow():
            pass
        return self._size

    def read_at(self, offset: int, n: int) -> bytes:
        """Up to n inflated bytes from offset; fewer only at the end of the file."""
        out: list[bytes] = []
        while n > 0:
            while offset >= self._size and self._grow():
                pass
            if offset >= self._size:
                break
            i = bisect_right(self._starts, offset) - 1
            piece = self._block(i)[offset - self._starts[i]:offset - self._starts[i] + n]
            out.append(piece)
            offset += len(piece)
            n -= len(piece)
        return b"".join(out)


class _Window(stdio.RawIOBase):
    """The inflated file as a seekable binary file, for tarfile."""

    def __init__(self, src: _Inflated):
        super().__init__()
        self._src, self._pos = src, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        base = 0 if whence == 0 else self._pos if whence == 1 else self._src.size()
        self._pos = max(0, base + pos)
        return self._pos

    def readinto(self, b: Any) -> int:
        view = memoryview(b).cast("B")
        data = self._src.read_at(self._pos, len(view))
        view[:len(data)] = data
        self._pos += len(data)
        return len(data)


class _Layout(NamedTuple):
    height: int
    width: int
    samples: int        # 1: grey, 3: colour

    def __str__(self) -> str:
        return f"{self.height}x{self.width} " + ("grey" if self.samples == 1 else "colour")


class _NotRead(ValueError):
    """A member is not a JPEG this snippet reads."""


class _Member:
    """One regular member of an archive: where its bytes lie in the inflated tar and what its JPEG header says,
    or why it is not a JPEG this snippet reads. No pixel is decoded for that."""

    def __init__(self, src: _Inflated, name: str, offset: int, size: int):
        self.name, self.where = name, f"{src.address} member {name!r}"
        self._src, self._offset, self._size = src, offset, size
        self._frame = 0             # the byte of the member its start-of-frame segment begins at
        self._layout: _Layout | str
        try:
            self._layout = self._header()
        except _NotRead as e:       # raised when a binding chooses this member
            self._layout = str(e)

    def data(self) -> bytes:
        data = self._src.read_at(self._offset, self._size)
        if len(data) != self._size:
            raise ValueError(f"{self.where} ends behind the archive's last byte (a file cut short?)")
        return data

    def layout(self) -> _Layout:
        """Height, width and number of components of the JPEG. Raises for a member that is not a JPEG this
        snippet reads, saying what it is."""
        if isinstance(self._layout, str):
            raise ValueError(self._layout)
        return self._layout

    def _header(self) -> _Layout:
        """The layout, from the member's start-of-frame segment."""
        buf = self._src.read_at(self._offset, min(self._size, HEAD))

        def at(pos: int, n: int) -> bytes:
            nonlocal buf
            if pos + n > len(buf) and len(buf) < self._size:      # a header longer than read so far (Exif, ICC)
                more = min(self._size, max(pos + n, 2 * len(buf))) - len(buf)
                buf += self._src.read_at(self._offset + len(buf), more)
            piece = buf[pos:pos + n]
            if len(piece) != n:
                raise _NotRead(f"{self.where}: the JPEG ends at byte {len(buf)}, before its start of frame "
                               "(a file cut short?)")
            return piece

        if buf[:2] != b"\xff\xd8":
            raise _NotRead(f"{self.where} is not a JPEG file (header={buf[:8]!r}); narrow params.members")
        pos = 2
        while True:
            if at(pos, 1) != b"\xff":
                raise _NotRead(f"{self.where}: byte {pos} is {at(pos, 1)!r} where a JPEG marker (0xff) is "
                               "expected, before any start of frame")
            marker = at(pos + 1, 1)[0]
            if marker == 0xFF:              # a fill byte before the marker
                pos += 1
                continue
            if marker == 0x01 or 0xD0 <= marker <= 0xD8:    # markers that have no segment
                pos += 2
                continue
            if marker in (0xD9, 0xDA):
                raise _NotRead(f"{self.where}: the JPEG's image data starts at byte {pos} with no start of "
                               "frame before it")
            length = int.from_bytes(at(pos + 2, 2), "big")
            if marker in PROCESSES or marker in OTHER_PROCESSES:
                frame = at(pos + 4, 6)
                bits, height, width = frame[0], int.from_bytes(frame[1:3], "big"), int.from_bytes(frame[3:5], "big")
                samples = frame[5]
                if marker not in PROCESSES or bits != 8 or samples not in (1, 3) or height < 1 or width < 1:
                    raise _NotRead(f"{self.where} is a JPEG of the {PROCESSES.get(marker) or OTHER_PROCESSES[marker]} "
                                   f"process with {bits} bits per sample, {samples} components, {height} rows and "
                                   f"{width} columns; this snippet reads the processes {', '.join(PROCESSES.values())} "
                                   "at 8 bits per sample with 1 (grey) or 3 (colour) components. Narrow "
                                   "params.members to leave it out")
                self._frame = pos
                return _Layout(height, width, samples)
            if length < 2:
                raise _NotRead(f"{self.where}: the JPEG segment at byte {pos} states a length of {length}")
            pos += 2 + length

    def pixels(self) -> np.ndarray:
        """The decoded image as (samples, rows, columns), or (rows, columns) for a grey one. A JPEG is one
        entropy-coded stream, so it is decoded whole."""
        layout, data = self.layout(), self.data()
        if data.find(b"\xff\xd9", self._frame) < 0:
            # libjpeg decodes a file cut short without an error, the rows it lacks filled in
            raise ValueError(f"{self.where} has no end-of-image marker behind its start of frame: the JPEG is cut "
                             "short, and its lower rows would not be the image's")
        try:
            a = np.asarray(imagecodecs.jpeg_decode(data))
        except Exception as e:      # imagecodecs raises its own error types
            raise ValueError(f"{self.where} does not decode as a JPEG: {type(e).__name__}: {e}") from None
        want = (layout.height, layout.width) + ((3,) if layout.samples == 3 else ())
        if a.shape != want or a.dtype != np.uint8:
            raise ValueError(f"{self.where} decodes to {a.dtype} {a.shape}, where its header says uint8 {want}")
        return np.moveaxis(a, -1, 0) if layout.samples == 3 else a


class _Archive:
    """The regular members of one tar.bz2, by name, in archive order; a name stored twice is the later one, as
    tar extracts it, and is listed in `twice`."""

    def __init__(self, path: Path, url: str):
        src = _Inflated(path, url)
        self.url = url
        self.members: dict[str, _Member] = {}
        self.twice: set[str] = set()
        try:
            with tarfile.open(fileobj=_Window(src), mode="r:") as tar:
                for info in tar:
                    if not info.isreg() or info.issparse():
                        continue
                    name = info.name[2:] if info.name.startswith("./") else info.name
                    if name in self.members:
                        self.twice.add(name)
                    # the member's header is read here, while its blocks are the ones inflated last
                    self.members[name] = _Member(src, name, info.offset_data, info.size)
        except tarfile.TarError as e:
            raise ValueError(f"{url}: the bzip2 file does not hold a tar archive ({e})") from None

    def chosen(self, pattern: str | None) -> list[_Member]:
        """The members the glob matches, in the order of their names; each is a JPEG this snippet reads."""
        names = [n for n in self.members if not n.rsplit("/", 1)[-1].startswith("._") and   # ._x: macOS AppleDouble
                 (fnmatchcase(n, pattern) if pattern is not None else n.lower().endswith(EXTENSIONS))]
        if not names:
            what = "has no member ending in .jpg, .jpeg or .jpe" if pattern is None else \
                f"has no member matching params.members {pattern!r}"
            raise ValueError(f"{self.url} {what}; {_offer(list(self.members))}")
        twice = sorted(self.twice.intersection(names))
        if twice:
            raise ValueError(f"{self.url}: the tar holds {len(twice)} of the chosen members twice, e.g. "
                             f"{twice[0]!r}; narrow params.members to leave them out")
        for n in names:
            self.members[n].layout()    # raises for the first chosen member, in archive order, that is not such a JPEG
        return [self.members[n] for n in sorted(names, key=_natural)]


_ARCHIVES: "weakref.WeakKeyDictionary[Any, dict[str, _Archive]]" = weakref.WeakKeyDictionary()


def _archive(io: IO, url: str) -> _Archive:
    """The archive at url, staged whole and indexed once for the arrays of a job that name it (the sizes of one
    archive). An `io` that cannot be a weak key has it indexed for each array."""
    if "::" in url:
        raise ValueError(f"{url}: give the archive's plain url; its members are chosen by params.members, not by ::")
    try:
        known = _ARCHIVES.setdefault(io, {})
    except TypeError:
        known = {}
    if url not in known:
        known[url] = _Archive(io.fetch(url), url)
    return known[url]


def _natural(name: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key: runs of digits compare as numbers (Acrobeles_2 before Acrobeles_10), ties by the text itself."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"([0-9]+)", name) if p], name


def _offer(names: list[str]) -> str:
    """What an archive holds, for an error: per folder the number of regular members and the first of them."""
    folders: dict[str, list[str]] = {}
    for n in sorted(names, key=_natural):
        folders.setdefault(n[:n.rfind("/") + 1], []).append(n)
    parts = [f"{len(v)} in {k!r}: " + ", ".join(map(repr, v[:SHOWN])) + (", ..." if len(v) > SHOWN else "")
             for k, v in sorted(folders.items())[:FOLDERS]]
    if not names:
        return "the tar holds no regular member"
    return f"its {len(names)} regular members: " + "; ".join(parts) + \
        (f"; and {len(folders) - FOLDERS} more folders" if len(folders) > FOLDERS else "")


def _sizes(members: list[_Member]) -> str:
    """The sizes of the chosen JPEGs, for an error: each with its number of members and one of them."""
    groups: dict[_Layout, list[_Member]] = {}
    for m in members:
        groups.setdefault(m.layout(), []).append(m)
    order = sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    return "; ".join(f"{len(v)} of {k} (e.g. {v[0].name!r})" for k, v in order[:FOLDERS]) + \
        (f"; and {len(order) - FOLDERS} more sizes" if len(order) > FOLDERS else "")


class _Stack:
    def __init__(self, members: list[_Member]):
        layout = members[0].layout()
        self._members = members
        self._plane_axes = "cyx" if layout.samples == 3 else "yx"
        self._plane_shape = ((3,) if layout.samples == 3 else ()) + (layout.height, layout.width)
        self._last: tuple[int, np.ndarray] | None = None    # the member decoded last: its c planes are read one by one
        self.axes = "z" + self._plane_axes
        self.shape = (len(members),) + self._plane_shape
        self.dtype = np.dtype(np.uint8)
        self.voxel_size_nm = None       # a JPEG's density is a print resolution, not a pixel size: see the README
        self.access = "plane"           # a member is one plane, decoded whole for any region of it

    def read(self, region: Region) -> np.ndarray:
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._members))[sel], region)    # IndexError when out of range, like numpy
        planes = [self._plane(k, region) for k in range(len(self._members))[sel]]
        if not planes:
            idx = tuple(region.get(a, slice(None)) for a in self._plane_axes)
            return np.empty((0,) + np.empty(self._plane_shape, bool)[idx].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, region: Region) -> np.ndarray:
        """The region of member k, in the member's axes (yx or cyx)."""
        idx = tuple(region.get(a, slice(None)) for a in self._plane_axes)
        if any(len(range(n)[s]) == 0 for n, s in zip(self._plane_shape, idx) if isinstance(s, slice)):
            return np.empty(np.empty(self._plane_shape, bool)[idx].shape, self.dtype)   # nothing to decode
        if self._last is None or self._last[0] != k:
            self._last = (k, self._members[k].pixels())
        return np.array(self._last[1][idx])     # a copy: the caller may write to it


def _shape_param(shape: object) -> tuple[int, int] | None:
    if shape is None:
        return None
    if not (isinstance(shape, list) and len(shape) == 2 and
            all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in shape)):
        raise ValueError(f"params.shape must be [height, width] in pixels, e.g. [1040, 1392], got {shape!r}")
    return shape[0], shape[1]


def open_array(src: Source, io: IO) -> Array:
    pattern, shape = src.params.get("members"), _shape_param(src.params.get("shape"))
    if pattern is not None and not (isinstance(pattern, str) and pattern):
        raise ValueError(f"params.members must be a glob over the tar member names, got {pattern!r}")
    if not src.urls:
        raise ValueError("no url: give the tar.bz2 archive's url")
    if len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls name the same archive twice")
    chosen = [m for url in src.urls for m in _archive(io, url).chosen(pattern)]
    members = chosen if shape is None else [m for m in chosen if m.layout()[:2] == shape]
    if not members:
        raise ValueError(f"none of the {len(chosen)} chosen JPEGs is {shape[0]}x{shape[1]} (params.shape, height x "
                         f"width). They are: {_sizes(chosen)}")
    if len({m.layout()[:2] for m in members}) > 1:
        raise ValueError(f"the {len(chosen)} chosen JPEGs do not have one size, so they are not one stack. "
                         f"They are (height x width): {_sizes(chosen)}. Set params.shape: [height, width] to "
                         "read the members of one size, one array per size")
    if len({m.layout() for m in members}) > 1:
        raise ValueError(f"the {len(members)} chosen JPEGs of one size are grey and colour, so they are not one "
                         f"stack: {_sizes(members)}. Choose one kind with params.members")
    return _Stack(members)
