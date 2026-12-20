"""Grey TIFF volumes (one page per z plane) that are members of a zstd-compressed tar archive (.tar.zst): one
member, named in full, as a zyx array. Pages of any sample type, uncompressed or compressed; a label stored as
floats is presented as integers (`ids`); the voxel size is what the file states (ImageJ, OME, centimetres).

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
import json
import re
import struct
import tarfile
from typing import Any, NamedTuple

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, BudgetExceeded, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-volume-tarzst-member-i1286"
READ = 32 << 20         # compressed bytes asked of the file at a time: io fetches them as four requests at once
BMAX = 1 << 17          # the largest zstd block, compressed or not
BLOCKS = 128            # zstd blocks a piece holds before it ends at the next block that sets its FSE tables
LIMIT = 4096            # blocks a piece may grow to while it waits for such a block
SPAN = 64 << 20         # output bytes between two kept states
MAGIC = b"\x28\xb5\x2f\xfd"
END = b"\x01\x00\x00"   # an empty raw block with the last-block flag
PROBE = 17              # output bytes of a probe block: one literal and a match of 16
HEAD = 8192             # first bytes kept of every file: a TIFF's first directory, a small text
SHOWN = 100             # names an error lists
TEXT = 1500             # characters of a text member an error quotes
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

    def find(self, member: str, limit: int | None) -> str:
        """The file `member` names in full: the walk goes on until it is met, and no further."""
        member = member[2:] if member.startswith("./") else member
        while member not in self.files and self._next(limit):
            pass
        if member not in self.files:
            raise ValueError(f"{NAME}: member {member!r} is not in {self.url}. {self.offers(limit)}")
        return member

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


MAGICS = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")
# a length unit as ImageJ and OME write it -> nanometres (micro sign, Greek mu, ImageJ's escaped form)
NM = {"nm": 1.0, "nanometer": 1.0, "nanometers": 1.0, "um": 1e3, "\u00b5m": 1e3, "\u03bcm": 1e3, "\\u00b5m": 1e3,
      "micron": 1e3, "microns": 1e3, "micrometer": 1e3, "micrometers": 1e3, "mm": 1e6, "cm": 1e7, "m": 1e9,
      "\u00c5": 0.1, "\u00e5": 0.1, "angstrom": 0.1, "angstroms": 0.1}


class _Layout(NamedTuple):
    """What one member says about its planes."""
    shape: tuple[int, int, int]         # planes, rows, columns
    dtype: np.dtype                     # as stored
    offsets: list[int | None]           # per plane: where its rows start in the member, stored one after the other;
    pages: list[Any]                    # None for a page that is decoded whole, whose TiffPage is here
    voxel: dict[str, float] | None


_LAYOUTS: dict[tuple[str, str], tuple[_Archive, _Layout]] = {}


def _ome(description: str) -> dict[str, str]:
    """The attributes of the first Pixels element of an OME-XML description."""
    m = re.search(r"<(?:\w+:)?Pixels\b[^>]*>", description)
    return dict(re.findall(r'(\w+)\s*=\s*"([^"]*)"', m.group(0))) if m else {}


def _stated(description: str, meta: dict[str, Any], ome: dict[str, str], plane: tuple[int, int]) -> tuple[int, str]:
    """What the file's own metadata says its pages are: how many planes a file of one directory holds (ImageJ's
    `images`, the shape tifffile writes for a stack it stores under one directory), and, as text, an axis other
    than z that the pages run along ('' when it names none)."""
    def whole(v: Any) -> int:
        try:
            return max(int(v), 1)
        except (TypeError, ValueError):
            return 1

    if ome:
        c, t = whole(ome.get("SizeC")), whole(ome.get("SizeT"))
        return 1, (f"an OME-TIFF of SizeC={c}, SizeT={t}" if c > 1 or t > 1 else "")
    if meta:
        c, t = whole(meta.get("channels")), whole(meta.get("frames"))
        return whole(meta.get("images")), (f"an ImageJ hyperstack of channels={c}, frames={t}"
                                           if c > 1 or t > 1 else "")
    try:
        said = json.loads(description)
        shape, axes = [int(n) for n in said["shape"]], str(said.get("axes") or "")
    except (ValueError, TypeError, KeyError, AttributeError):
        return 1, ""
    if len(shape) < 2 or tuple(shape[-2:]) != plane:
        return 1, ""
    lead = [(n, axes[i] if len(axes) == len(shape) else "") for i, n in enumerate(shape[:-2]) if n > 1]
    if len(lead) > 1 or (lead and lead[0][1].upper() in ("T", "C", "S")):
        return 1, f"an array of shape {shape}" + (f" and axes {axes}" if axes else "") + ", as its description says,"
    return (lead[0][0] if lead else 1), ""


def _voxel(first: Any, meta: dict[str, Any], ome: dict[str, str]) -> dict[str, float] | None:
    """What the first page states: an OME-TIFF's PhysicalSize of each axis; otherwise y and x from X/YResolution
    in ImageJ's `unit`, or in centimetres (ResolutionUnit 3) for a file without ImageJ's metadata, and z from
    ImageJ's `spacing` in that unit. Pixels per inch are a print resolution and no voxel size. None when the file
    states none."""
    out: dict[str, float] = {}
    try:
        if ome:
            for a in "zyx":
                unit = ome.get(f"PhysicalSize{a.upper()}Unit", "\u00b5m")
                scale, v = NM.get(unit, NM.get(unit.lower())), float(ome.get(f"PhysicalSize{a.upper()}", 0))
                if scale is not None and v > 0:
                    out[a] = v * scale
            return out or None
        unit = meta.get("unit")
        scale = NM.get(unit.strip(), NM.get(unit.strip().lower())) if isinstance(unit, str) else None
        if scale is None and not meta and "ResolutionUnit" in first.tags \
                and int(first.tags["ResolutionUnit"].value) == 3:
            scale = 1e7
        if scale is None:
            return None
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            if tag in first.tags:
                num, den = first.tags[tag].value
                if num > 0 and den > 0:
                    out[a] = scale * den / num
        spacing = meta.get("spacing")
        if isinstance(spacing, (int, float)) and not isinstance(spacing, bool) and spacing > 0:
            out["z"] = float(spacing) * scale
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return out or None


def _layout(archive: _Archive, name: str) -> _Layout:
    """The planes of one member, from its directories: every one is read, and none of its pixels."""
    kept = _LAYOUTS.get((archive.url, name))
    if kept is not None and kept[0] is archive:
        return kept[1]
    f = archive.files[name]
    if f.head[:4] not in MAGICS:
        raise ValueError(f"{NAME}: member {name!r} is not a TIFF (it starts with the bytes {f.head[:8].hex()}); "
                         f"this snippet reads TIFF volumes")
    try:
        tif = tifffile.TiffFile(_Member(archive, name))
        pages: list[Any] = []
        while True:                     # one pass through the member: a directory lies before its page's data
            try:
                pages.append(tif.pages[len(pages)])
            except IndexError:
                break
        first = pages[0]
        meta = dict(tif.imagej_metadata or {})
        description = first.description if isinstance(first.description, str) else ""
        ome = _ome(description) if tif.is_ome else {}
        order = tif.byteorder
    except BudgetExceeded:
        raise
    except (tifffile.TiffFileError, ValueError, IndexError, KeyError, struct.error) as e:
        raise ValueError(f"{NAME}: member {name!r} is not a TIFF that tifffile reads ({e})") from e
    grey = [isinstance(p, tifffile.TiffPage) and p.dtype is not None and p.samplesperpixel == 1
            and len(p.shape) == 2 and np.dtype(p.dtype).kind in "biuf" for p in pages]
    if not grey[0]:
        raise ValueError(f"{NAME}: member {name!r} is a TIFF of {len(pages)} pages, the first of shape "
                         f"{tuple(first.shape)}, {first.samplesperpixel} samples per pixel, {first.dtype}; this "
                         f"snippet reads grey pages, one per z plane")
    for k, p in enumerate(pages):
        if not grey[k] or tuple(p.shape) != tuple(first.shape) or p.dtype != first.dtype:
            raise ValueError(f"{NAME}: member {name!r} is a TIFF of {len(pages)} pages that are not one stack: "
                             f"the first is {tuple(first.shape)} {first.dtype} and page {k} is "
                             f"{tuple(getattr(p, 'shape', ()))} {getattr(p, 'dtype', None)}; this snippet reads "
                             f"pages of one shape and sample type as the z planes of one volume")
    ny, nx = int(first.shape[0]), int(first.shape[1])
    dtype = np.dtype(order + np.dtype(first.dtype).char)
    declared, other = _stated(description, meta, ome, (ny, nx))
    if other:
        raise ValueError(f"{NAME}: member {name!r} is {other} in {len(pages)} pages of {ny} x {nx}; this snippet "
                         f"reads one channel and one time point, a page per z plane")
    size = ny * nx * dtype.itemsize
    offsets: list[int | None] = [
        int(p.dataoffsets[0]) if p.is_contiguous and p.compression == 1 and p.predictor == 1 and p.fillorder == 1
        and int(p.dataoffsets[0]) + size <= f.size else None for p in pages]
    held: list[Any] = [p if o is None else None for o, p in zip(offsets, pages)]
    if len(pages) == 1 and declared > 1:        # a stack under one directory: ImageJ above 4 GB, tifffile's truncate
        start = offsets[0]
        if start is None or start + declared * size > f.size:
            raise ValueError(f"{NAME}: member {name!r} has one directory and says it holds {declared} planes of "
                             f"{ny} x {nx} {dtype}; its {f.size} bytes do not hold them uncompressed one after "
                             f"the other, which is the one way this snippet reads such a file")
        offsets, held = [start + k * size for k in range(declared)], [None] * declared
    layout = _Layout((len(offsets), ny, nx), dtype, offsets, held, _voxel(first, meta, ome))
    _LAYOUTS[(archive.url, name)] = (archive, layout)
    return layout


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


class _Volume:
    """One member as zyx: the rows of an uncompressed plane are read out of the decompressed stream, a compressed
    page is decoded whole."""
    axes = "zyx"
    access = "plane"

    def __init__(self, archive: _Archive, name: str, layout: _Layout, ids: bool):
        self._archive, self._name, self._layout = archive, name, layout
        self.shape = layout.shape
        self._stored = layout.dtype.newbyteorder("=")
        self._ids = ids and self._stored.kind == "f"
        self.dtype = np.dtype(f"i{self._stored.itemsize}") if self._ids else self._stored
        self.voxel_size_nm = layout.voxel
        self._whole: tuple[int, np.ndarray] | None = None       # the last page that was decoded whole

    def _rows(self, k: int, y0: int, y1: int) -> np.ndarray:
        _, ny, nx = self.shape
        offset = self._layout.offsets[k]
        if offset is not None:
            row = nx * self._stored.itemsize
            data = self._archive.bytes(self._name, offset + y0 * row, (y1 - y0) * row)
            return np.frombuffer(data, self._layout.dtype).reshape(y1 - y0, nx)
        if self._whole is None or self._whole[0] != k:
            try:
                plane = self._layout.pages[k].asarray(maxworkers=1)
            except (BudgetExceeded, MemoryError):
                raise
            except Exception as e:
                raise ValueError(f"{NAME}: page {k} of member {self._name!r} does not decode "
                                 f"({type(e).__name__}: {e})") from e
            self._whole = (k, np.asarray(plane).reshape(ny, nx))
        return self._whole[1][y0:y1]

    def read(self, region: dict[str, Index]) -> np.ndarray:
        zs, ys, xs = _picks(region, self.axes, self.shape)
        out = np.zeros((len(zs), len(ys), len(xs)), self._stored)
        if out.size:
            y0, y1 = int(ys.min()), int(ys.max()) + 1
            for i in np.argsort(zs, kind="stable"):             # in stream order, whatever order was asked for
                out[i] = self._rows(int(zs[i]), y0, y1)[np.ix_(ys - y0, xs)]
        if self._ids:
            limit = 2.0 ** (8 * self._stored.itemsize - 1)
            ok = np.isfinite(out) & (np.abs(out) < limit)
            ok[ok] = out[ok] == np.rint(out[ok])
            if not ok.all():
                raise ValueError(f"{NAME}: ids is set, and member {self._name!r} ({self._stored}) holds "
                                 f"{out[~ok].flat[0]!r}, which is no whole number that {self.dtype} holds; ids "
                                 f"is for label ids stored as floats, and no value is rounded")
            out = out.astype(self.dtype)
        return out[tuple(slice(None) if isinstance(region.get(a, slice(None)), slice) else 0 for a in self.axes)]


def open_array(src: Source, io: IO) -> Array:
    params = dict(src.params)
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{NAME}: takes one url, the tar.zst archive itself; the member is named by the param "
                         f"`member` (io reads '::' as a zip member). Got {list(src.urls)}")
    member, mib, ids = params.get("member"), params.get("limit_mib"), params.get("ids", False)
    if mib is not None and (isinstance(mib, bool) or not isinstance(mib, int) or mib < 1):
        raise ValueError(f"{NAME}: limit_mib is a whole number of 1 or more, not {mib!r}")
    if not isinstance(ids, bool):
        raise ValueError(f"{NAME}: ids is true or false, not {ids!r}")
    limit = None if mib is None else mib << 20
    archive = _archive(src.urls[0], io)
    if not isinstance(member, str) or not member:
        while archive._next(limit):
            pass
        raise ValueError(f"{NAME}: needs member, the full name of one TIFF volume in the archive. "
                         f"{archive.offers(limit)}")
    name = archive.find(member, limit)
    return _Volume(archive, name, _layout(archive, name), ids)
