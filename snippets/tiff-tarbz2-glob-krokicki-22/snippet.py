"""One single-page TIFF per member from the members of bzip2-compressed tar archives (`.tar.bz2`) chosen by glob,
stacked along z in the order of a key taken from each member's name, so that a raw and a label array whose
names share that key pair plane for plane. A grey page is one plane (`zyx`), a page with samples has a `c` axis
(`zcyx`); with one member there is no z axis. A palette page whose colour map is a linear grey ramp is its
stored indices, which are its grey values; any other colour map needs `palette: index`.

A tar.bz2 has no index of members, and its bytes cannot be asked for by member, so each url is staged whole
with `io.fetch`. bzip2 is a row of blocks that inflate independently (about 900 kB of the tar each), so
`open_array` inflates every block once, to list the tar and to read each chosen member's TIFF header, and keeps
where each block starts; `read` then inflates only the blocks that hold the strips of the rows it is asked for.
"""
import bz2
import io as stdio
import re
import tarfile
from bisect import bisect_right
from fnmatch import fnmatchcase
from pathlib import Path
from typing import NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

BLOCK = 0x314159265359      # the 48 bits that start a bzip2 block, at any bit of the file
END = 0x177245385090        # the 48 bits that end a bzip2 stream; the stream's CRC follows
PIECE = 4 << 20             # bytes of the archive searched for those bits at a time
TRIES = 4                   # how many following marks are tried as a block's end (a mark may be chance bits)
KEPT = 4                    # inflated blocks kept in memory
SHOWN = 6                   # member names quoted per folder in an error
FOLDERS = 8                 # folders quoted in an error
PALETTE_MODES = ("index",)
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
        head = self._fh.read(4)
        if len(head) < 4 or head[:3] != b"BZh" or head[3:] not in b"123456789":
            raise ValueError(f"{address}: not a bzip2 file: header={head!r}")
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
        self._kept[i] = data
        while len(self._kept) > KEPT:
            del self._kept[next(iter(self._kept))]

    def _block(self, i: int) -> bytes:
        data = self._kept.get(i)
        if data is None:
            data = self._inflate(*self._bits[i])
            self._keep(i, data)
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
    """Bytes [offset, offset + size) of an inflated file as a seekable binary file: the tar itself (size None:
    to its end) for tarfile, or one member for tifffile."""

    def __init__(self, src: _Inflated, offset: int = 0, size: int | None = None):
        super().__init__()
        self._src, self._offset, self._length, self._pos = src, offset, size, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def _end(self) -> int:
        if self._length is None:
            self._length = self._src.size() - self._offset
        return self._length

    def seek(self, pos: int, whence: int = 0) -> int:
        base = 0 if whence == 0 else self._pos if whence == 1 else self._end()
        self._pos = max(0, base + pos)
        return self._pos

    def readinto(self, b) -> int:
        view = memoryview(b).cast("B")      # tifffile hands in arrays of wider items
        n = len(view) if self._length is None else max(0, min(len(view), self._length - self._pos))
        data = self._src.read_at(self._offset + self._pos, n)
        view[:len(data)] = data
        self._pos += len(data)
        return len(data)


class _Layout(NamedTuple):
    axes: str                   # of one member: yx or cyx
    shape: tuple[int, ...]
    dtype: str

    def __str__(self) -> str:
        return f"{self.dtype} {self.axes} {self.shape}"


def _ramp(colormap: np.ndarray) -> bool:
    """Whether a TIFF colour map is a linear grey ramp from black: entry i is the grey i times a constant, the
    same in red, green and blue. The index of such a palette is the pixel's grey value."""
    c = np.asarray(colormap).astype(np.int64)
    top = c.shape[1] - 1
    return bool(top > 0 and c[0, top] > 0 and (c == c[0]).all() and
                (c[0] * top == np.arange(top + 1) * c[0, top]).all())


