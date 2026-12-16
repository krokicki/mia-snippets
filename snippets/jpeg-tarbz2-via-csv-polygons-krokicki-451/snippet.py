"""The JPEG members of one bzip2-compressed tar archive (`.tar.bz2`), chosen by a glob over their names and, where
they differ in height and width, by `size`: one image per z plane in the order of the names (`zcyx` for colour,
`zyx` for grey). With `regions`, the name of a VIA (VGG Image Annotator) annotation CSV in the same archive, the
array is the label of those same planes instead: the polygon and rect regions of the rows that name each JPEG,
painted on that JPEG's grid, and an all-background plane for an image without rows.

A tar.bz2 has no index of members, and its bytes cannot be asked for by member, so the url is staged whole with
`io.fetch`. bzip2 is a row of blocks that inflate independently (about 900 kB of the tar each), so the first
`open_array` of an archive inflates every block once, to list the tar and to read each JPEG's frame header, and
keeps where each block starts; `read` then inflates only the blocks that hold the member it decodes. That index
is kept for the job, so the arrays that bind one archive (a raw and a label per size) build it once.
"""
import bz2
import csv
import io as stdio
import json
import math
import re
import tarfile
from bisect import bisect_right
from fnmatch import fnmatchcase
from pathlib import Path
from typing import NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

BLOCK = 0x314159265359      # the 48 bits that start a bzip2 block, at any bit of the file
END = 0x177245385090        # the 48 bits that end a bzip2 stream; the stream's CRC follows
PIECE = 4 << 20             # bytes of the archive searched for those bits at a time
TRIES = 4                   # how many following marks are tried as a block's end (a mark may be chance bits)
KEPT = 4                    # inflated blocks kept in memory
ARCHIVES = 4                # archive indexes kept for the job
HEAD = 1 << 16              # bytes of a JPEG read for its frame header before the whole member is
CSV_MAX = 64 << 20          # bytes of the largest annotation CSV read
SHOWN = 4                   # names quoted per folder, or per list, in an error
FOLDERS = 12                # folders quoted in an error
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}     # JPEG start-of-frame markers
PAINTS = ("semantic", "instance")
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
            raise ValueError(f"{address}: not a bzip2 file: header={head!r}; this snippet reads a .tar.bz2 only")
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

    def readinto(self, b) -> int:
        view = memoryview(b).cast("B")
        data = self._src.read_at(self._pos, len(view))
        view[:len(data)] = data
        self._pos += len(data)
        return len(data)


class _Kind(NamedTuple):
    """What a JPEG's frame header states."""
    samples: int                # 1 grey, 3 colour
    height: int
    width: int

    def __str__(self) -> str:
        return f"uint8 {'grey' if self.samples == 1 else 'RGB'} {self.height} x {self.width} (y, x)"


class _File(NamedTuple):
    """One regular member of the tar."""
    offset: int                 # of its first byte in the inflated tar
    size: int
    kind: _Kind | None          # of a JPEG this snippet reads; None for any other file
    orientation: int | None     # a JPEG's Exif orientation, when it states one
    problem: str                # why it has no kind


class _Archive(NamedTuple):
    url: str
    src: _Inflated
    files: dict[str, _File]     # by member name, in the tar's order


_archives: dict[str, _Archive] = {}     # by url: the archives indexed last in this job


def _orientation(exif: bytes) -> int | None:
    """The Orientation tag (0x0112) of a TIFF-structured Exif block's first IFD, or None."""
    order = {b"II": "little", b"MM": "big"}.get(exif[:2])
    if order is None or len(exif) < 8:
        return None
    ifd = int.from_bytes(exif[4:8], order)
    for k in range(int.from_bytes(exif[ifd:ifd + 2], order)):
        entry = exif[ifd + 2 + 12 * k:ifd + 14 + 12 * k]
        if len(entry) == 12 and int.from_bytes(entry[:2], order) == 0x0112:
            return int.from_bytes(entry[8:10], order)
    return None


