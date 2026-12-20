"""A set of independent grey z stacks, one multi-page TIFF per stack, that are members of a zip (deflated or
stored) and differ in depth, height and width, chosen by `<zip url>::<glob>` and presented as ONE zyx array,
without staging any member.

An array has one shape, so the stacks follow each other along z in the order of their names, each with its own
planes, on a canvas as high and as wide as the largest of them: a stack's voxels unchanged at the canvas origin,
0 beyond its height and width. `partner` names the sibling folder that holds a file of the same name for every
stack (images/ and masks/): the stacks are then ordered by file name and each takes its depth from the pair, so a
raw and its label bound over the two folders hold the same stacks at the same planes by construction.

The open reads the zip's directory and the head of each member: the first IFD gives the page size, dtype and
compression, and the first page's description the page count (ImageJ `images=N`, tifffile `{"shape": [Z, Y, X]}`);
a member that states none takes its partner's, or its entry of `params.shapes`, which pins the whole layout and
leaves the open one member to read. A deflated member has no index, so it is inflated from the zip in order, only
as far as the planes asked for, with a resumable mark every 4 MiB; an uncompressed stack whose planes are one
run (ImageJ and tifffile write them so, the other IFDs after the pixels) is read by byte offset, any other file
by following its IFD chain as far as the page asked for.
"""
import json
import struct
import threading
import zlib
from bisect import bisect_right
from collections import OrderedDict
from dataclasses import dataclass
from operator import index
from typing import Any, BinaryIO
from zipfile import ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "tiff-zstacks-zip-glob-canvas-i1513"
CELL = 4 << 20          # inflated bytes between two marks, at least
MARKS = 1024            # marks one member may have, about (each is an inflater: its 32 KiB window and state)
KEPT = 32 << 20         # inflated cells kept per open member, in bytes: a libtiff page's strips lie before its IFD
STEP = 1 << 14          # the front of a member is inflated in steps of this many bytes
FEED = 1 << 16          # compressed bytes handed to the inflater at a time
BLOCK = 1 << 20         # the least asked of the zip at once: io reads in blocks of this size anyway
BATCH = 32 << 20        # the most asked of the zip at once: io gets it as 4 requests side by side
HEAD = 1 << 16          # bytes of a member taken for its first IFD and that IFD's values
FIRST_MAX = 64 << 20    # stored bytes that reaching a member's first IFD may cost before it is refused
DECODED = 32 << 20      # decoded strips kept per open member, in bytes
PAGES = 1024            # parsed pages kept per open member
OPEN = 4                # members kept open (their marks, cells and pages)
ENTRIES = 4096          # tags an IFD may have before it is taken for something else
TEXT_MAX = 1 << 16      # bytes of the longest description parsed
SHOWN = 8               # how many names an error quotes
TIF = (".tif", ".tiff")

INTS = {1: "u1", 3: "u2", 4: "u4", 16: "u8", 6: "i1", 8: "i2", 9: "i4", 17: "i8", 13: "u4", 18: "u8"}  # TIFF type
COMPRESSIONS = {1: "none", 5: "LZW", 8: "Deflate", 32946: "Deflate", 32773: "PackBits"}
KINDS = {1: "u", 2: "i", 3: "f"}        # SampleFormat -> numpy kind
WANTED = {256, 257, 258, 259, 262, 266, 270, 273, 277, 278, 279, 317, 322, 324, 339}