class _Member:
    """One TIFF member: its page, opened over the inflated tar without reading pixel data."""

    def __init__(self, src: _Inflated, name: str, offset: int, size: int, palette: str | None):
        self.where = f"{src.address} member {name!r}"
        try:
            self._tif = tifffile.TiffFile(_Window(src, offset, size), name=name.rsplit("/", 1)[-1])
        except tifffile.TiffFileError as e:
            raise ValueError(f"{self.where} is not a TIFF file ({e}); narrow params.members") from None
        if len(self._tif.pages) != 1:
            raise ValueError(f"{self.where} has {len(self._tif.pages)} pages; this snippet reads members of one "
                             "page (one image per member)")
        self._src, self._offset = src, offset
        page = self._page = self._tif.pages[0]
        if page.dtype is None or page.axes not in ("YX", "YXS", "SYX"):
            raise ValueError(f"{self.where}: a page of axes {page.axes!r}, shape {tuple(page.shape)}, dtype "
                             f"{page.dtype}, {page.bitspersample} bits per sample is not read by this snippet")
        if page.photometric == tifffile.PHOTOMETRIC.PALETTE and palette != "index" and \
                (page.colormap is None or not _ramp(page.colormap)):
            cmap = None if page.colormap is None else np.asarray(page.colormap)[:, :4].T.tolist()
            raise ValueError(f"{self.where}: a palette TIFF whose colour map is not a linear grey ramp (its first "
                             f"entries as [r, g, b]: {cmap}), so its stored indices are not grey values. Set "
                             "params.palette: index to read the indices (an indexed mask)")
        samples = page.axes != "YX"
        self._rows, self._width = (page.shape[1:] if page.axes == "SYX" else page.shape[:2])
        self._count = page.shape[0] if page.axes == "SYX" else page.shape[2] if samples else 0
        self._strips = not page.is_tiled and page.axes != "SYX" and page.rowsperstrip > 0 and \
            len(page.dataoffsets) == -(-self._rows // page.rowsperstrip)
        self.dtype = np.dtype(page.dtype).newbyteorder("=")
        self.layout = _Layout("cyx" if samples else "yx",
                              ((self._count,) if samples else ()) + (self._rows, self._width), str(self.dtype))

    def rows(self, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of the page as (rows, X) or (rows, X, S). A stripped page decodes the strips those rows
        lie in and no others; a tiled page, or one whose samples are stored as separate planes, is decoded whole."""
        page = self._page
        if hi <= lo:
            return np.empty((0, self._width) + ((self._count,) if self._count else ()), self.dtype)
        if not self._strips:
            a = page.asarray()
            a = (np.moveaxis(a, 0, -1) if page.axes == "SYX" else a)[lo:hi]
        else:
            per = page.rowsperstrip
            parts = []
            for i in range(lo // per, -(-hi // per)):
                data = self._src.read_at(self._offset + page.dataoffsets[i], page.databytecounts[i])
                if len(data) != page.databytecounts[i]:
                    raise ValueError(f"{self.where}: strip {i} ends behind the member's last byte (truncated?)")
                strip = page.decode(data, i)[0]
                if strip is None:
                    raise ValueError(f"{self.where}: strip {i} holds no data")
                n = min(per, self._rows - i * per)
                parts.append(np.asarray(strip).reshape((-1, self._width) + ((self._count,) if self._count else ()))[:n])
                if len(parts[-1]) != n:
                    raise ValueError(f"{self.where}: strip {i} decodes to {len(parts[-1])} rows, {n} expected")
            a = np.concatenate(parts)[lo - lo // per * per:][:hi - lo]
        want = (hi - lo, self._width) + ((self._count,) if self._count else ())
        if a.shape != want:
            raise ValueError(f"{self.where}: rows {lo}..{hi} decode to shape {a.shape}, {want} expected")
        return a.astype(self.dtype, copy=False)


class _Stack:
    def __init__(self, members: list[_Member]):
        first = members[0]
        self._members, self._layout = members, first.layout
        # the rows decoded last (member, first row, end row): the c planes of one image are read one by one
        self._last: tuple[tuple[int, int, int], np.ndarray] | None = None
        self.axes = ("z" if len(members) > 1 else "") + first.layout.axes
        self.shape = ((len(members),) if len(members) > 1 else ()) + first.layout.shape
        self.dtype = first.dtype
        self.voxel_size_nm = None       # not read from the TIFF: see the README
        self.access = "plane"           # a member is one plane; a region of it costs the strips of its rows

    def read(self, region: Region) -> np.ndarray:
        if "z" not in self.axes:
            return self._plane(0, region)
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._members))[sel], region)    # IndexError when out of range, like numpy
        planes = [self._plane(k, region) for k in range(len(self._members))[sel]]
        if not planes:
            idx = tuple(region.get(a, slice(None)) for a in self._layout.axes)
            return np.empty((0,) + np.empty(self._layout.shape, bool)[idx].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, region: Region) -> np.ndarray:
        """The region of member k, in the member's axes (yx or cyx)."""
        height = self._layout.shape[-2]
        ysel = region.get("y", slice(None))
        if isinstance(ysel, slice):
            r = range(height)[ysel]
            lo, hi = (min(r[0], r[-1]), max(r[0], r[-1]) + 1) if len(r) else (0, 0)
            rel: int | slice = slice(r.start - lo, r.stop - lo if r.stop >= lo else None, r.step)
        else:
            lo = range(height)[ysel]
            hi, rel = lo + 1, 0
        if self._last is None or self._last[0] != (k, lo, hi):
            self._last = ((k, lo, hi), self._members[k].rows(lo, hi))
        a = self._last[1]
        xsel = region.get("x", slice(None))
        if "c" in self._layout.axes:
            return np.moveaxis(a, -1, 0)[region.get("c", slice(None)), rel, xsel].copy()
        return a[rel, xsel].copy()


def _natural(key: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key: runs of digits compare as numbers (BMMC_2 before BMMC_10), ties by the text itself."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", key) if p], key


def _offer(names: list[str]) -> str:
    """What an archive holds, for an error: per folder the number of regular members and the first of them."""
    folders: dict[str, list[str]] = {}
    for n in sorted(names, key=_natural):
        folders.setdefault(n[:n.rfind("/") + 1], []).append(n)
    parts = [f"{len(v)} in {k!r}: " + ", ".join(map(repr, v[:SHOWN])) + (", ..." if len(v) > SHOWN else "")
             for k, v in sorted(folders.items())[:FOLDERS]]
    return f"its {len(names)} regular members: " + "; ".join(parts) + \
        (f"; and {len(folders) - FOLDERS} more folders" if len(folders) > FOLDERS else "")


def _is_tiff(name: str) -> bool:
    base = name.rsplit("/", 1)[-1]
    return base.lower().endswith((".tif", ".tiff")) and not base.startswith("._")   # ._x: macOS AppleDouble


def _members(io: IO, url: str, pattern: str | None, key: str | None, palette: str | None,
             headers: bool = True) -> list[tuple[str, _Member | None]]:
    """(key, member) of the members of the archive at url that the binding chose, in the order of their keys.
    Without `headers` the members are not opened as TIFFs (None): the keys of the array this one pairs with."""
    if "::" in url:
        raise ValueError(f"{url}: give the archive's plain url; its members are chosen by params.members, not by ::")
    src = _Inflated(io.fetch(url), url)
    names: dict[str, None] = {}
    chosen: dict[str, tuple[str, _Member | None]] = {}
    try:
        with tarfile.open(fileobj=_Window(src), mode="r:") as tar:
            for info in tar:
                if not info.isreg() or info.issparse():
                    continue
                name = info.name
                if name in names:
                    raise ValueError(f"{url}: the tar holds {name!r} twice")
                names[name] = None
                if not (fnmatchcase(name, pattern) if pattern is not None else _is_tiff(name)):
                    continue
                k = name
                if key is not None:
                    m = re.search(key, name)
                    if m is None:
                        raise ValueError(f"{url}: member {name!r} is chosen by params.members but params.key "
                                         f"{key!r} does not match it; narrow members or widen key")
                    k = m.group(1 if m.re.groups else 0) or ""
                if k in chosen:
                    raise ValueError(f"{url}: params.key {key!r} gives the key {k!r} for both {chosen[k][0]!r} and "
                                     f"{name!r}; a key must name one member")
                # the member's header is read here, while its blocks are the ones inflated last
                chosen[k] = (name, _Member(src, name, info.offset_data, info.size, palette) if headers else None)
    except tarfile.TarError as e:
        raise ValueError(f"{url}: the bzip2 file does not hold a tar archive ({e})") from None
    if not chosen:
        what = "has no member ending in .tif or .tiff" if pattern is None else \
            f"has no member matching params.members {pattern!r}"
        raise ValueError(f"{url} {what}; {_offer(list(names))}")
    return [(k, chosen[k][1]) for k in sorted(chosen, key=_natural)]


def _checked(params: dict, glob: str, expression: str) -> tuple[str | None, str | None]:
    """The glob and key params of those names, checked."""
    pattern, key = params.get(glob), params.get(expression)
    if pattern is not None and not (isinstance(pattern, str) and pattern):
        raise ValueError(f"params.{glob} must be a glob over the tar member names, got {pattern!r}")
    if key is not None:
        if not (isinstance(key, str) and key):
            raise ValueError(f"params.{expression} must be a regular expression over the tar member names, got {key!r}")
        try:
            groups = re.compile(key).groups
        except re.error as e:
            raise ValueError(f"params.{expression} {key!r} is not a regular expression: {e}") from None
        if groups > 1:
            raise ValueError(f"params.{expression} {key!r} has {groups} groups; the key is what its one group matches "
                             "(the whole match without a group), write the others as (?:...)")
    return pattern, key


def open_array(src: Source, io: IO) -> Array:
    pattern, key = _checked(src.params, "members", "key")
    pair_pattern, pair_key = _checked(src.params, "pair_members", "pair_key")
    palette, pair_urls = src.params.get("palette"), src.params.get("pair_urls")
    if pair_urls is None and (pair_pattern is not None or pair_key is not None):
        raise ValueError("params.pair_members and params.pair_key choose members of params.pair_urls, which is not set")
    if pair_urls is not None and not (isinstance(pair_urls, list) and pair_urls and
                                      all(isinstance(u, str) and u for u in pair_urls)):
        raise ValueError(f"params.pair_urls must be a list of archive urls, got {pair_urls!r}")
    if palette is not None and palette not in PALETTE_MODES:
        raise ValueError(f"params.palette must be one of {PALETTE_MODES}, got {palette!r}")
    if not src.urls:
        raise ValueError("no url: give the tar.bz2 archive's url")
    if len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls name the same archive twice")
    found = [f for url in src.urls for f in _members(io, url, pattern, key, palette)]
    if pair_urls is not None:
        # the keys of the array this one is bound to pair with, taken from its archives as it takes them itself
        keys = [k for k, _ in found]
        other = [k for url in pair_urls for k, _ in _members(io, url, pair_pattern, pair_key, None, headers=False)]
        if keys != other:
            here, there = [k for k in keys if k not in other], [k for k in other if k not in keys]
            at = next((i for i, (a, b) in enumerate(zip(keys, other)) if a != b), min(len(keys), len(other)))
            raise ValueError(f"the {len(keys)} keys of this array and the {len(other)} of params.pair_urls do not "
                             f"pair plane for plane: {len(here)} only here {here[:SHOWN]}, {len(there)} only there "
                             f"{there[:SHOWN]}; the first plane that differs is {at} "
                             f"({keys[at:at + 1]} here, {other[at:at + 1]} there)")
    members = [m for _, m in found if m is not None]
    layouts: dict[_Layout, list[str]] = {}
    for m in members:
        layouts.setdefault(m.layout, []).append(m.where)
    if len(layouts) > 1:
        groups = sorted(layouts.items(), key=lambda kv: -len(kv[1]))
        seen = "; ".join(f"{len(v)} of {k}, e.g. {v[0]}" for k, v in groups[:FOLDERS]) + \
            (f"; and {len(groups) - FOLDERS} more shapes" if len(groups) > FOLDERS else "")
        raise ValueError("the chosen members do not have one shape and dtype, so they are not one stack: "
                         f"{seen}. Choose the members of one shape with params.members, one array per shape")
    return _Stack(members)