def _frame(data: bytes) -> tuple[int, _Kind, int | None] | None:
    """(bits per sample, kind, Exif orientation) from the segments before a JPEG's first scan, or None when
    `data` holds no frame header; nothing is decoded."""
    pos, orientation = 2, None
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xFF:                              # a fill byte before the marker
            pos += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:    # markers without a length
            pos += 2
            continue
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        if marker == 0xE1 and data[pos + 4:pos + 10] == b"Exif\x00\x00" and orientation is None:
            orientation = _orientation(data[pos + 10:pos + 2 + length])
        if marker in SOF and pos + 10 <= len(data):
            kind = _Kind(data[pos + 9], int.from_bytes(data[pos + 5:pos + 7], "big"),
                         int.from_bytes(data[pos + 7:pos + 9], "big"))
            return data[pos + 4], kind, orientation
        if marker == 0xDA:                              # start of scan: no frame header came before it
            break
        pos += 2 + length
    return None


def _file(src: _Inflated, offset: int, size: int) -> _File:
    """A member as the index keeps it; a member that starts as a JPEG has its frame header read."""
    if src.read_at(offset, 3) != b"\xff\xd8\xff":
        return _File(offset, size, None, None, "not a JPEG file")
    found = _frame(src.read_at(offset, min(size, HEAD)))
    if found is None and size > HEAD:
        found = _frame(src.read_at(offset, size))
    if found is None:
        return _File(offset, size, None, None, "a JPEG without a frame header")
    bits, kind, orientation = found
    if bits != 8 or kind.samples not in (1, 3) or not kind.height or not kind.width:
        return _File(offset, size, None, orientation, f"a JPEG of {bits} bits, {kind.samples} samples, "
                     f"{kind.height} x {kind.width}; this snippet reads 8-bit grey and colour JPEGs")
    return _File(offset, size, kind, orientation, "")


def _archive(io: IO, url: str) -> _Archive:
    """The archive at url, indexed: staged whole, every bzip2 block inflated once to list the tar's regular
    members and to read each JPEG's frame header as the walk passes it."""
    if url in _archives:
        return _archives[url]
    if "::" in url:
        raise ValueError(f"{url}: give the archive's plain url; its members are chosen by params.members, not by ::")
    src = _Inflated(io.fetch(url), url)
    files: dict[str, _File] = {}
    try:
        with tarfile.open(fileobj=_Window(src), mode="r:") as tar:
            for info in tar:
                if not info.isreg() or info.issparse():
                    continue
                name = info.name[2:] if info.name.startswith("./") else info.name
                if name in files:
                    raise ValueError(f"{url}: the tar holds {name!r} twice")
                # the member's first bytes are read here, while its blocks are the ones inflated last
                files[name] = _file(src, info.offset_data, info.size)
    except tarfile.TarError as e:
        raise ValueError(f"{url}: the bzip2 file does not hold a tar archive ({e})") from None
    while len(_archives) >= ARCHIVES:
        del _archives[next(iter(_archives))]
    _archives[url] = _Archive(url, src, files)
    return _archives[url]


def _base(name: str) -> str:
    return name.rsplit("/", 1)[-1]


def _natural(name: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key: runs of digits compare as numbers (Image_2 before Image_10), ties by the text itself."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", name) if p], name


def _offer(names: list[str]) -> str:
    """What an archive holds, for an error: per folder its number of files, their extensions and its first names."""
    folders: dict[str, list[str]] = {}
    for n in sorted(names, key=_natural):
        folders.setdefault(n[:n.rfind("/") + 1], []).append(n)
    parts = []
    for folder, held in sorted(folders.items())[:FOLDERS]:
        ext: dict[str, int] = {}
        for n in held:
            e = _base(n).rpartition(".")[2].lower() if "." in _base(n) else ""
            ext[e] = ext.get(e, 0) + 1
        kinds = ", ".join(f"{c} .{e}" if e else f"{c} without extension" for e, c in sorted(ext.items()))
        parts.append(f"{folder!r} ({len(held)} files: {kinds}; " + ", ".join(repr(_base(n)) for n in held[:SHOWN]) +
                     (", ..." if len(held) > SHOWN else "") + ")")
    return f"its {len(names)} files by folder: " + "; ".join(parts) + \
        (f"; and {len(folders) - FOLDERS} more folders" if len(folders) > FOLDERS else "")


