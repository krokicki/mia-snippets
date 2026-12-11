"""One 3D MRC tomogram that is a member of a zstd-compressed tar archive (.tar.zst), as zyx; or, as a label on the
same grid, the objects of one class of its object list (`<tomogram>_objl.xml`, one <object> per particle with
class_label, x, y, z), each marked with its 1-based number in the file.

A tar.zst has no index: a member is reached by decompressing the archive from its first byte. The compressed bytes
come through `io.open` (range requests, cached, counted against the job's cap), a few MiB at a time, and the
decompressed stream is never held: it is produced one piece of BLOCKS zstd blocks at a time.

The harness environment has no streaming zstd decoder, only `imagecodecs.zstd_decode`, which decodes a complete
frame. `_Zstd` therefore cuts the frame into pieces itself. A zstd block depends on four things that earlier
blocks left behind: the last window of output, three repeat offsets, the Huffman table of the literals and the
three FSE tables of the sequences. Each piece is decoded as a frame of its own, made of
  - filler, then the earlier blocks that last set the Huffman table (and those they depend on in turn), decoded
    again only for that table;
  - three one-sequence blocks written here that set the repeat offsets;
  - the true window, as raw blocks;
  - the piece's own blocks, byte for byte;
  - a known pattern as raw blocks and three one-sequence blocks that each copy from one repeat offset: where in
    the pattern the copy came from says what the offset is after the piece.
The FSE tables are not set up: a piece ends before a block that sets all three itself (every block with sequences
does, in a stream written at zstd's levels below 6, the default 3 among them, which never repeat an FSE table;
a stream of a higher level is cut where it does not, and is refused where it would have to be cut and cannot).
The state between two pieces (`_State`) is kept at the start of a wanted member and every SPAN of output, so a
plane is read again from the state before it and not from the archive's start. The frame's checksum is not
verified. The arrays of one job share the archive: it is walked once, as far as the furthest member wanted."""
import bisect
import struct
import tarfile
import xml.etree.ElementTree as ET
from fnmatch import fnmatchcase
from typing import Any, NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, BudgetExceeded, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "mrc-objl-tarzst-member-krokicki-203"
READ = 8 << 20          # compressed bytes asked of the file at a time: one range request of io
BMAX = 1 << 17          # the largest zstd block, compressed or not
BLOCKS = 128            # zstd blocks decoded at a time: at most 16 MiB of output
LIMIT = 2048            # blocks a piece grows to while it waits for a block that sets its FSE tables itself
SPAN = 256 << 20        # output bytes between two kept states
MAGIC = b"\x28\xb5\x2f\xfd"
END = b"\x01\x00\x00"   # an empty raw block with the last-block flag
PROBE = 17              # output bytes of a probe block: one literal and a match of 16
SHOWN = 40              # names, classes or objects an error lists
GLOB_CHARS = "*?["
MODES = {0: "i1", 1: "i2", 2: "f4", 6: "u2", 12: "f2"}     # MRC mode -> numpy kind and size
LABEL_PARAMS = ("class_label", "objl", "first_voxel", "y_origin", "z_origin", "radius", "tomo_idx")
Index = int | slice


class _Block(NamedTuple):
    """A compressed block that set an entropy table: kept to set it again in a later piece."""
    index: int
    data: bytes                     # its 3-byte header without the last-block flag, and its content
    deps: tuple["_Block", ...]      # the blocks whose tables it uses itself


class _State(NamedTuple):
    """Where the decoder stands between two blocks."""
    cpos: int                       # compressed offset of the next block header, or of the next frame
    opos: int                       # output offset
    frame: tuple[int, int, int] | None   # window size, window descriptor byte, has a checksum; None between frames
    fout: int                       # output of this frame so far
    reps: tuple[int, int, int]      # the repeat offsets
    tables: tuple[_Block | None, ...]    # the blocks that last set the Huffman, LL, OF and ML tables
    window: bytes                   # the last min(window size, fout) bytes of output
    nblk: int


