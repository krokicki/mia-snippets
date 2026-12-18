"""TIFF slices and NumPy (.npy) masks that are members of a zstd-compressed tar archive (.tar.zst): one member as
a yx plane, or the members a glob matches as one zyx stack in the order of their names.

A tar.zst has no index: a member is reached by decompressing the archive from its first byte. The compressed bytes
come through `io.open` (range requests, cached, counted against the job's cap), READ bytes at a time, and the
decompressed stream is never held: it is produced one piece of about BLOCKS zstd blocks at a time.

The harness environment has no streaming zstd decoder, only `imagecodecs.zstd_decode`, which decodes a complete
frame. `_Zstd` therefore cuts the frame into pieces itself. A zstd block depends on four things that earlier
blocks left behind: the last window of output, three repeat offsets, the Huffman table of the literals and the
three FSE tables of the sequences. Each piece is decoded as a frame of its own, made of
  - filler, then a block written here that holds only the literals section of the block that last set the Huffman
    table and no sequences: it sets that table and depends on nothing;
  - three one-sequence blocks written here that set the repeat offsets;
  - the true window, as raw blocks;
  - the piece's own blocks, byte for byte;
  - a known pattern as raw blocks and three one-sequence blocks that each copy from one repeat offset: where in
    the pattern the copy came from says what the offset is after the piece.
The FSE tables are not set up: a piece starts only at a block that sets all three itself, and grows until the next
such block (a stream that goes LIMIT blocks without one is refused). No earlier block is decoded again out of its
place: the sequences of such a block meet repeat offsets they were not written for, and one that is 0 there is an
error of the decoder. The state between two pieces (`_State`) is kept every SPAN of output, so a plane is read
again from the state before it and not from the archive's start. The frame's checksum is not verified. The arrays
of one job share the archive: it is walked once, as far as the furthest member wanted."""
import bisect
import io as stdio
import re
import struct
import tarfile
from fnmatch import fnmatchcase
from typing import Any, NamedTuple

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, BudgetExceeded, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-npy-tarzst-member-i668"
READ = 32 << 20         # compressed bytes asked of the file at a time: io fetches them as four requests at once
BMAX = 1 << 17          # the largest zstd block, compressed or not
BLOCKS = 128            # zstd blocks a piece holds before it ends at the next block that sets its FSE tables
LIMIT = 4096            # blocks a piece may grow to while it waits for such a block
SPAN = 64 << 20         # output bytes between two kept states
MAGIC = b"\x28\xb5\x2f\xfd"
END = b"\x01\x00\x00"   # an empty raw block with the last-block flag
PROBE = 17              # output bytes of a probe block: one literal and a match of 16
HEAD = 8192             # first bytes kept of every file: a TIFF's directory or an .npy header, a small text
SHOWN = 100             # names an error lists
TEXT = 1500             # characters of a text member an error quotes
GLOB_CHARS = "*?["
Index = int | slice


class _State(NamedTuple):
    """Where the decoder stands between two blocks."""
    cpos: int                       # compressed offset of the next block header, or of the next frame
    opos: int                       # output offset
    frame: tuple[int, int, int] | None   # window size, window descriptor byte, has a checksum; None between frames
    fout: int                       # output of this frame so far
    reps: tuple[int, int, int]      # the repeat offsets
    huf: bytes | None               # the literals section that last set the Huffman table
    window: bytes                   # the last min(window size, fout) bytes of output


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


def _literals(c: bytes) -> tuple[int, int, int]:
    """Of a compressed block's content: the kind of its literals section (0 raw, 1 RLE, 2 Huffman with a tree,
    3 Huffman with the tree before), the section's length and the number of literals it holds."""
    kind, fmt = c[0] & 3, c[0] >> 2 & 3
    if kind < 2:
        h = 1 if not fmt & 1 else fmt // 2 + 2
        size = c[0] >> 3 if h == 1 else int.from_bytes(c[:h], "little") >> 4
        return kind, h + (size if kind == 0 else 1), size
    h, bits = (3, 3, 4, 5)[fmt], (10, 10, 14, 18)[fmt]
    v = int.from_bytes(c[:h], "little")
    return kind, h + (v >> (4 + bits) & ((1 << bits) - 1)), v >> 4 & ((1 << bits) - 1)