def _sizes(kinds: dict[_Kind, list[str]]) -> str:
    """The sizes of the matched files, for an error: each written as the `size` that binds it."""
    plain = len({(k.height, k.width) for k in kinds}) == len(kinds)     # no two differ in samples alone
    return "; ".join(f"size: {[k.height, k.width] if plain else list(k)} ({len(v)} files, {k}, e.g. {v[0]!r})"
                     for k, v in sorted(kinds.items(), key=lambda kv: (-len(kv[1]), kv[0])))


def _chosen(archive: _Archive, pattern: str | None, size: list[int] | None) -> list[str]:
    """The names of the JPEG members the binding chose, in plane order: those the glob matches (every .jpg and
    .jpeg without one) and, of them, those of `size`. All are of one kind."""
    url, files = archive.url, archive.files

    def wanted(name: str) -> bool:      # ._<name> is the AppleDouble file macOS tar writes beside <name>: no image
        if _base(name).startswith("._"):
            return False
        return fnmatchcase(name, pattern) if pattern is not None else name.lower().endswith((".jpg", ".jpeg"))

    names = [n for n in files if wanted(n)]
    if not names:
        what = "has no member ending in .jpg or .jpeg" if pattern is None else \
            f"has no member matching params.members {pattern!r}"
        raise ValueError(f"{url} {what}; {_offer(list(files))}")
    bad = [n for n in names if files[n].kind is None]
    if bad:
        raise ValueError(f"{url}: {len(bad)} of the {len(names)} members params.members {pattern!r} matches are no "
                         f"JPEG images this snippet reads, e.g. {bad[0]!r} ({files[bad[0]].problem}); narrow "
                         f"params.members to the images; {_offer(list(files))}")
    kinds: dict[_Kind, list[str]] = {}
    for n in sorted(names, key=_natural):
        kinds.setdefault(files[n].kind, []).append(n)
    of = f"the {len(names)} JPEGs " + ("ending in .jpg or .jpeg" if pattern is None else
                                       f"params.members {pattern!r} matches") + f" in {url}"
    if size is None:
        if len(kinds) > 1:
            raise ValueError(f"{of} are not of one size, and one array holds files of one size, unpadded; give "
                             f"params.size, one array per size: {_sizes(kinds)}")
        return next(iter(kinds.values()))
    fit = [k for k in kinds if [k.height, k.width] == size[-2:] and (len(size) == 2 or k.samples == size[0])]
    if len(fit) != 1:
        why = "none is" if not fit else "they differ in samples (grey and colour): give [samples, height, width]"
        raise ValueError(f"params.size {size}: of {of} {why}; they are {_sizes(kinds)}")
    return kinds[fit[0]]


class _Images:
    """The chosen JPEGs, one per z plane."""

    def __init__(self, archive: _Archive, names: list[str]):
        self._archive, self._names = archive, names
        self._kind = kind = archive.files[names[0]].kind
        self._last: tuple[int, np.ndarray] | None = None    # the member decoded last: c planes are read one by one
        self.axes = "zcyx" if kind.samples == 3 else "zyx"
        self.shape = (len(names),) + ((3,) if kind.samples == 3 else ()) + (kind.height, kind.width)
        self.dtype = np.dtype(np.uint8)
        self.voxel_size_nm = None       # a JPEG's density fields describe print size
        self.access = "plane"           # a JPEG is decoded whole

    def read(self, region: Region) -> np.ndarray:
        zsel = region.get("z", slice(None))
        if not isinstance(zsel, slice):
            return self._plane(range(len(self._names))[zsel], region)   # IndexError when out of range, like numpy
        planes = [self._plane(k, region) for k in range(len(self._names))[zsel]]
        if not planes:
            idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])
            return np.empty((0,) + np.empty(self.shape[1:], bool)[idx].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, region: Region) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            name = self._names[k]
            f = self._archive.files[name]
            where = f"{self._archive.url} member {name!r}"
            data = self._archive.src.read_at(f.offset, f.size)
            if len(data) != f.size:
                raise ValueError(f"{where} ends behind the archive's last byte (truncated?)")
            try:
                a = np.asarray(imagecodecs.jpeg_decode(data))
            except Exception as e:
                raise ValueError(f"{where} does not decode as a JPEG: {e}") from None
            want = (self._kind.height, self._kind.width) + ((3,) if self._kind.samples == 3 else ())
            if a.shape != want or a.dtype != np.uint8:
                raise ValueError(f"{where} decodes as {a.dtype} {a.shape}, its frame header said uint8 {want}")
            self._last = (k, a)
        a = self._last[1]
        ysel, xsel = region.get("y", slice(None)), region.get("x", slice(None))
        if a.ndim == 3:
            return np.moveaxis(a, -1, 0)[region.get("c", slice(None)), ysel, xsel].copy()
        return a[ysel, xsel].copy()