def _pattern(n: int) -> bytes:
    """n bytes in which no run of 16 occurs twice (checked where it is used), ending the same for every n."""
    x = np.arange(n // 8 + 1, dtype=np.uint64) * np.uint64(0x9E3779B97F4A7C15) + np.uint64(0x1234567)
    x ^= x >> np.uint64(29)
    x *= np.uint64(0xBF58476D1CE4E5B9)
    x ^= x >> np.uint64(32)
    return x.astype("<u8").tobytes()[:n][::-1]


def _pieces(data: bytes, size: int, bmax: int, rle: bool = False) -> bytes:
    """`data` as raw blocks, or `size` zero bytes as RLE blocks, of at most `bmax` bytes each."""
    out = []
    for i in range(0, size, bmax):
        n = min(bmax, size - i)
        out.append(((n << 3) | 2).to_bytes(3, "little") + b"\0" if rle
                   else (n << 3).to_bytes(3, "little") + data[i:i + n])
    return b"".join(out)


def _seq_block(literal: int, value: int, ml_code: int) -> bytes:
    """A compressed block of one literal and one sequence: literal length 1, match length ml_code + 3 and the
    offset value `value` (1 to 3: a repeat offset; above: the offset value - 3). All three codes in RLE mode, so
    the bitstream holds only the offset's extra bits under its end mark."""
    code = value.bit_length() - 1
    bits = (value - (1 << code)) | (1 << code)
    body = bytes((0x08, literal, 0x01, 0x54, 0x01, code, ml_code)) + bits.to_bytes(code // 8 + 1, "little")
    return ((len(body) << 3) | 4).to_bytes(3, "little") + body


def _closure(tables: tuple[_Block | None, ...]) -> list[_Block]:
    """The blocks that set the current tables and every block those need, in stream order."""
    seen: dict[int, _Block] = {}
    todo = [b for b in tables if b is not None]
    while todo:
        b = todo.pop()
        if b.index not in seen:
            seen[b.index] = b
            todo.extend(b.deps)
    return [seen[k] for k in sorted(seen)]


class _Zstd:
    """The decompressed bytes of a zstd file (one frame or several, skippable frames passed over) as a seekable
    read-only file, over a seekable file `raw` of the compressed bytes. See the module's text for how."""

    def __init__(self, raw: Any, what: str):
        self._raw, self._what = raw, what
        self._cbuf, self._cbase = b"", 0
        start = _State(0, 0, None, 0, (1, 4, 8), (None,) * 4, b"", 0)
        self._offsets, self._states = [0], [start]      # the kept states, sorted by output offset
        self._cur, self._buf, self._next = start, b"", start    # the piece held: its state, bytes, the state after
        self._pos = 0
        self._size: int | None = None
        self._pat = b""
        self.compressed = 0             # the furthest compressed offset decoded

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        if whence == 2:
            while self._size is None:
                self._hold(self._next.opos + (1 << 50))
            pos += self._size
        elif whence == 1:
            pos += self._pos
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        parts: list[bytes] = []
        left = n if n is not None and n >= 0 else -1
        while left and self._hold(self._pos):
            i = self._pos - self._cur.opos
            piece = self._buf[i:i + left] if left > 0 else self._buf[i:]
            parts.append(piece)
            self._pos += len(piece)
            left -= len(piece) if left > 0 else 0
        return b"".join(parts)

    def mark(self, pos: int) -> None:
        """Keep the state of the piece that holds `pos`, so that a later read from there starts at that piece."""
        if self._hold(pos) and self._cur.opos not in self._offsets:
            k = bisect.bisect_right(self._offsets, self._cur.opos)
            self._offsets.insert(k, self._cur.opos)
            self._states.insert(k, self._cur)

    def _hold(self, pos: int) -> bool:
        """Make the piece held the one with `pos`; False when the stream ends at or before it."""
        if self._cur.opos <= pos < self._cur.opos + len(self._buf):
            return True
        if self._size is not None and pos >= self._size:
            return False
        s = self._states[bisect.bisect_right(self._offsets, pos) - 1]
        if s.opos <= self._next.opos <= pos:
            s = self._next
        while True:
            step = self._step(s)
            if step is None:
                self._size = s.opos
                return False
            self._cur, self._buf, self._next = s, step[1], step[0]
            s = step[0]
            if s.opos - self._offsets[-1] >= SPAN:
                self._offsets.append(s.opos)
                self._states.append(s)
            if pos < s.opos:
                return True

    def _get(self, pos: int, n: int) -> bytes:
        i = pos - self._cbase
        if i < 0 or i + n > len(self._cbuf):
            self._raw.seek(pos)
            self._cbuf, self._cbase, i = self._raw.read(max(n, READ)), pos, 0
        return self._cbuf[i:i + n]

    def _bad(self, why: str, pos: int) -> ValueError:
        return ValueError(f"{NAME}: {self._what} is not a zstd stream this snippet reads: {why} at compressed "
                          f"offset {pos}")

    def _frame(self, cpos: int) -> tuple[tuple[int, int, int], int] | None:
        """The frame that starts at `cpos`, and where its first block is; None at the end of the file."""
        while True:
            head = self._get(cpos, 18)
            if not head:
                return None
            if len(head) >= 8 and head[1:4] == b"\x2a\x4d\x18" and head[0] & 0xF0 == 0x50:     # skippable frame
                cpos += 8 + int.from_bytes(head[4:8], "little")
                continue
            if head[:4] != MAGIC or len(head) < 6:
                raise self._bad(f"no zstd frame (bytes {head[:4].hex()})", cpos)
            fhd = head[4]
            if fhd & 3:
                raise self._bad("a frame that needs a dictionary", cpos)
            if fhd & 8:
                raise self._bad("a frame header with its reserved bit set", cpos)
            single, p = fhd >> 5 & 1, 5
            if not single:
                descriptor, p = head[p], p + 1
                window = 1 << (10 + (descriptor >> 3))
                window += (window >> 3) * (descriptor & 7)
            n = (single, 2, 4, 8)[fhd >> 6]
            if single:
                window = int.from_bytes(head[p:p + n], "little") + (256 if n == 2 else 0)
                descriptor = min(max((window - 1).bit_length() - 10, 0), 21) << 3
            return (window, descriptor, fhd >> 2 & 1), cpos + p + n

    def _track(self, index: int, block: bytes,
               tables: list[_Block | None]) -> tuple[list[_Block | None], bool | None]:
        """`tables` after a compressed block: which blocks last set the Huffman, LL, OF and ML tables. And
        whether its sequences repeat an FSE table of an earlier block; None for a block without sequences."""
        c = memoryview(block)[3:]
        try:
            kind, fmt = c[0] & 3, c[0] >> 2 & 3
            if kind < 2:                                    # raw or RLE literals
                h = 1 if not fmt & 1 else fmt // 2 + 2
                size = c[0] >> 3 if h == 1 else int.from_bytes(c[:h], "little") >> 4
                p = h + (size if kind == 0 else 1)
            else:                                           # Huffman-coded literals, with a tree or without
                h, bits = (3, 3, 4, 5)[fmt], (10, 10, 14, 18)[fmt]
                p = h + (int.from_bytes(c[:h], "little") >> (4 + bits) & ((1 << bits) - 1))
            modes = None
            if c[p]:
                p += 1 if c[p] < 128 else 2 if c[p] < 255 else 3
                modes = c[p]
        except IndexError:
            raise self._bad(f"block {index} is cut short", self._cbase) from None
        uses = [tables[0]] if kind == 3 else []
        sets = [kind == 2, False, False, False]
        if modes is not None:
            for k, shift in ((1, 6), (2, 4), (3, 2)):
                if modes >> shift & 3 == 3:
                    uses.append(tables[k])
                else:
                    sets[k] = True
        if any(b is None for b in uses):
            raise self._bad(f"block {index} repeats a table no block set", self._cbase)
        repeats = None if modes is None else not all(sets[1:])
        if not any(sets):
            return tables, repeats
        deps = {b.index: b for b in uses if b is not None}
        made = _Block(index, block, tuple(deps[k] for k in sorted(deps)))
        return [made if sets[k] else tables[k] for k in range(4)], repeats

    def _decode(self, frame: bytes, bound: int) -> bytes:
        try:
            return imagecodecs.zstd_decode(frame, out=bound)
        except MemoryError:
            raise
        except Exception as e:
            raise ValueError(f"{NAME}: {self._what}: the zstd stream does not decode near compressed offset "
                             f"{self.compressed} ({type(e).__name__}: {e})") from e

    def _probe(self, tail: bytes, start: int, end: int) -> int:
        """The offset a probe block copied its 16 bytes from: `tail[start:end]` is the pattern and the literal
        that stood before them, and no offset of the stream reaches further back."""
        m = tail[end:end + 16]
        found = [r for r in range(1, 16) if all(m[i] == (tail[end - r + i] if i < r else m[i - r])
                                                for i in range(16))]
        i = tail.find(m, start, end)
        while i >= 0:
            found.append(end - i)
            i = tail.find(m, i + 1, end)
        if len(found) != 1:
            raise ValueError(f"{NAME}: {self._what}: the repeat offsets of the zstd stream could not be read back "
                             f"near compressed offset {self.compressed} ({len(found)} candidates); the stream is "
                             f"damaged or this snippet's decoder is wrong for it")
        return found[0]

    def _step(self, s: _State) -> tuple[_State, bytes] | None:
        """Decode the next BLOCKS blocks (fewer at a frame's end) from `s`: the state after them and their output."""
        cpos = s.cpos
        if s.frame is None:
            at = self._frame(cpos)
            if at is None:
                return None
            s = _State(at[1], s.opos, at[0], 0, (1, 4, 8), (None,) * 4, b"", s.nblk)
            cpos = at[1]
        assert s.frame is not None
        window, descriptor, checksum = s.frame
        bmax = min(BMAX, (1 << (10 + (descriptor >> 3))))
        blocks: list[bytes] = []
        tables, bound, last, n = list(s.tables), 0, 0, s.nblk
        exact = not s.fout      # whether the decoder's FSE tables are the stream's: not after a set-up, which
        while not last:         # leaves those of its own blocks, until a block with sequences sets all three
            head = self._get(cpos, 3)
            v = int.from_bytes(head, "little")
            kind, size = v >> 1 & 3, v >> 3
            stored = 1 if kind == 1 else size
            if len(head) < 3 or kind == 3 or size > BMAX:
                raise self._bad("a block header that is cut short or of no known type", cpos)
            block = (v & ~1).to_bytes(3, "little") + self._get(cpos + 3, stored)
            if len(block) < 3 + stored:
                raise self._bad("the file ends inside a block", cpos)
            after, repeats = self._track(n, block, tables) if kind == 2 else (tables, None)
            if len(blocks) >= BLOCKS and (repeats is False or (repeats is None and len(blocks) >= LIMIT)):
                break           # a piece ends before a block that sets its FSE tables itself
            if repeats and not exact:
                raise self._bad("a block that repeats the FSE tables of blocks more than "
                                f"{LIMIT} blocks before it, which this snippet's decoder cannot cut", cpos)
            if len(blocks) >= 4 * LIMIT:
                raise self._bad(f"{len(blocks)} blocks in a row that repeat earlier FSE tables, which this "
                                f"snippet's decoder cannot cut", cpos)
            exact = exact or repeats is not None
            tables, last = after, v & 1
            bound += BMAX if kind == 2 else size
            blocks.append(block)
            cpos, n = cpos + 3 + stored, n + 1
        self.compressed = max(self.compressed, cpos)
        head = MAGIC + bytes((0, descriptor))
        skip = 0
        setup = b""
        if s.fout:
            fill = max(len(s.window), 64)
            # the earlier blocks are decoded out of their place: with repeat offsets that are far from 0, which
            # a block may count down from, and filler that every offset of theirs stays inside
            again = _closure(s.tables)
            donors = (_pieces(b"", fill, bmax, rle=True)
                      + b"".join(_seq_block(0, fill - k * (fill // 4) + 3, 0) for k in (2, 1, 0))
                      + b"".join(b.data for b in again))
            skip = len(self._decode(head + donors + END, fill + 12 + BMAX * len(again))) + 12 + len(s.window)
            setup = (donors + b"".join(_seq_block(0, r + 3, 0) for r in reversed(s.reps))
                     + _pieces(s.window, len(s.window), bmax))
        npat = max(min(window, s.fout + bound), 64)
        if len(self._pat) < npat:
            self._pat = _pattern(npat)
        pattern = _pieces(self._pat[-npat:], npat, bmax)
        probes = b"".join(pattern + _seq_block(self._pat[-1] ^ 0xFF, k, 13) for k in (1, 2, 3))    # each behind
        # its own copy of the pattern, the literal another byte than the pattern's last
        out = self._decode(head + setup + b"".join(blocks) + probes + END, skip + bound + 3 * (npat + PROBE))
        cut = len(out) - 3 * (npat + PROBE)
        if cut < skip or out[skip - len(s.window):skip] != s.window or out[cut:cut + npat] != self._pat[-npat:]:
            raise ValueError(f"{NAME}: {self._what}: a piece of the zstd stream decoded to another layout than "
                             f"it was built with, near compressed offset {cpos}; this snippet's decoder is wrong "
                             f"for this stream")
        new, tail = out[skip:cut], out[cut:]
        reps = tuple(self._probe(tail, k * (npat + PROBE), k * (npat + PROBE) + npat + 1) for k in range(3))
        fout = s.fout + len(new)
        if last:
            return _State(cpos + 4 * checksum, s.opos + len(new), None, 0, (1, 4, 8), (None,) * 4, b"", n), new
        kept = new[-window:] if len(new) >= window else (s.window + new)[-window:]
        return _State(cpos, s.opos + len(new), s.frame, fout, (reps[0], reps[1], reps[2]), tuple(tables),
                      kept, n), new


class _Archive:
    """The regular files of a tar.zst, found as far as the archive was walked."""

    def __init__(self, url: str, io: IO):
        self.url, self.io = url, io
        try:
            raw: Any = io.open(url)
        except NeedsFetch:
            raw = io.fetch(url).open("rb")
        self.z = _Zstd(raw, url)
        self.tar: tarfile.TarFile | None = None
        self.files: dict[str, tuple[int, int]] = {}     # name -> offset of its data in the tar, size
        self.done = False
        self.manifest = ""

    def _next(self) -> bool:
        """Read one more member's header; False at the archive's end."""
        if self.done:
            return False
        try:
            if self.tar is None:
                self.tar = tarfile.open(fileobj=self.z, mode="r:")      # type: ignore[call-overload]
            info = self.tar.next()
        except BudgetExceeded as e:
            raise BudgetExceeded(f"{e}. {self.offers()}") from e
        except tarfile.TarError as e:
            raise ValueError(f"{NAME}: {self.url} does not decompress to a tar archive ({e})") from e
        if info is None:
            self.done = True
            return False
        if info.isreg():
            self.files[info.name] = (info.offset_data, info.size)
            if info.name.rsplit("/", 1)[-1] == "MANIFEST.tsv" and info.size <= 1 << 16 and not self.manifest:
                self.manifest = self.bytes(info.name).decode("utf-8", "replace")
        return True

    def find(self, member: str, what: str) -> str:
        """The name of the one file `member` names (in full, or as a glob that matches one)."""
        if not any(ch in member for ch in GLOB_CHARS):
            while member not in self.files and self._next():
                pass
            if member in self.files:
                return member
        else:
            while self._next():
                pass
            hits = [n for n in self.files if fnmatchcase(n, member)]
            if len(hits) == 1:
                return hits[0]
            if hits:
                raise ValueError(f"{NAME}: {what} {member!r} matches {len(hits)} files of {self.url}, and an "
                                 f"array is one: {', '.join(sorted(hits)[:SHOWN])}")
        raise ValueError(f"{NAME}: {what} {member!r} is not in {self.url}. {self.offers()}")

    def offers(self) -> str:
        names = sorted(self.files)
        shown = ", ".join(f"{n} ({self.files[n][1]} B)" for n in names[:SHOWN])
        more = f", and {len(names) - SHOWN} more" if len(names) > SHOWN else ""
        text = (f"The archive holds {len(names)} files: {shown}{more}" if self.done else
                f"The archive was walked for {self.z.compressed} compressed bytes, not to its end; the files "
                f"seen so far: {shown}{more}")
        if self.manifest:
            lines = self.manifest.splitlines()
            text += (f". Its MANIFEST.tsv lists (paths under the archive's top folder): "
                     + "; ".join(" ".join(ln.split()) for ln in lines[:SHOWN + 1])
                     + (f"; and {len(lines) - SHOWN - 1} more lines" if len(lines) > SHOWN + 1 else ""))
        return text

    def bytes(self, name: str, start: int = 0, size: int | None = None) -> bytes:
        offset, total = self.files[name]
        n = total - start if size is None else size
        self.z.seek(offset + start)
        data = self.z.read(n)
        if len(data) != n:
            raise ValueError(f"{NAME}: {self.url} ends inside its member {name!r}")
        return data


_ARCHIVES: dict[str, _Archive] = {}


def _archive(url: str, io: IO) -> _Archive:
    a = _ARCHIVES.get(url)
    if a is None or a.io is not io:
        a = _ARCHIVES[url] = _Archive(url, io)
    return a


class _Grid(NamedTuple):
    """What the header of an MRC member says."""
    shape: tuple[int, int, int]     # sections, rows, columns
    dtype: np.dtype
    offset: int                     # of the first voxel in the member
    voxel: dict[str, float] | None


def _grid(archive: _Archive, name: str) -> _Grid:
    size = archive.files[name][1]
    if size < 1024:
        raise ValueError(f"{NAME}: member {name!r} is {size} bytes, shorter than an MRC header")
    head = archive.bytes(name, 0, 1024)
    for order in "<>":
        nx, ny, nz, mode = struct.unpack(order + "4i", head[:16])
        if min(nx, ny, nz) > 0 and 0 <= mode < 200:
            break
    else:
        raise ValueError(f"{NAME}: member {name!r} is not an MRC file (its header gives no positive dimensions)")
    if mode not in MODES:
        raise ValueError(f"{NAME}: member {name!r} is MRC mode {mode}; this snippet reads modes "
                         f"{sorted(MODES)} (int8, int16, float32, uint16, float16)")
    mx, my, mz = struct.unpack(order + "3i", head[28:40])
    cell = struct.unpack(order + "3f", head[40:52])
    axes = struct.unpack(order + "3i", head[64:76])
    extended = struct.unpack(order + "i", head[92:96])[0]
    if axes not in ((1, 2, 3), (0, 0, 0)):
        raise ValueError(f"{NAME}: member {name!r} stores its axes as mapc, mapr, maps = {axes}; this snippet "
                         f"reads 1, 2, 3 (columns x, rows y, sections z)")
    dtype = np.dtype(order + MODES[mode])
    offset = 1024 + max(extended, 0)
    if offset + nx * ny * nz * dtype.itemsize > size:
        raise ValueError(f"{NAME}: member {name!r} is {size} bytes, too short for the {nz} x {ny} x {nx} "
                         f"{dtype.name} voxels its header states after {offset} header bytes")
    voxel = None
    if min(cell) > 0 and min(mx, my, mz) > 0:
        voxel = {"z": cell[2] / mz / 10, "y": cell[1] / my / 10, "x": cell[0] / mx / 10}    # cell is in angstrom
    return _Grid((nz, ny, nx), dtype, offset, voxel)


def _picks(region: dict[str, Index], shape: tuple[int, ...]) -> list[np.ndarray]:
    """The indices a region asks for on z, y and x, each as an array (one index for an int)."""
    picks = []
    for axis, n in zip("zyx", shape):
        r = region.get(axis, slice(None))
        if isinstance(r, slice):
            picks.append(np.arange(n)[r])
        else:
            k = int(r) + (n if int(r) < 0 else 0)
            if not 0 <= k < n:
                raise IndexError(f"{NAME}: {axis} = {r} is outside 0 .. {n - 1}")
            picks.append(np.array([k]))
    return picks


def _squeeze(out: np.ndarray, region: dict[str, Index]) -> np.ndarray:
    return out[tuple(slice(None) if isinstance(region.get(a, slice(None)), slice) else 0 for a in "zyx")]


class _Volume:
    """The tomogram: sections read one after the other out of the decompressed stream."""
    axes = "zyx"
    access = "plane"

    def __init__(self, archive: _Archive, name: str, grid: _Grid):
        self._archive, self._name, self._grid = archive, name, grid
        self.shape = grid.shape
        self.dtype = grid.dtype.newbyteorder("=")
        self.voxel_size_nm = grid.voxel

    def read(self, region: dict[str, Index]) -> np.ndarray:
        zs, ys, xs = _picks(region, self.shape)
        out = np.zeros((len(zs), len(ys), len(xs)), self.dtype)
        _, ny, nx = self.shape
        plane = ny * nx * self._grid.dtype.itemsize
        if out.size:
            for k in np.argsort(zs, kind="stable"):         # in stream order, whatever order was asked for
                data = self._archive.bytes(self._name, self._grid.offset + int(zs[k]) * plane, plane)
                out[k] = np.frombuffer(data, self._grid.dtype).reshape(ny, nx)[np.ix_(ys, xs)]
        return _squeeze(out, region)


class _Points:
    """The objects of one class, each a voxel (or a ball) holding its 1-based number in the object list."""
    axes = "zyx"
    access = "plane"        # a plane costs no bytes: the list is read at open

    def __init__(self, grid: _Grid, zyx: np.ndarray, ids: np.ndarray, radius: int, top: int):
        self.shape = grid.shape
        self.dtype = np.dtype("uint16" if top <= 0xFFFF else "uint32")
        self.voxel_size_nm = grid.voxel
        self._zyx, self._ids, self._radius = zyx, ids, radius

    def read(self, region: dict[str, Index]) -> np.ndarray:
        picks = _picks(region, self.shape)
        out = np.zeros(tuple(len(p) for p in picks), self.dtype)
        r = self._radius
        near = np.ones(len(self._ids), bool)
        for a in range(3):
            if not len(picks[a]):
                return _squeeze(out, region)
            near &= (self._zyx[:, a] >= picks[a].min() - r) & (self._zyx[:, a] <= picks[a].max() + r)
        best = np.full(out.shape, np.inf, np.float32)
        for row in np.flatnonzero(near):                # ascending ids: the lower id keeps a voxel equally near
            p = self._zyx[row]
            sel = [np.flatnonzero(np.abs(picks[a] - p[a]) <= r) for a in range(3)]
            if any(len(s) == 0 for s in sel):
                continue
            d = sum(((picks[a][sel[a]] - p[a]) ** 2).reshape([-1 if b == a else 1 for b in range(3)])
                    for a in range(3)).astype(np.float32)
            box = np.ix_(*sel)
            closer = (d <= r * r) & (d < best[box])
            best[box] = np.where(closer, d, best[box])
            out[box] = np.where(closer, self._ids[row], out[box])
        return _squeeze(out, region)


def _counts(values: list[str]) -> str:
    seen: dict[str, int] = {}
    for v in values:
        seen[v] = seen.get(v, 0) + 1
    keys = sorted(seen, key=lambda v: (not v.lstrip("-").isdigit(), int(v) if v.lstrip("-").isdigit() else 0, v))
    return ", ".join(f"{k!r}: {seen[k]} objects" for k in keys[:SHOWN]) + (
        f", and {len(keys) - SHOWN} more values" if len(keys) > SHOWN else "")


def _objects(archive: _Archive, name: str, grid: _Grid, params: dict) -> _Points:
    try:
        root = ET.fromstring(archive.bytes(name))
    except ET.ParseError as e:
        raise ValueError(f"{NAME}: member {name!r} is not well-formed XML ({e})") from e
    objects = [o.attrib for o in root.iter("object")]
    if not objects:
        raise ValueError(f"{NAME}: member {name!r} holds no <object> element (its root is <{root.tag[:60]}>)")
    for key in ("class_label", "x", "y", "z"):
        if any(key not in o for o in objects):
            raise ValueError(f"{NAME}: an <object> of {name!r} has no {key!r}; the first object's attributes "
                             f"are {sorted(objects[0])[:SHOWN]}")
    classes = _counts([o["class_label"].strip() for o in objects])
    offers = f"the class_label values of {name!r} are {classes}"
    tomos = [o.get("tomo_idx", "").strip() for o in objects]
    tomo = params.get("tomo_idx")
    if tomo is None and len(set(tomos)) > 1:
        raise ValueError(f"{NAME}: the objects of {name!r} are of several tomograms; name one with tomo_idx: "
                         f"the tomo_idx values are {_counts(tomos)}")
    if tomo is not None and (isinstance(tomo, bool) or not isinstance(tomo, int) or str(tomo) not in tomos):
        raise ValueError(f"{NAME}: tomo_idx {tomo!r} is not in {name!r}: the tomo_idx values are {_counts(tomos)}")
    wanted = params.get("class_label")
    if wanted is None or isinstance(wanted, bool) or not isinstance(wanted, int):
        raise ValueError(f"{NAME}: a label needs class_label, a whole number: {offers}")
    first, radius = params.get("first_voxel"), params.get("radius", 0)
    ways = {"y_origin": ("first_row", "last_row"), "z_origin": ("first_section", "last_section")}
    if isinstance(first, bool) or first not in (0, 1):
        raise ValueError(f"{NAME}: a label needs first_voxel, 0 or 1 (the coordinate of the volume's first "
                         f"voxel), not {first!r}")
    for key, choices in ways.items():
        if params.get(key) not in choices:
            raise ValueError(f"{NAME}: a label needs {key}, one of {choices}, not {params.get(key)!r}")
    if isinstance(radius, bool) or not isinstance(radius, int) or radius < 0:
        raise ValueError(f"{NAME}: radius is a whole number of voxels >= 0, not {radius!r}")
    rows = [k for k, o in enumerate(objects) if o["class_label"].strip() == str(wanted)
            and (tomo is None or tomos[k] == str(tomo))]
    if not rows:
        raise ValueError(f"{NAME}: no object of {name!r} has class_label {wanted}"
                         + (f" and tomo_idx {tomo}" if tomo is not None else "") + f": {offers}")
    try:
        xyz = np.array([[float(objects[k][a]) for a in "xyz"] for k in rows], np.float64)
    except ValueError as e:
        raise ValueError(f"{NAME}: an object of {name!r} has a coordinate that is not a number ({e})") from None
    if not np.isfinite(xyz).all():
        raise ValueError(f"{NAME}: an object of {name!r} has a coordinate that is not finite")
    zyx = (np.floor(xyz[:, ::-1] + 0.5) - first).astype(np.int64)
    nz, ny, _ = grid.shape
    if params["y_origin"] == "last_row":
        zyx[:, 1] = ny - 1 - zyx[:, 1]
    if params["z_origin"] == "last_section":
        zyx[:, 0] = nz - 1 - zyx[:, 0]
    outside = np.flatnonzero(((zyx < 0) | (zyx >= np.array(grid.shape))).any(axis=1))
    if len(outside):
        k = int(outside[0])
        raise ValueError(f"{NAME}: {len(outside)} of the {len(rows)} objects of class_label {wanted} in {name!r} "
                         f"lie outside the volume zyx {grid.shape} with first_voxel {first}, y_origin "
                         f"{params['y_origin']}, z_origin {params['z_origin']}; the first is object "
                         f"{rows[k] + 1} at x y z = {xyz[k].tolist()}. The list is of another volume, or these "
                         f"params are not its conventions")
    return _Points(grid, zyx, np.array(rows, np.int64) + 1, radius, len(objects))


def open_array(src: Source, io: IO) -> Array:
    params = dict(src.params)
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{NAME}: takes one url, the tar.zst archive itself; the member is named by the param "
                         f"`member` (io reads '::' as a zip member). Got {list(src.urls)}")
    archive = _archive(src.urls[0], io)
    member = params.get("member")
    if not isinstance(member, str) or not member:
        while archive._next():
            pass
        raise ValueError(f"{NAME}: needs member, the full name of an MRC file in the archive. {archive.offers()}")
    name = archive.find(member, "member")
    grid = _grid(archive, name)
    archive.z.mark(archive.files[name][0])
    if not any(key in params for key in LABEL_PARAMS):
        return _Volume(archive, name, grid)
    objl = params.get("objl")
    if objl is None:
        objl = (name[:-4] if name.lower().endswith(".mrc") else name) + "_objl.xml"
    if not isinstance(objl, str):
        raise ValueError(f"{NAME}: objl is the full name of the object list in the archive, not {objl!r}")
    return _objects(archive, archive.find(objl, "object list"), grid, params)