class _Bytes:
    """The bytes of one zip member by offset. A stored member is read by range. A Deflate member is inflated in
    order: cells of `cell` bytes, a mark (the place in the zip and a copy of the inflater) at the start of each
    cell that inflating has reached, the last cells kept, and the cell at the front inflated only as far as it
    was asked for."""

    def __init__(self, fh: BinaryIO, info: ZipInfo, name: str):
        if info.flag_bits & 1:
            raise ValueError(f"{name}: the member is encrypted")
        if info.compress_type not in (0, 8):
            raise ValueError(f"{name}: the member's zip compression method is {info.compress_type}; {NAME} "
                             "inflates Deflate (8) and reads stored members (0)")
        fh.seek(info.header_offset)
        head = fh.read(30)
        if len(head) != 30 or head[:4] != b"PK\x03\x04":
            raise ValueError(f"{name}: no local file header at byte {info.header_offset} of the zip")
        named, extra = struct.unpack("<2H", head[26:30])
        self._fh, self._name = fh, name
        self.start = info.header_offset + 30 + named + extra        # where the member's bytes start in the zip
        self.size, self.stored, self._deflated = info.file_size, info.compress_size, info.compress_type == 8
        self.cell = max(CELL, -(-self.size // MARKS))
        self._marks: list[tuple[int, Any]] = [(0, zlib.decompressobj(-15))]   # (compressed offset, inflater)
        self._cells: OrderedDict[int, bytes] = OrderedDict()
        self._front: tuple[int, Any, int] | None = (0, zlib.decompressobj(-15), 0)   # cell, inflater, compressed
        self._tip = bytearray()             # what the front cell holds so far
        self._buf, self._at = b"", 0        # compressed bytes read ahead, and where in the member they start
        self._horizon = 0.0                 # the inflated offset the caller expects to read up to

    def expect(self, upto: float) -> None:
        """Say how far the next reads will go, so that the zip is asked for that much at once (io sends a long
        read as several requests side by side)."""
        self._horizon = min(float(upto), float(self.size))

    def cost(self, start: float, end: float) -> float:
        """About the stored bytes that lie between two offsets of the member."""
        return (end - start) * self.stored / max(self.size, 1) if self._deflated else end - start

    def _input(self, pos: int, at: int) -> bytes:
        """Compressed bytes from `pos` on (up to FEED of them), `at` being the inflated offset reached."""
        if not self._at <= pos < self._at + len(self._buf):
            ahead = int(self.cost(at, self._horizon)) + FEED
            n = min(max(ahead, BLOCK - (self.start + pos) % BLOCK), BATCH, self.stored - pos)
            self._fh.seek(self.start + pos)
            self._buf, self._at = self._fh.read(n), pos
        return self._buf[pos - self._at:pos - self._at + FEED]

    def _feed(self, inflater: Any, pos: int, at: int, want: int) -> tuple[bytes, int]:
        """Up to `want` more bytes from `inflater`, whose next compressed byte is `pos` (inflated offset `at`),
        and the compressed offset after them."""
        data = self._input(pos, at)
        if not data or inflater.eof:
            raise ValueError(f"{self._name}: the member's Deflate stream ends at byte {at} of the {self.size} its "
                             "zip entry gives")
        part = inflater.decompress(data, want)
        return part, pos + len(data) - len(inflater.unconsumed_tail)

    def _keep(self, i: int, data: bytes) -> bytes:
        self._cells[i] = data
        while len(self._cells) > max(2, KEPT // self.cell):
            self._cells.popitem(last=False)
        return data

    def _extend(self, need: int) -> None:
        """Inflate at the front until its cell holds `need` bytes (in steps of STEP) or is whole; a whole cell is
        kept, and the mark of the next one made."""
        m, inflater, pos = self._front
        full = min(self.cell, self.size - m * self.cell)
        goal = min(full, -(-need // STEP) * STEP)
        while len(self._tip) < goal:
            part, pos = self._feed(inflater, pos, m * self.cell + len(self._tip), goal - len(self._tip))
            self._tip += part
        self._front = (m, inflater, pos)
        if len(self._tip) == full:
            self._keep(m, bytes(self._tip))
            self._tip = bytearray()
            self._front = None
            if (m + 1) * self.cell < self.size:
                self._marks.append((pos, inflater.copy()))
                self._front = (m + 1, inflater, pos)

    def _cell(self, i: int, need: int) -> bytes | bytearray:
        """Cell i of the inflated member, at least its first `need` bytes."""
        if i in self._cells:
            self._cells.move_to_end(i)
            return self._cells[i]
        while self._front is not None and self._front[0] <= i:
            m = self._front[0]
            self._extend(need if m == i else self.cell)
            if m == i:
                return self._cells[i] if i in self._cells else self._tip
        pos, inflater = self._marks[i]              # behind the front: the whole cell again, from its mark
        inflater = inflater.copy()
        want = min(self.cell, self.size - i * self.cell)
        parts, got = [], 0
        while got < want:
            part, pos = self._feed(inflater, pos, i * self.cell + got, want - got)
            parts.append(part)
            got += len(part)
        return self._keep(i, b"".join(parts))

    def read(self, offset: int, n: int) -> bytes:
        end = min(offset + n, self.size)
        if end <= offset or offset < 0:
            return b""
        if not self._deflated:
            self._fh.seek(self.start + offset)
            return self._fh.read(end - offset)
        parts = []
        for i in range(offset // self.cell, (end - 1) // self.cell + 1):
            lo, hi = max(offset - i * self.cell, 0), min(end - i * self.cell, self.cell)
            parts.append(bytes(self._cell(i, hi)[lo:hi]))
        return parts[0] if len(parts) == 1 else b"".join(parts)


@dataclass
class _Page:
    width: int
    height: int
    dtype: np.dtype             # in the file's byte order
    compression: int
    predictor: int
    rows: int                   # rows per strip
    offsets: np.ndarray
    counts: np.ndarray

    def kind(self) -> tuple[int, int, str]:
        return self.width, self.height, self.dtype.newbyteorder("=").name


def _first_ifd(src: _Bytes, name: str) -> tuple[str, bool, int]:
    """Byte order, whether the file is a BigTIFF, and where its first IFD is."""
    head = src.read(0, 16)
    order = {b"II": "<", b"MM": ">"}.get(head[:2])
    magic = struct.unpack(f"{order}H", head[2:4])[0] if order and len(head) >= 8 else 0
    if magic == 42:
        big, first = False, struct.unpack(f"{order}I", head[4:8])[0]
    elif magic == 43 and len(head) == 16:
        big, first = True, struct.unpack(f"{order}Q", head[8:16])[0]
    else:
        raise ValueError(f"{name}: not a TIFF, its first bytes are {head[:8]!r}")
    if not 8 <= first < src.size:
        raise ValueError(f"{name}: the TIFF header gives its first IFD at byte {first} of a file of {src.size}")
    if src.cost(0, first) > FIRST_MAX:
        raise ValueError(
            f"{name}: the first IFD lies at byte {first} of the file's {src.size}: this file keeps its IFDs after "
            f"its pixels (or its first page alone is that large), so even its shape takes about "
            f"{int(src.cost(0, first))} of the member's {src.stored} stored bytes. {NAME} is for files whose first "
            "IFD lies at the start or behind the first page; a reader that stages the member whole reads this one")
    return order, big, first


class _Tiff:
    """One member: its first page, the number of pages its description states, and its planes, either by byte
    offset (an uncompressed run) or by following the IFD chain as far as reads have gone."""

    def __init__(self, src: _Bytes, name: str):
        self._src, self.name = src, name
        self._order, big, first = _first_ifd(src, name)
        self._count, self._entry, self._offset = ("Q", 20, "Q") if big else ("H", 12, "I")
        self._ifds = [first]            # where the IFD of each page found so far is
        self._seen = {first}
        self.ended = False              # the chain's end was met: len(_ifds) is the page count
        self._pages: OrderedDict[int, _Page] = OrderedDict()
        self._strips: OrderedDict[tuple[int, int], np.ndarray] = OrderedDict()
        self._text = ""
        self.depth: int | None = None   # the planes this member has in the array, set by the array
        self.first = self._parse(0)
        self.said = _stated(self._text, self.first, name)
        if self.said is None and self.ended:
            self.said = 1               # the first IFD names no next one
        self.run = self._run()

    def _int(self, at: int, code: str) -> int:
        data = self._src.read(at, struct.calcsize(code))
        if len(data) != struct.calcsize(code):
            raise ValueError(f"{self.name}: the file ends inside the IFD at byte {at}")
        return struct.unpack(self._order + code, data)[0]

    def _values(self, tag: int, kind: int, n: int, field: bytes) -> np.ndarray | bytes | None:
        """The values of one IFD entry, `field` being its value field: whole numbers, or a text's bytes."""
        if kind == 2:
            dtype = np.dtype("S1")
            if tag != 270 or n > TEXT_MAX:
                return None
        elif kind in INTS and tag != 270:
            dtype = np.dtype(self._order + INTS[kind])
        else:
            if tag == 270:
                return None
            raise ValueError(f"{self.name}: tag {tag} has TIFF type {kind}, not an integer type")
        if n > 1 << 24:
            raise ValueError(f"{self.name}: tag {tag} has {n} values")
        size = n * dtype.itemsize
        if size > len(field):
            at = struct.unpack(self._order + self._offset, field)[0]
            self._src.expect(at + size)
            field = self._src.read(at, size)
            if len(field) != size:
                raise ValueError(f"{self.name}: the file ends inside the values of tag {tag}")
        return field[:size] if kind == 2 else np.frombuffer(field[:size], dtype).astype(np.int64)

    def _parse(self, k: int) -> _Page:
        """Page k from its IFD, which also gives where the next IFD is."""
        at = self._ifds[k]
        head, ptr = struct.calcsize(self._count), struct.calcsize(self._offset)
        n = self._int(at, self._count)
        if not 0 < n <= ENTRIES:
            raise ValueError(f"{self.name}: {n} tags in the IFD at byte {at}: not an IFD")
        body = self._src.read(at + head, n * self._entry + ptr)
        if len(body) != n * self._entry + ptr:
            raise ValueError(f"{self.name}: the file ends inside the IFD of page {k}")
        tags: dict[int, Any] = {}
        for i in range(n):
            entry = body[i * self._entry:(i + 1) * self._entry]
            tag, kind = struct.unpack(f"{self._order}HH", entry[:4])
            count = struct.unpack(self._order + self._offset, entry[4:4 + ptr])[0]
            if tag in WANTED and count and (tag != 270 or k == 0):
                value = self._values(tag, kind, count, entry[4 + ptr:])
                if value is not None:
                    tags[tag] = value
        nxt = struct.unpack(self._order + self._offset, body[n * self._entry:])[0]
        if k == 0 and 270 in tags:
            self._text = tags[270].split(b"\0", 1)[0].decode("latin-1")

        def one(tag: int, default: int | None = None) -> int:
            if tag not in tags and default is None:
                raise ValueError(f"{self.name}: page {k} has no tag {tag}")
            return int(tags[tag][0]) if tag in tags else default

        where = f"{self.name}: page {k}"
        if 322 in tags or 324 in tags:
            raise ValueError(f"{where} is tiled; {NAME} takes pages stored in strips")
        if one(277, 1) != 1 or one(262, 1) not in (0, 1):
            raise ValueError(f"{where} has {one(277, 1)} samples per pixel and PhotometricInterpretation "
                             f"{one(262, 1)}; {NAME} takes grey pages (one sample, photometric 0 or 1), not "
                             "colour or palette images")
        if one(266, 1) != 1:
            raise ValueError(f"{where} has FillOrder {one(266)}; {NAME} takes FillOrder 1")
        bits, fmt, compression, predictor = one(258, 1), one(339, 1), one(259, 1), one(317, 1)
        fmt = 1 if fmt == 4 else fmt            # 4: undefined, read as unsigned
        if bits not in (8, 16, 32, 64) or fmt not in KINDS or (fmt == 3 and bits < 32):
            raise ValueError(f"{where} has {bits}-bit samples of SampleFormat {fmt}; {NAME} takes 8-, 16-, 32- and "
                             "64-bit unsigned or signed integers and 32- and 64-bit floats")
        if compression not in COMPRESSIONS:
            raise ValueError(f"{where} has TIFF Compression {compression}; {NAME} takes "
                             + ", ".join(f"{c} ({name})" for c, name in COMPRESSIONS.items()))
        if predictor not in (1, 2) or (predictor == 2 and fmt == 3):
            raise ValueError(f"{where} has Predictor {predictor} on {'float' if fmt == 3 else 'integer'} samples; "
                             f"{NAME} takes Predictor 1 (none) and 2 (horizontal differences of integers)")
        width, height = one(256), one(257)
        if width < 1 or height < 1:
            raise ValueError(f"{where} is {width}x{height}")
        rows = min(max(one(278, height), 1), height)
        strips = -(-height // rows)
        if 273 not in tags or 279 not in tags or len(tags[273]) != strips or len(tags[279]) != strips:
            raise ValueError(f"{where}: {strips} strips of {rows} rows make its {height} rows, but it lists "
                             f"{len(tags.get(273, []))} strip offsets and {len(tags.get(279, []))} byte counts")
        page = _Page(width, height, np.dtype(f"{self._order}{KINDS[fmt]}{bits // 8}"), compression, predictor, rows,
                     tags[273], tags[279])
        if k and page.kind() != self.first.kind():
            a, b = page.kind(), self.first.kind()
            raise ValueError(f"{where} is {a[0]}x{a[1]} {a[2]}, page 0 is {b[0]}x{b[1]} {b[2]}: {NAME} takes "
                             "files whose pages are all alike (one z stack)")
        if k == len(self._ifds) - 1 and not self.ended:
            if nxt == 0:
                self.ended = True
            elif nxt in self._seen or not 8 <= nxt < self._src.size:
                raise ValueError(f"{where}'s IFD names byte {nxt} as the next IFD, which is "
                                 f"{'one already followed' if nxt in self._seen else 'outside the file'}")
            else:
                self._ifds.append(nxt)
                self._seen.add(nxt)
        self._pages[k] = page
        while len(self._pages) > PAGES:
            self._pages.popitem(last=False)
        return page

    def _run(self) -> int | None:
        """Where the planes start, when they are one run of uncompressed pixels: the description states their
        number, the first page's strips follow each other, and no IFD lies before the last plane's end (ImageJ
        and tifffile write an uncompressed stack so, with the other pages' IFDs behind the pixels). ImageJ and
        tifffile then read plane k at this offset + k planes, and so does this reader, without those IFDs."""
        page = self.first
        if self.said is None or page.compression != 1:
            return None
        plane = page.height * page.width * page.dtype.itemsize
        start = int(page.offsets[0])
        if (int(page.counts.sum()) != plane or start < 8
                or np.any(page.offsets[:-1] + page.counts[:-1] != page.offsets[1:])):
            return None
        end = start + self.said * plane
        if end > self._src.size or (len(self._ifds) > 1 and self._ifds[1] < end):
            return None
        return start

    def _page(self, k: int) -> _Page:
        if k in self._pages:
            self._pages.move_to_end(k)
        while len(self._ifds) <= k and not self.ended:
            j = len(self._ifds) - 1                 # walk on: the last IFD found names the next
            at = self._ifds[j]
            spacing = (at - self._ifds[0]) / j if j else float(at)      # bytes from one page to the next, so far
            self._src.expect(at + (k - j) * spacing + BLOCK)
            self._parse(j)
        if len(self._ifds) <= k:
            raise ValueError(self._miscount(f"its IFD chain ends after {len(self._ifds)} pages"))
        page = self._pages[k] if k in self._pages else self._parse(k)
        if self.depth is not None and k == self.depth - 1 and len(self._ifds) > k + 1:
            raise ValueError(self._miscount(f"its page {k} is followed by another IFD (at byte {self._ifds[k + 1]})"))
        return page

    def _miscount(self, found: str) -> str:
        return (f"{self.name}: the stack is {self.depth} planes in the array (from its description, its partner's "
                f"or its entry of params.shapes), but {found}. The layout does not fit this file: give "
                "params.shapes with the file's real page count (and the same list to the array that pairs with it)")

    def _strip(self, k: int, page: _Page, s: int) -> np.ndarray:
        """Strip s of page k, decoded: its rows by the page's width, in the machine's byte order."""
        if (k, s) in self._strips:
            self._strips.move_to_end((k, s))
            return self._strips[k, s]
        offset, count = int(page.offsets[s]), int(page.counts[s])
        data = self._src.read(offset, count)
        if offset < 8 or len(data) != count:
            raise ValueError(f"{self.name}: strip {s} of page {k} ({count} bytes at {offset}) is not inside the "
                             f"file's {self._src.size} bytes")
        if page.compression == 5:
            data = imagecodecs.lzw_decode(data)
        elif page.compression in (8, 32946):
            data = zlib.decompress(data)
        elif page.compression == 32773:
            data = imagecodecs.packbits_decode(data)
        rows = min(page.rows, page.height - s * page.rows)
        size = rows * page.width * page.dtype.itemsize
        if len(data) < size:
            raise ValueError(f"{self.name}: strip {s} of page {k} decodes to {len(data)} bytes, its {rows} rows "
                             f"of {page.width} {page.dtype.newbyteorder('=').name} take {size}")
        block = np.frombuffer(data, page.dtype, rows * page.width).reshape(rows, page.width)
        block = block.astype(page.dtype.newbyteorder("="))        # a copy: not the decoder's buffer
        if page.predictor == 2:
            np.cumsum(block, axis=1, dtype=block.dtype, out=block)
        self._strips[k, s] = block
        while len(self._strips) > 1 and sum(b.nbytes for b in self._strips.values()) > DECODED:
            self._strips.popitem(last=False)
        return block

    def rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of plane k, in the machine's byte order."""
        first = self.first
        if self.run is not None:
            row = first.width * first.dtype.itemsize
            at = self.run + (k * first.height + lo) * row
            self._src.expect(at + (hi - lo) * row)
            data = self._src.read(at, (hi - lo) * row)
            if len(data) != (hi - lo) * row:
                raise ValueError(f"{self.name}: the file ends inside plane {k} (rows {lo}..{hi - 1})")
            return np.frombuffer(data, first.dtype).reshape(hi - lo, first.width).astype(first.dtype.newbyteorder("="))
        page = self._page(k)
        a, b = lo // page.rows, (hi - 1) // page.rows
        self._src.expect(max(int(page.offsets[s]) + int(page.counts[s]) for s in range(a, b + 1)))
        strips = [self._strip(k, page, s) for s in range(a, b + 1)]
        block = strips[0] if len(strips) == 1 else np.concatenate(strips)
        return block[lo - a * page.rows:hi - a * page.rows]


def _stated(text: str, page: _Page, name: str) -> int | None:
    """The number of planes the first page's description states, or None when it states none. A description
    that states channels, time points or another page size raises: the file is not one grey z stack."""
    if text.startswith("ImageJ="):
        said = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
        try:
            n = {key: int(said.get(key, 1)) for key in ("images", "channels", "slices", "frames")}
        except ValueError:
            return None
        if n["images"] < 1:
            return None
        if n["channels"] != 1 or n["frames"] != 1 or n["slices"] not in (1, n["images"]):
            raise ValueError(f"{name}: its ImageJ description states images={n['images']}, channels="
                             f"{n['channels']}, slices={n['slices']}, frames={n['frames']}; {NAME} reads one grey "
                             "z stack per file (pages = z), not channels or time points")
        return n["images"]
    if text.startswith("{"):
        try:
            doc = json.loads(text)
        except ValueError:
            return None
        shape = doc.get("shape") if isinstance(doc, dict) else None
        if not isinstance(shape, list) or not all(isinstance(n, int) and not isinstance(n, bool) for n in shape):
            return None
        if shape == [page.height, page.width]:
            return 1
        if len(shape) == 3 and shape[0] >= 1 and shape[1:] == [page.height, page.width]:
            return shape[0]
        raise ValueError(f"{name}: its tifffile description states shape {shape} and its pages are {page.height}"
                         f"x{page.width}; {NAME} reads one grey z stack per file ([Z, Y, X] or [Y, X]), not "
                         "channels, time points or colour samples")
    return None


class _Zip:
    """One zip: a file over it that is read by range, and its directory."""

    def __init__(self, io: IO, url: str):
        self.url, self.fh = url, io.open(url)
        with ZipFile(self.fh) as z:             # the directory, from the zip's tail; fh stays open
            self.infos: dict[str, ZipInfo] = {i.filename: i for i in z.infolist()}

    def source(self, member: str) -> _Bytes:
        return _Bytes(self.fh, self.infos[member], f"{self.url}::{member}")

    def folders(self) -> str:
        """The folders of the zip that hold TIFFs, with how many: what a glob or `partner` chooses from."""
        count: dict[str, int] = {}
        for name in self.infos:
            if name.lower().endswith(TIF):
                folder = name.rsplit("/", 1)[0] + "/" if "/" in name else "(top level)"
                count[folder] = count.get(folder, 0) + 1
        if not count:
            return f"the zip holds no .tif member ({len(self.infos)} entries: {_quote(sorted(self.infos))})"
        return "the zip's folders with .tif members are " + _quote([f"{f} ({n})" for f, n in sorted(count.items())])


class _Stacks:
    axes = "zyx"
    access = "plane"            # a box costs its plane, and the member up to that plane where it is deflated
    voxel_size_nm = None        # see the README: the stacks of a set state none that can be trusted

    def __init__(self, zips: dict[str, _Zip], refs: list[tuple[str, str]], shapes: list[tuple[int, int, int]],
                 dtype: np.dtype | None, cast: bool):
        self._zips, self._refs, self._shapes, self._cast = zips, refs, shapes, cast
        self._lock = threading.Lock()
        self._open: OrderedDict[int, _Tiff] = OrderedDict()
        self._starts = [0]
        for depth, _, _ in shapes[:-1]:
            self._starts.append(self._starts[-1] + depth)
        self.shape: tuple[int, ...] = (self._starts[-1] + shapes[-1][0], max(s[1] for s in shapes),
                                       max(s[2] for s in shapes))
        self.dtype: np.dtype = dtype if dtype is not None else self._head(0).first.dtype.newbyteorder("=")
        self._tiff(0)

    def _head(self, k: int) -> _Tiff:
        zip_url, member = self._refs[k]
        return _Tiff(self._zips[zip_url].source(member), f"{zip_url}::{member}")

    def _tiff(self, k: int) -> _Tiff:
        """Member k open, its head checked against its place in the layout. The last OPEN members stay open."""
        if k in self._open:
            self._open.move_to_end(k)
            return self._open[k]
        tiff = self._head(k)
        depth, height, width = self._shapes[k]
        first = tiff.first
        if (first.height, first.width) != (height, width) or tiff.said not in (None, depth):
            said = "no number of planes" if tiff.said is None else f"{tiff.said} planes"
            raise ValueError(
                f"{tiff.name}: its pages are {first.height}x{first.width} and its description states {said}, but "
                f"stack {k} of the layout is {[depth, height, width]} (depth, height, width). params.shapes has "
                "one entry per stack in the array's order (README); an array paired with another takes its list "
                "only when its files have the same names and shapes. Give a `shapes` of another length ([]) to "
                "have the files measured and the list reported")
        stored = first.dtype.newbyteorder("=")
        if stored != self.dtype:
            both = f"{tiff.name}: dtype {stored.name}, and the array's is {self.dtype.name}"
            if not self._cast:
                raise ValueError(f"{both} (its first stack's). The stacks of one array have one dtype: set "
                                 "params.dtype to a type that holds every stack's values (a value it cannot hold "
                                 "raises when it is read), or bind the stacks of each dtype as their own array")
            if not (np.can_cast(stored, self.dtype, "safe") or (stored.kind in "iu" and self.dtype.kind in "iu")):
                raise ValueError(f"{both} (params.dtype), which cannot hold {stored.name} values")
        tiff.depth = depth
        self._open[k] = tiff
        while len(self._open) > OPEN:
            self._open.popitem(last=False)
        return tiff

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        picks = [region.get(a, slice(None)) for a in self.axes]
        zs, ys, xs = (_indices(p, n) for p, n in zip(picks, self.shape))
        out = np.zeros((len(zs), len(ys), len(xs)), self.dtype)
        if out.size:
            rows, cols = np.asarray(ys), np.asarray(xs)
            with self._lock:
                for i in sorted(range(len(zs)), key=zs.__getitem__):     # in file order, whatever the slice's step
                    k = bisect_right(self._starts, zs[i]) - 1
                    self._fill(out[i], k, zs[i] - self._starts[k], rows, cols)
        return out[tuple(slice(None) if isinstance(p, slice) else 0 for p in picks)]

    def _fill(self, out: np.ndarray, k: int, plane: int, rows: np.ndarray, cols: np.ndarray) -> None:
        """Plane `plane` of stack k into `out`, the (rows, cols) of the canvas: the stack's pixels where it has
        them, `out`'s zeros beyond its height and width."""
        _, height, width = self._shapes[k]
        in_y, in_x = rows < height, cols < width
        if not in_y.any() or not in_x.any():
            return
        lo, hi = int(rows[in_y].min()), int(rows[in_y].max()) + 1
        tiff = self._tiff(k)
        band = tiff.rows(plane, lo, hi)[np.ix_(rows[in_y] - lo, cols[in_x])]
        if band.dtype != self.dtype:
            if not np.can_cast(band.dtype, self.dtype, "safe"):
                limits = np.iinfo(self.dtype)
                if int(band.min()) < limits.min or int(band.max()) > limits.max:
                    raise ValueError(f"{tiff.name}: plane {plane} holds values from {int(band.min())} to "
                                     f"{int(band.max())} ({band.dtype.name}), which params.dtype "
                                     f"{self.dtype.name} cannot hold")
            band = band.astype(self.dtype)
        out[np.ix_(np.flatnonzero(in_y), np.flatnonzero(in_x))] = band


def _indices(pick: int | slice, n: int) -> range:
    """The indices along an axis of length n that a region names; an integer out of range raises IndexError."""
    if isinstance(pick, slice):
        return range(n)[pick]
    i = range(n)[index(pick)]
    return range(i, i + 1)


def _split(url: str) -> tuple[str, str | None]:
    """(zip url, member) or (url, None), "::" being looked for in the path, as io does."""
    i = url.find("::", max(url.find("/", url.find("://") + 3), 0))
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _quote(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


def _parts(member: str) -> tuple[str, str, str]:
    """A member name as (what is above its folder, its folder, its file name)."""
    above, _, name = member.rpartition("/")
    top, _, folder = above.rpartition("/")
    return top, folder, name


def _members(src: Source, io: IO, zips: dict[str, _Zip]) -> list[tuple[str, str]]:
    """The stacks as (zip url, member), in the array's order: the urls in binding order, the .tif members a glob
    stands for by (what is above their folder, file name, folder)."""
    if not src.urls:
        raise ValueError(f"{NAME} needs at least one url, `<zip url>::<member or glob>`")
    refs: list[tuple[str, str]] = []
    for url in src.urls:
        zip_url, pattern = _split(url)
        if pattern is None:
            raise ValueError(f"{url}: {NAME} reads members of a zip, `<zip url>::<member or glob>` (e.g. "
                             "`...zip::<name>/images/*.tif`); a set of plain TIFF urls is read by "
                             "tiff-zstacks-canvas-glob-i918")
        if zip_url not in zips:
            zips[zip_url] = _Zip(io, zip_url)
        z = zips[zip_url]
        try:
            matched = [_split(u)[1] for u in io.expand(url)]
        except ValueError as e:                 # a glob that matches no member
            raise ValueError(f"{e}; {z.folders()}") from None
        names = [m for m in matched if m in z.infos and not m.endswith("/")]
        if len(matched) > 1 or names != [pattern]:          # a glob: its TIFFs (a folder also holds Thumbs.db)
            names = [m for m in names if m.lower().endswith(TIF)]
        if not names:
            raise ValueError(f"{url}: {'no member of that name' if matched == [pattern] else 'no .tif member matches'}"
                             f"; {z.folders()}")
        refs += [(zip_url, m) for m in sorted(names, key=lambda m: (_parts(m)[0], _parts(m)[2], _parts(m)[1]))]
    if len(set(refs)) != len(refs):
        twice = sorted({m for _, m in refs if [r[1] for r in refs].count(m) > 1})
        raise ValueError(f"the urls (after glob expansion) name a member twice: {_quote(twice)}")
    return refs


def _partners(refs: list[tuple[str, str]], zips: dict[str, _Zip], partner: object) -> list[tuple[str, str]]:
    """The member of the same file name in the sibling folder `partner`, for every stack."""
    if not isinstance(partner, str) or not partner or "/" in partner:
        raise ValueError(f"params.partner is the name of the sibling folder that holds a file of the same name "
                         f"for every stack (masks, for stacks in .../images/), not {partner!r}; "
                         f"{zips[refs[0][0]].folders()}")
    out, missing = [], []
    for zip_url, member in refs:
        top, folder, name = _parts(member)
        other = "/".join(p for p in (top, partner, name) if p)
        if folder == partner or other not in zips[zip_url].infos:
            missing.append(member)
        out.append((zip_url, other))
    if missing:
        raise ValueError(f"params.partner {partner!r}: {len(missing)} of {len(refs)} stacks have no member of the "
                         f"same name in that sibling folder ({_quote(missing)}); {zips[refs[0][0]].folders()}. A "
                         "raw and its label take each other's folder as partner, so both hold the same stacks; "
                         "narrow the glob to the stacks that have one")
    return out


def _measure(io: IO, zips: dict[str, _Zip], refs: list[tuple[str, str]]) -> list[tuple[int | None, int, int, str]]:
    """(stated planes or None, height, width, dtype) of every member, from its first IFD. The heads are asked
    for side by side where io can (`read_many`): the start of every member, then, for a member whose first IFD
    lies behind its first page, the bytes up to that IFD."""
    many = getattr(io, "read_many", None)
    infos = [zips[u].infos[m] for u, m in refs]
    if many:
        many([(u, i.header_offset, i.header_offset + 30 + len(i.filename.encode()) + len(i.extra) + 1024 + HEAD)
              for (u, _), i in zip(refs, infos)])
        far = []
        for (u, m), i in zip(refs, infos):
            src = zips[u].source(m)
            upto = _first_ifd(src, f"{u}::{m}")[2] + HEAD
            if upto > 2 * HEAD:
                far.append((u, src.start, src.start + min(src.stored, int(src.cost(0, upto)) + HEAD)))
        if far:
            many(far)
    out = []
    for u, m in refs:
        tiff = _Tiff(zips[u].source(m), f"{u}::{m}")
        out.append((tiff.said, tiff.first.height, tiff.first.width, tiff.first.dtype.newbyteorder("=").name))
    return out


def _layout(io: IO, zips: dict[str, _Zip], refs: list[tuple[str, str]], partners: list[tuple[str, str]] | None,
            ) -> tuple[list[list[int | None]], list[str], str]:
    """The [depth, height, width] and the dtype of every stack as the files state them, and what was read."""
    own = _measure(io, zips, refs)
    theirs = _measure(io, zips, partners) if partners else [None] * len(refs)
    shapes: list[list[int | None]] = []
    for (u, m), mine, other in zip(refs, own, theirs):
        depth = mine[0]
        if other is not None:
            if other[1:3] != mine[1:3] or (None not in (depth, other[0]) and depth != other[0]):
                raise ValueError(
                    f"{u}::{m} is {list(mine[:3])} (planes stated, height, width) and its partner in "
                    f"{_parts(partners[0][1])[1]}/ is {list(other[:3])}: the two files of a pair are not on one "
                    "grid, so they are not a raw and its label voxel for voxel. Narrow the glob to the pairs "
                    "that are")
            depth = other[0] if depth is None else depth
        shapes.append([depth, mine[1], mine[2]])
    read = f"the first IFD of {len(refs)} members" + (" and of their partners" if partners else "")
    return shapes, [m[3] for m in own], read


def _pinned(shapes: object, n: int) -> list[tuple[int, int, int]] | str:
    """`params.shapes` as (depth, height, width) per stack, or what is wrong with it."""
    if not isinstance(shapes, list):
        return f"params.shapes is {shapes!r}, not a list"
    for i, entry in enumerate(shapes):
        if (not isinstance(entry, (list, tuple)) or len(entry) != 3
                or any(isinstance(v, bool) or not isinstance(v, int) or v < 1 for v in entry)):
            return f"params.shapes[{i}] is {entry!r}, not [depth, height, width]"
    if len(shapes) != n:
        return f"params.shapes has {len(shapes)} entries and the urls stand for {n} stacks"
    return [(e[0], e[1], e[2]) for e in shapes]


def _dtype(value: object) -> np.dtype:
    try:
        dtype = np.dtype(value) if isinstance(value, str) else None
    except TypeError:
        dtype = None
    if dtype is None or dtype.kind not in "iuf" or dtype.itemsize not in (1, 2, 4, 8) or (dtype.kind == "f"
                                                                                           and dtype.itemsize < 4):
        raise ValueError(f"params.dtype is a numpy integer or float type by name (uint8, uint16, int32, uint32, "
                         f"int64, float32, ...), not {value!r}")
    return dtype.newbyteorder("=")


def open_array(src: Source, io: IO) -> Array:
    zips: dict[str, _Zip] = {}
    refs = _members(src, io, zips)
    partner = src.params.get("partner")
    partners = _partners(refs, zips, partner) if partner is not None else None
    dtype = _dtype(src.params["dtype"]) if src.params.get("dtype") is not None else None
    given = src.params.get("shapes")
    pinned = _pinned(given, len(refs)) if given is not None else None
    if isinstance(pinned, list):
        return _Stacks(zips, refs, pinned, dtype, dtype is not None)
    shapes, dtypes, read = _layout(io, zips, refs, partners)
    names = [m for _, m in refs]
    unknown = [m for m, s in zip(names, shapes) if s[0] is None]
    high = [max(s[1] for s in shapes), max(s[2] for s in shapes)]
    found = (f"{len(refs)} stacks ({_quote(names)}); by {read} they are {json.dumps(shapes)} (depth, height, "
             f"width), dtype {', '.join(sorted(set(dtypes)))}, on a canvas of {high[0]} x {high[1]}")
    if unknown:
        raise ValueError(
            f"{len(unknown)} of {found}. A null is a stack that does not state its number of pages (no ImageJ "
            f"`images=` and no tifffile `shape` in its first page's description: {_quote(unknown)}), and a "
            "deflated member cannot be counted without inflating it whole. Either set params.partner to the "
            "sibling folder that holds a file of the same name and page count for every stack ("
            f"{zips[refs[0][0]].folders()}), or give params.shapes: that list with every null replaced by the "
            "file's page count")
    if pinned is not None:
        raise ValueError(f"{pinned}. The array has {found}. Give this array, and the array of the same names "
                         f"that pairs with it, shapes: {json.dumps(shapes)}")
    if dtype is None and len(set(dtypes)) > 1:
        groups = "; ".join(f"{d}: {_quote([m for m, t in zip(names, dtypes) if t == d])}" for d in sorted(set(dtypes)))
        raise ValueError(f"the stacks differ in dtype and an array has one ({groups}). Set params.dtype to a type "
                         "that holds every stack's values, e.g. the record's (a value it cannot hold raises when "
                         "it is read), or bind the stacks of each dtype as their own array")
    return _Stacks(zips, refs, [(s[0], s[1], s[2]) for s in shapes], dtype or np.dtype(dtypes[0]), dtype is not None)