def _span(sel: int | slice, n: int) -> tuple[int, int, int | slice]:
    """(first, end, rest) of a selection along an axis of n: the bounds of the pixels it takes, and the
    selection to apply to those pixels."""
    if not isinstance(sel, slice):
        k = range(n)[sel]
        return k, k + 1, 0
    r = range(n)[sel]
    if not len(r):
        return 0, 0, slice(0, 0)
    lo = min(r[0], r[-1])
    return lo, max(r[0], r[-1]) + 1, slice(r.start - lo, r.stop - lo if r.stop >= lo else None, r.step)


def _inside(xy: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> tuple[int, int, np.ndarray]:
    """(first row, first column, mask): the pixels of rows [y0, y1) and columns [x0, x1) whose centres lie
    inside the closed polygon `xy` by the even-odd rule, as a mask over the polygon's part of that window."""
    ya, yb = max(math.floor(xy[:, 1].min()), y0), min(math.ceil(xy[:, 1].max()), y1)
    xa, xb = max(math.floor(xy[:, 0].min()), x0), min(math.ceil(xy[:, 0].max()), x1)
    if yb <= ya or xb <= xa:
        return ya, xa, np.zeros((0, 0), bool)
    a, b = xy, np.roll(xy, -1, axis=0)
    yc = np.arange(ya, yb)[:, None] + 0.5                               # pixel-centre rows
    ri, ei = np.nonzero((a[:, 1] <= yc) != (b[:, 1] <= yc))             # the edges crossing each row
    xc = a[ei, 0] + (yc[ri, 0] - a[ei, 1]) * (b[ei, 0] - a[ei, 0]) / (b[ei, 1] - a[ei, 1])
    first = np.clip(np.ceil(xc - 0.5) - xa, 0, xb - xa).astype(np.int64)    # first pixel centre right of the edge
    count = np.zeros((yb - ya, xb - xa + 1), np.int32)
    np.add.at(count, (ri, first), 1)
    return ya, xa, (np.cumsum(count, axis=1)[:, :-1] & 1).astype(bool)


def _area(xy: np.ndarray) -> float:
    b = np.roll(xy, -1, axis=0)
    return abs(float((xy[:, 0] * b[:, 1] - b[:, 0] * xy[:, 1]).sum())) / 2


def _shape(cell: str, where: str) -> np.ndarray | None:
    """The outline of one row's region as (n, 2) x, y vertices; None for a row without a region."""
    try:
        shape = json.loads(cell) if cell.strip() else {}
    except ValueError as e:
        raise ValueError(f"{where}: region_shape_attributes is not JSON ({e}): {cell[:80]!r}") from None
    if not shape:
        return None                 # VIA writes one row with {} for an image without regions
    name = shape.get("name") if isinstance(shape, dict) else None
    try:
        if name == "polygon":
            xy = np.array([shape["all_points_x"], shape["all_points_y"]], np.float64).T
        elif name == "rect":
            x, y, w, h = (float(shape[k]) for k in ("x", "y", "width", "height"))
            xy = np.array([[x, y], [x + w, y], [x + w, y + h], [x, y + h]])
        else:
            raise ValueError(f"{where}: a region of shape {name!r}; this snippet paints polygon and rect regions "
                             "only")
    except (KeyError, TypeError) as e:
        raise ValueError(f"{where}: a {name} region without its coordinates ({e}): {cell[:80]!r}") from None
    if xy.ndim != 2 or len(xy) < 3 or not np.isfinite(xy).all():
        raise ValueError(f"{where}: a {name} region that is no outline of 3 or more points: {cell[:80]!r}")
    return xy


def _regions(archive: _Archive, member: str, names: list[str]) -> list[list[np.ndarray]]:
    """Per chosen JPEG, the outlines of the rows of the VIA CSV `member` that name it, in row order."""
    url, files = archive.url, archive.files
    where = f"{url} member {member!r}"
    f = files.get(member)
    if f is None or f.kind is not None:
        other = sorted((n for n, g in files.items() if g.kind is None), key=_natural)
        raise ValueError(f"{url} has no annotation file {member!r} (params.regions is the full member name of a "
                         f"VIA CSV); its {len(other)} files that are no JPEG: " + ", ".join(map(repr, other[:24])) +
                         (", ..." if len(other) > 24 else ""))
    if f.size > CSV_MAX:
        raise ValueError(f"{where} is {f.size} bytes; an annotation CSV of up to {CSV_MAX} is read")
    try:
        text = archive.src.read_at(f.offset, f.size).decode("utf-8-sig")
        rows = [r for r in csv.reader(stdio.StringIO(text, newline="")) if any(c.strip() for c in r)]
    except (UnicodeDecodeError, csv.Error) as e:
        raise ValueError(f"{where} is not read as a CSV text file: {e}") from None
    header = [c.strip().lstrip("#") for c in rows[0]] if rows else []
    col = {c: i for i, c in enumerate(header)}
    lacks = [c for c in ("filename", "region_shape_attributes") if c not in col]
    if lacks:
        raise ValueError(f"{where} is not a VIA annotation CSV: its header {header[:12]} has no column "
                         f"{' and '.join(lacks)}")
    planes: dict[str, list[int]] = {}
    for k, n in enumerate(names):
        planes.setdefault(_base(n), []).append(k)
    held: dict[str, str] = {_base(n): n for n, g in files.items() if g.kind is not None}
    out: list[list[np.ndarray]] = [[] for _ in names]
    unknown: dict[str, None] = {}
    rowed: set[int] = set()
    for number, row in enumerate(rows[1:], 2):
        if len(row) < len(header):
            raise ValueError(f"{where}: row {number} has {len(row)} fields, the header {len(header)}")
        base = _base(row[col["filename"]].strip())
        if base not in held:
            unknown[base] = None
            continue
        at = planes.get(base)
        if at is None:
            continue                    # an image of the archive that is not of this array: another array's
        if len(at) > 1:
            raise ValueError(f"{where}: row {number} names {base!r}, and the chosen members hold that file name "
                             f"{len(at)} times ({', '.join(repr(names[k]) for k in at[:SHOWN])}); narrow "
                             "params.members to one folder")
        k, here = at[0], f"{where}: row {number} ({base!r})"
        stated = row[col["file_size"]].strip() if "file_size" in col else ""
        if stated.isdigit() and int(stated) > 0 and int(stated) != files[names[k]].size:
            raise ValueError(f"{here} states a file of {stated} bytes, and {names[k]!r} has "
                             f"{files[names[k]].size}: the rows were not drawn on this file")
        rowed.add(k)
        xy = _shape(row[col["region_shape_attributes"]], here)
        if xy is not None:
            out[k].append(xy)
    if unknown:
        raise ValueError(f"{where} names {len(unknown)} files that are no JPEG of the archive, e.g. "
                         f"{', '.join(map(repr, list(unknown)[:SHOWN]))}; its rows are matched to the JPEGs by file "
                         f"name. {_offer(list(files))}")
    if not rowed:
        folders = sorted({held[b][:held[b].rfind("/") + 1] for b in
                          (_base(r[col["filename"]].strip()) for r in rows[1:])})
        raise ValueError(f"{where}: none of its {len(rows) - 1} rows names one of the {len(names)} chosen JPEGs "
                         f"(e.g. {names[0]!r}); the files it names lie in {folders[:FOLDERS]}: choose those with "
                         "params.members, or another CSV with params.regions")
    for k in rowed:
        if files[names[k]].orientation not in (None, 1):
            raise ValueError(f"{url} member {names[k]!r} states the Exif orientation {files[names[k]].orientation}:"
                             " an annotation tool shows it turned, so its regions are not on the stored grid, "
                             "which is the one the JPEG is read on")
    return out


class _Labels:
    """The regions of each chosen JPEG painted on its grid, one image per z plane."""

    def __init__(self, kind: _Kind, regions: list[list[np.ndarray]], paint: str):
        self._regions, self._instance = regions, paint == "instance"
        # larger regions first, so where two overlap the smaller one is on top (the earlier row of equal ones)
        self._order = [sorted(range(len(r)), key=lambda i: (-_area(r[i]), -i)) for r in regions]
        self.axes = "zyx"
        self.shape = (len(regions), kind.height, kind.width)
        self.dtype = np.dtype(np.uint16 if self._instance else np.uint8)
        self.voxel_size_nm = None
        self.access = "plane"           # planes are independent images; a region of one is painted by itself

    def read(self, region: Region) -> np.ndarray:
        zsel = region.get("z", slice(None))
        if not isinstance(zsel, slice):
            return self._plane(range(len(self._regions))[zsel], region)
        planes = [self._plane(k, region) for k in range(len(self._regions))[zsel]]
        if not planes:
            idx = tuple(region.get(a, slice(None)) for a in "yx")
            return np.empty((0,) + np.empty(self.shape[1:], bool)[idx].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, region: Region) -> np.ndarray:
        """The region of plane k: only the rows and columns asked for are painted."""
        y0, y1, yrest = _span(region.get("y", slice(None)), self.shape[1])
        x0, x1, xrest = _span(region.get("x", slice(None)), self.shape[2])
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        for i in self._order[k]:
            ya, xa, mask = _inside(self._regions[k][i], y0, y1, x0, x1)
            part = out[ya - y0:ya - y0 + mask.shape[0], xa - x0:xa - x0 + mask.shape[1]]
            part[mask] = i + 1 if self._instance else 1
        return out[yrest, xrest].copy()


def open_array(src: Source, io: IO) -> Array:
    pattern, size = src.params.get("members"), src.params.get("size")
    member, paint = src.params.get("regions"), src.params.get("paint")
    if pattern is not None and not (isinstance(pattern, str) and pattern):
        raise ValueError(f"params.members must be a glob over the tar member names, got {pattern!r}")
    if size is not None and not (isinstance(size, list) and len(size) in (2, 3) and
                                 all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in size)):
        raise ValueError(f"params.size must be [height, width] in pixels (or [samples, height, width]), got {size!r}")
    if member is not None and not (isinstance(member, str) and member):
        raise ValueError(f"params.regions must be the member name of a VIA CSV in the archive, got {member!r}")
    if member is None and paint is not None:
        raise ValueError("params.paint says how the regions of params.regions are painted, which is not set")
    if member is not None and paint not in PAINTS:
        raise ValueError(f"params.paint must be one of {PAINTS} when params.regions is set, got {paint!r}: "
                         "'semantic' paints every region 1, 'instance' paints each region of an image its row "
                         "number among that image's rows, from 1")
    if len(src.urls) != 1:
        raise ValueError(f"exactly one url is read, the tar.bz2 archive's; got {len(src.urls)}. An array of the "
                         "members of another archive is another entry of the binding")
    archive = _archive(io, src.urls[0])
    names = _chosen(archive, pattern, size)
    if member is None:
        return _Images(archive, names)
    regions = _regions(archive, member, names)
    most = max(len(r) for r in regions)
    if paint == "instance" and most > 65535:
        raise ValueError(f"{archive.url} member {member!r}: an image with {most} regions; instance ids are uint16")
    return _Labels(archive.files[names[0]].kind, regions, paint)