class _Zstd:
    """The decompressed bytes of a zstd file (one frame or several, skippable frames passed over) as a seekable
    read-only file, over a seekable file `raw` of the compressed bytes. See the module's text for how."""

    def __init__(self, raw: Any, what: str):
        self._raw, self._what = raw, what
        self._cbuf, self._cbase = b"", 0
        start = _State(0, 0, None, 0, (1, 4, 8), None, b"")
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

    def _decode(self, frame: bytes, bound: int) -> bytes:
        try:
            return imagecodecs.zstd_decode(frame, out=bound)
        except MemoryError:
            raise
        except Exception as e:
            raise ValueError(f"{NAME}: {self._what}: the zstd stream does not decode near compressed offset "
                             f"{self.compressed} ({type(e).__name__}: {e}); the file is damaged or this snippet's "
                             f"decoder is wrong for it") from e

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
        """Decode the next piece from `s`: the state after it and its output."""
        cpos = s.cpos
        if s.frame is None:
            at = self._frame(cpos)
            if at is None:
                return None
            s = _State(at[1], s.opos, at[0], 0, (1, 4, 8), None, b"")
            cpos = at[1]
        assert s.frame is not None
        window, descriptor, checksum = s.frame
        bmax = min(BMAX, 1 << (10 + (descriptor >> 3)))
        blocks: list[bytes] = []
        huf, bound, last = s.huf, 0, 0
        while not last:
            head = self._get(cpos, 3)
            v = int.from_bytes(head, "little")
            kind, size = v >> 1 & 3, v >> 3
            stored = 1 if kind == 1 else size
            if len(head) < 3 or kind == 3 or size > BMAX:
                raise self._bad("a block header that is cut short or of no known type", cpos)
            body = self._get(cpos + 3, stored)
            if len(body) < stored:
                raise self._bad("the file ends inside a block", cpos)
            sets = None
            if kind == 2:
                try:
                    lit, p, _ = _literals(body)
                    q = p + (0 if not body[p] else 1 if body[p] < 128 else 2 if body[p] < 255 else 3)
                    # a block with sequences that names a mode other than `repeat` for each of its three tables
                    whole = bool(body[p]) and all(body[q] >> shift & 3 != 3 for shift in (6, 4, 2))
                except IndexError:
                    raise self._bad("a compressed block that is cut short", cpos) from None
                if whole and len(blocks) >= BLOCKS:
                    break               # the next piece starts here, with FSE tables of its own
                sets = body[:p] if lit == 2 else None
            if len(blocks) >= LIMIT:
                raise self._bad(f"{LIMIT} blocks in a row of which none sets all three of its FSE tables itself, "
                                f"which this snippet's decoder cannot cut", cpos)
            huf = sets if sets is not None else huf
            last = v & 1
            bound += BMAX if kind == 2 else size
            blocks.append((v & ~1).to_bytes(3, "little") + body)
            cpos += 3 + stored
        self.compressed = max(self.compressed, cpos)
        head = MAGIC + bytes((0, descriptor))
        skip, setup = 0, b""
        if s.fout:
            fill = max(len(s.window), max(s.reps), 64)      # every offset written here stays inside the filler
            table = b"" if s.huf is None else ((len(s.huf) + 1) << 3 | 4).to_bytes(3, "little") + s.huf + b"\0"
            skip = fill + (_literals(s.huf)[2] if s.huf is not None else 0) + 12 + len(s.window)
            setup = (_pieces(b"", fill, bmax, rle=True) + table
                     + b"".join(_seq_block(0, r + 3, 0) for r in reversed(s.reps))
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
        if last:
            return _State(cpos + 4 * checksum, s.opos + len(new), None, 0, (1, 4, 8), None, b""), new
        kept = new[-window:] if len(new) >= window else (s.window + new)[-window:]
        return _State(cpos, s.opos + len(new), s.frame, s.fout + len(new), (reps[0], reps[1], reps[2]), huf,
                      kept), new


class _File(NamedTuple):
    offset: int                     # of its data in the decompressed tar
    size: int
    head: bytes                     # its first HEAD bytes


def _natural(name: str) -> tuple[tuple[int, int | str], ...]:
    """A name as a sort key in which a run of digits counts as a number (slice_2 before slice_10)."""
    return tuple((0, int(t)) if t.isdigit() else (1, t) for t in re.split(r"(\d+)", name) if t)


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
        self.files: dict[str, _File] = {}
        self.done = False

    def _next(self, limit: int | None) -> bool:
        """Read one more member's header; False at the archive's end, or once `limit` compressed bytes were
        decoded."""
        if self.done or (limit is not None and self.z.compressed >= limit):
            return False
        try:
            if self.tar is None:
                self.tar = tarfile.open(fileobj=self.z, mode="r:")      # type: ignore[call-overload]
            info = self.tar.next()
            if info is not None and info.isreg():
                self.z.seek(info.offset_data)
                name = info.name[2:] if info.name.startswith("./") else info.name
                self.files[name] = _File(info.offset_data, info.size, self.z.read(min(info.size, HEAD)))
        except BudgetExceeded as e:
            raise BudgetExceeded(f"{e}. {self.offers(limit)}") from e
        except tarfile.TarError as e:
            raise ValueError(f"{NAME}: {self.url} does not decompress to a tar archive ({e})") from e
        self.done = info is None
        return not self.done

    def find(self, member: str, count: int | None, limit: int | None) -> list[str]:
        """The files `member` names: one for a full name, those a glob matches in the order of their names."""
        member = member[2:] if member.startswith("./") else member
        if not any(ch in member for ch in GLOB_CHARS):
            while member not in self.files and self._next(limit):
                pass
            if member in self.files:
                return [member]
            raise ValueError(f"{NAME}: member {member!r} is not in {self.url}. {self.offers(limit)}")

        def hits() -> list[str]:
            return [n for n in self.files if fnmatchcase(n, member) and not n.rsplit("/", 1)[-1].startswith("._")]

        while (count is None or len(hits()) < count) and self._next(limit):
            pass
        found = sorted(hits(), key=_natural)
        if not found or (count is not None and len(found) != count):
            raise ValueError(f"{NAME}: the glob {member!r} matches {len(found)} files of {self.url}"
                             + (f", not the {count} that count states" if count is not None else "")
                             + f". {self.offers(limit)}")
        return found

    def offers(self, limit: int | None) -> str:
        """What the archive holds, as far as it was walked: its folders, its files and what a small text says."""
        names = sorted(self.files, key=_natural)
        folders: dict[str, list[str]] = {}
        for n in names:
            folders.setdefault(n.rsplit("/", 1)[0] + "/" if "/" in n else "", []).append(n)
        parts = []
        for folder, inside in folders.items():
            ext: dict[str, int] = {}
            for n in inside:
                tail = n.rsplit("/", 1)[-1]
                key = "." + tail.rsplit(".", 1)[-1] if "." in tail else "(no extension)"
                ext[key] = ext.get(key, 0) + 1
            sizes = sorted({self.files[n].size for n in inside})
            size = f"{sizes[0]} B each" if len(sizes) == 1 else f"{sizes[0]} to {sizes[-1]} B"
            parts.append(f"{folder!r} ({len(inside)} files: {', '.join(f'{v} {k}' for k, v in ext.items())}; "
                         f"{size})")
        shown = ", ".join(f"{n} ({self.files[n].size} B)" for n in names[:SHOWN])
        more = f", and {len(names) - SHOWN} more" if len(names) > SHOWN else ""
        if self.done:
            text = f"The archive holds {len(names)} files"
        else:
            why = ("which is where limit_mib stops the walk" if limit is not None and self.z.compressed >= limit
                   else "not to its end")
            text = (f"The archive was walked for {self.z.compressed} compressed bytes, {why} (a tar.zst is read "
                    f"from its first byte, in the order the files were stored); it holds, so far, {len(names)} "
                    f"files")
        text += f" in the folders {'; '.join(parts)}. The files, by name: {shown}{more}" if names else ""
        for n in names:
            f = self.files[n]
            if n.rsplit("/", 1)[-1].lower().rsplit(".", 1)[-1] in ("md", "txt") and f.size <= HEAD:
                said = " ".join(f.head.decode("utf-8", "replace").split())
                text += f". {n} says: {said[:TEXT]}" + (" ... (cut)" if len(said) > TEXT else "")
                break
        return text

    def bytes(self, name: str, start: int = 0, size: int | None = None) -> bytes:
        f = self.files[name]
        n = f.size - start if size is None else size
        if start + n <= len(f.head):
            return f.head[start:start + n]
        self.z.seek(f.offset + start)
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


class _Member(stdio.RawIOBase):
    """One file of the archive as a seekable file, for tifffile."""

    def __init__(self, archive: _Archive, name: str):
        self._archive, self._name, self._size, self._pos = archive, name, archive.files[name].size, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        self._pos = max(pos + (0, self._pos, self._size)[whence], 0)
        return self._pos

    def readinto(self, b: Any) -> int:
        n = min(len(b), self._size - self._pos)
        if n <= 0:
            return 0
        b[:n] = self._archive.bytes(self._name, self._pos, n)
        self._pos += n
        return n


class _Plane(NamedTuple):
    """What one member says about its pixels."""
    shape: tuple[int, int]          # rows, columns
    dtype: np.dtype                 # as stored
    offset: int | None              # of the first row in the member, rows stored one after the other; None for a
    what: str                       # TIFF whose strips are compressed or apart, which is decoded whole


def _plane(archive: _Archive, name: str) -> _Plane:
    f = archive.files[name]
    if f.head[:6] == b"\x93NUMPY":
        src = stdio.BytesIO(f.head)
        try:
            version = np.lib.format.read_magic(src)
            if version not in ((1, 0), (2, 0)):
                raise ValueError(f"an .npy file of version {version}, not 1.0 or 2.0")
            shape, fortran, dtype = (np.lib.format.read_array_header_1_0(src) if version == (1, 0)
                                     else np.lib.format.read_array_header_2_0(src))
        except Exception as e:
            raise ValueError(f"{NAME}: member {name!r} has no .npy header this snippet reads ({e})") from e
        if dtype.hasobject or dtype.fields is not None or dtype.kind not in "biuf":
            raise ValueError(f"{NAME}: member {name!r} is an .npy array of dtype {dtype}; this snippet reads "
                             f"booleans, integers and floats")
        if len(shape) != 2 or fortran or src.tell() + shape[0] * shape[1] * dtype.itemsize > f.size:
            raise ValueError(f"{NAME}: member {name!r} is an .npy array of shape {shape}"
                             f"{', in Fortran order' if fortran else ''} in {f.size} bytes; this snippet reads a "
                             f"2D array (rows, columns) stored in C order and whole")
        return _Plane((int(shape[0]), int(shape[1])), dtype, src.tell(), "npy")
    if f.head[:4] not in (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+"):
        raise ValueError(f"{NAME}: member {name!r} is neither a TIFF nor an .npy file (it starts with the bytes "
                         f"{f.head[:8].hex()}); this snippet reads those two")
    try:
        with tifffile.TiffFile(_Member(archive, name)) as tif:
            pages = len(tif.pages)
            page = tif.pages[0]
            shape, dtype, samples = tuple(page.shape), np.dtype(tif.byteorder + page.dtype.char), page.samplesperpixel
            plain = page.is_contiguous and page.compression == 1 and page.predictor == 1 and page.fillorder == 1
            offset = int(page.dataoffsets[0]) if plain else None
    except (tifffile.TiffFileError, ValueError, IndexError, KeyError, struct.error) as e:
        raise ValueError(f"{NAME}: member {name!r} is not a TIFF that tifffile reads ({e})") from e
    if pages != 1 or samples != 1 or len(shape) != 2 or dtype.kind not in "biuf":
        raise ValueError(f"{NAME}: member {name!r} is a TIFF of {pages} pages, the first of shape {shape}, "
                         f"{samples} samples per pixel, {dtype}; this snippet reads one grey page per file")
    return _Plane((int(shape[0]), int(shape[1])), dtype, offset, "tiff")



def _picks(region: dict[str, Index], axes: str, shape: tuple[int, ...]) -> list[np.ndarray]:
    """The indices a region asks for on each axis, each as an array (one index for an int)."""
    picks = []
    for axis, n in zip(axes, shape):
        r = region.get(axis, slice(None))
        if isinstance(r, slice):
            picks.append(np.arange(n)[r])
        else:
            k = int(r) + (n if int(r) < 0 else 0)
            if not 0 <= k < n:
                raise IndexError(f"{NAME}: {axis} = {r} is outside 0 .. {n - 1}")
            picks.append(np.array([k]))
    return picks


class _Planes:
    """One member as yx, or several as zyx: a plane's rows are read out of the decompressed stream."""
    access = "plane"
    voxel_size_nm = None            # neither file states one: see the README

    def __init__(self, archive: _Archive, names: list[str], planes: list[_Plane], stack: bool):
        self._archive, self._names, self._planes = archive, names, planes
        self.axes = "zyx" if stack else "yx"
        self.shape = ((len(names),) if stack else ()) + planes[0].shape
        self.dtype = planes[0].dtype.newbyteorder("=")
        self._whole: tuple[str, np.ndarray] | None = None       # the last TIFF that was decoded whole

    def _rows(self, k: int, y0: int, y1: int) -> np.ndarray:
        name, plane = self._names[k], self._planes[k]
        ny, nx = plane.shape
        if plane.offset is not None:
            row = nx * plane.dtype.itemsize
            data = self._archive.bytes(name, plane.offset + y0 * row, (y1 - y0) * row)
            return np.frombuffer(data, plane.dtype).reshape(y1 - y0, nx)
        if self._whole is None or self._whole[0] != name:
            with tifffile.TiffFile(stdio.BytesIO(self._archive.bytes(name))) as tif:
                self._whole = (name, tif.pages[0].asarray().reshape(ny, nx))
        return self._whole[1][y0:y1]

    def read(self, region: dict[str, Index]) -> np.ndarray:
        picks = _picks(region, self.axes, self.shape)
        zs = picks[0] if self.axes == "zyx" else np.array([0])
        ys, xs = picks[-2], picks[-1]
        out = np.zeros((len(zs), len(ys), len(xs)), self.dtype)
        if out.size:
            y0, y1 = int(ys.min()), int(ys.max()) + 1
            offsets = [self._archive.files[self._names[int(k)]].offset for k in zs]
            for i in np.argsort(offsets, kind="stable"):        # in stream order, whatever order was asked for
                out[i] = self._rows(int(zs[i]), y0, y1)[np.ix_(ys - y0, xs)]
        if self.axes == "yx":
            out = out[0]
        return out[tuple(slice(None) if isinstance(region.get(a, slice(None)), slice) else 0 for a in self.axes)]


def open_array(src: Source, io: IO) -> Array:
    params = dict(src.params)
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{NAME}: takes one url, the tar.zst archive itself; the members are named by the param "
                         f"`member` (io reads '::' as a zip member). Got {list(src.urls)}")
    member, count, mib = params.get("member"), params.get("count"), params.get("limit_mib")
    for key, value in (("count", count), ("limit_mib", mib)):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 1):
            raise ValueError(f"{NAME}: {key} is a whole number of 1 or more, not {value!r}")
    limit = None if mib is None else mib << 20
    archive = _archive(src.urls[0], io)
    if not isinstance(member, str) or not member:
        while archive._next(limit):
            pass
        raise ValueError(f"{NAME}: needs member, the full name of a TIFF or .npy file in the archive or a glob "
                         f"over the names. {archive.offers(limit)}")
    stack = any(ch in member for ch in GLOB_CHARS)
    if count is not None and not stack:
        raise ValueError(f"{NAME}: count goes with a glob; member {member!r} is one file's name")
    names = archive.find(member, count, limit)
    planes = [_plane(archive, n) for n in names]
    for n, p in zip(names, planes):
        if (p.shape, p.dtype) != (planes[0].shape, planes[0].dtype):
            raise ValueError(f"{NAME}: the files {member!r} matches are not one stack: {names[0]!r} is "
                             f"{planes[0].shape} {planes[0].dtype} and {n!r} is {p.shape} {p.dtype}")
    return _Planes(archive, names, planes, stack)
