"""A range of the pages of one multi-page grey TIFF (strips: LZW, Deflate, PackBits or uncompressed) that is a
Deflate member of a zip, read without staging the member: the zip is read by range and the member inflated in
order, only as far as the pages asked for.

A deflated member has no index, so byte n of it is reached by inflating everything before it. The member is
inflated in cells (4 MiB of TIFF bytes each); at each cell's start a mark is kept (the place in the zip and a copy
of the inflater there), so a later read of anything already passed inflates only its own cells. The TIFF's pages
are found by following the IFD chain through that stream, each IFD as it is met, so a file that keeps every IFD
beside its page (as libtiff, Avizo and tifffile write them) costs, for page k, the member up to page k and no
more. `z_first`/`z_last` bound the array to a run of pages; with `z_last` set nothing past it is read, at open
or later. `class_id` returns the uint8 mask of one stored value. A stored member or a plain URL is read by range,
through the same page reader."""
import struct
import threading
import zlib
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, BinaryIO
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

CELL = 4 << 20          # inflated bytes between two marks, at least
MARKS = 1024            # marks one member may have, about (each is an inflater: its 32 KiB window and state)
KEPT = 64 << 20         # inflated cells kept, in bytes: a page's strips lie before the IFD that names them
FEED = 1 << 16          # compressed bytes handed to the inflater at a time
BLOCK = 1 << 20         # the least asked of the zip at once: io reads in blocks of this size anyway
BATCH = 32 << 20        # the most asked of the zip at once: io gets it as 4 requests side by side
OPEN_MAX = 256 << 20    # stored bytes that open, or one step from a page to the next, may cost before it is refused
DECODED = 64 << 20      # decoded strips kept, in bytes
PAGES = 256             # parsed pages kept
ENTRIES = 4096          # tags an IFD may have before it is taken for something else

INTS = {1: "u1", 3: "u2", 4: "u4", 16: "u8", 6: "i1", 8: "i2", 9: "i4", 17: "i8", 13: "u4", 18: "u8"}  # TIFF type
COMPRESSIONS = {1: "none", 5: "LZW", 8: "Deflate", 32946: "Deflate", 32773: "PackBits"}
KINDS = {1: "u", 2: "i", 3: "f"}        # SampleFormat -> numpy kind


class _Plain:
    """Bytes of a file that is read by range: a plain url or a stored member."""

    def __init__(self, fh: BinaryIO):
        self._fh = fh
        self.size = self.stored = fh.seek(0, 2)

    def expect(self, upto: float) -> None:
        pass

    def cost(self, start: int, end: int) -> float:
        return 0.0          # a jump costs nothing: only what is read is asked for

    def read(self, offset: int, n: int) -> bytes:
        self._fh.seek(offset)
        return self._fh.read(n)


class _Inflated:
    """The inflated bytes of a Deflate member, by offset: cells of `cell` bytes, a mark at the start of each one
    that inflating has reached, the last cells kept."""

    def __init__(self, fh: BinaryIO, start: int, stored: int, size: int, name: str):
        self._fh, self._start, self.stored, self.size, self._name = fh, start, stored, size, name
        self.cell = max(CELL, -(-size // MARKS))
        self._marks: list[tuple[int, Any]] = [(0, zlib.decompressobj(-15))]   # (compressed offset, inflater)
        self._cells: OrderedDict[int, bytes] = OrderedDict()
        self._buf, self._at = b"", 0        # compressed bytes read ahead, and where in the member they start
        self._horizon = 0.0                 # the inflated offset the caller expects to read up to

    def expect(self, upto: float) -> None:
        """Say how far the next reads will go, so that the zip is asked for that much at once (io sends a long
        read as several requests side by side; a host that is slow per connection is read that much faster)."""
        self._horizon = min(float(upto), float(self.size))

    def cost(self, start: int, end: int) -> float:
        """About the stored bytes that lie between two inflated offsets."""
        return (end - start) * self.stored / max(self.size, 1)

    def _input(self, pos: int, at: int) -> bytes:
        """Compressed bytes from `pos` on (up to FEED of them), `at` being the inflated offset reached."""
        if not self._at <= pos < self._at + len(self._buf):
            ahead = int(self.cost(at, int(self._horizon))) + FEED
            n = min(max(ahead, BLOCK - (self._start + pos) % BLOCK), BATCH, self.stored - pos)
            self._fh.seek(self._start + pos)
            self._buf, self._at = self._fh.read(n), pos
        return self._buf[pos - self._at:pos - self._at + FEED]

    def _inflate(self, i: int) -> bytes:
        """Cell i from its mark; the first time, the mark of the next cell is made."""
        pos, inflater = self._marks[i]
        inflater = inflater.copy()
        want = min(self.cell, self.size - i * self.cell)
        parts, got = [], 0
        while got < want:
            data = self._input(pos, i * self.cell + got)
            if not data or inflater.eof:
                raise ValueError(f"{self._name}: the member's Deflate stream ends at byte {i * self.cell + got} of "
                                 f"the {self.size} its zip entry gives")
            part = inflater.decompress(data, want - got)
            pos += len(data) - len(inflater.unconsumed_tail)
            parts.append(part)
            got += len(part)
        if i + 1 == len(self._marks) and (i + 1) * self.cell < self.size:
            self._marks.append((pos, inflater))
        return b"".join(parts)

    def _get(self, i: int) -> bytes:
        if i in self._cells:
            self._cells.move_to_end(i)
            return self._cells[i]
        data = b""
        for j in range(min(i, len(self._marks) - 1), i + 1):    # on from the furthest mark, or just this cell
            data = self._inflate(j)
            self._cells[j] = data
            while len(self._cells) > max(2, KEPT // self.cell):
                self._cells.popitem(last=False)
        return data

    def read(self, offset: int, n: int) -> bytes:
        end = min(offset + n, self.size)
        if end <= offset:
            return b""
        first, last = offset // self.cell, (end - 1) // self.cell
        if first == last:
            return self._get(first)[offset - first * self.cell:end - first * self.cell]
        data = b"".join(self._get(i) for i in range(first, last + 1))
        return data[offset - first * self.cell:end - first * self.cell]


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


class _Tiff:
    """The pages of a TIFF or BigTIFF, found by following its IFD chain as far as reads have gone."""

    def __init__(self, src: _Plain | _Inflated, name: str):
        self._src, self._name = src, name
        head = src.read(0, 16)
        order = {b"II": "<", b"MM": ">"}.get(head[:2])
        magic = struct.unpack(f"{order}H", head[2:4])[0] if order and len(head) >= 8 else 0
        if magic == 42:
            self._count, self._entry, self._offset = "H", 12, "I"
            first = struct.unpack(f"{order}I", head[4:8])[0]
        elif magic == 43 and len(head) == 16:
            self._count, self._entry, self._offset = "Q", 20, "Q"
            first = struct.unpack(f"{order}Q", head[8:16])[0]
        else:
            raise ValueError(f"{name}: not a TIFF, its first bytes are {head[:8]!r}")
        self._order = order
        if not 8 <= first < src.size:
            raise ValueError(f"{name}: the TIFF header gives its first IFD at byte {first} of a file of {src.size}: "
                             "there is no IFD chain to follow from the header (a file whose writer never filled "
                             "in that offset), and this reader finds pages no other way")
        if src.cost(0, first) > OPEN_MAX:
            raise ValueError(
                f"{name}: the first IFD lies at byte {first} of the file's {src.size}, so this file keeps its IFDs "
                f"after its pixels (or its first page alone is that large): even its shape takes about "
                f"{int(src.cost(0, first))} of the member's {src.stored} stored bytes inflated. This reader is for "
                "files whose IFDs lie beside their pages; this layout forces the whole member, which a reader that "
                "stages it (tiff-zip-member-i566) gets once and keeps")
        self._ifds = [first]            # where the IFD of each page found so far is
        self._seen = {first}
        self.ended = False              # the chain's end was met: len(_ifds) is the page count
        self._pages: OrderedDict[int, _Page] = OrderedDict()
        self._strips: OrderedDict[tuple[int, int], np.ndarray] = OrderedDict()
        self.first = self.page(0)

    def _int(self, at: int, code: str) -> int:
        data = self._src.read(at, struct.calcsize(code))
        if len(data) != struct.calcsize(code):
            raise ValueError(f"{self._name}: the file ends inside the IFD at byte {at}")
        return struct.unpack(self._order + code, data)[0]

    def _entries(self, at: int) -> int:
        n = self._int(at, self._count)
        if not 0 < n <= ENTRIES:
            raise ValueError(f"{self._name}: {n} tags in the IFD at byte {at}: not an IFD")
        return n

    def _step(self, target: int | None = None) -> bool:
        """Find the IFD of one more page; False at the chain's end. `target` is the page the walk is going to,
        None when it goes to the file's end."""
        j = len(self._ifds) - 1
        at = self._ifds[j]
        spacing = (at - self._ifds[0]) / j if j else float(at)      # bytes from one page to the next, so far
        self._src.expect(self._src.size if target is None else at + (target - j) * spacing + BLOCK)
        skip = struct.calcsize(self._count) + self._entries(at) * self._entry
        nxt = self._int(at + skip, self._offset)
        if nxt == 0:
            self.ended = True
            return False
        if nxt in self._seen or not 8 <= nxt < self._src.size:
            raise ValueError(f"{self._name}: page {j}'s IFD names byte {nxt} as the next IFD, which is "
                             f"{'one already followed' if nxt in self._seen else 'outside the file'}")
        if self._src.cost(at, nxt) > OPEN_MAX:
            raise ValueError(
                f"{self._name}: the IFD of page {j + 1} lies at byte {nxt}, {nxt - at} bytes after page {j}'s: "
                f"this file does not keep its IFDs beside its pages, and reaching that one takes about "
                f"{int(self._src.cost(at, nxt))} of the member's {self._src.stored} stored bytes inflated. This "
                "layout forces the whole member, which a reader that stages it (tiff-zip-member-i566) gets once")
        self._ifds.append(nxt)
        self._seen.add(nxt)
        return True

    def reach(self, k: int) -> None:
        while len(self._ifds) <= k:
            if self.ended or not self._step(k):
                n = len(self._ifds)
                raise ValueError(f"{self._name}: page {k} is asked for, but the file's last page is {n - 1} (it has "
                                 f"{n} pages): params.z_last is at most {n - 1}")

    def count(self) -> int:
        """The number of pages: the chain followed to its end, which takes the whole file. Refused for a file
        of more than OPEN_MAX stored bytes, with the count its first two IFDs suggest."""
        if not self.ended and self._src.stored > OPEN_MAX and self._step(1):
            spacing = self._ifds[1] - self._ifds[0]
            raise ValueError(
                f"{self._name}: params.z_last is required for this file. Its pages can only be counted by "
                f"following its IFDs to the last, which takes all {self._src.stored} stored bytes of it; with "
                f"z_last set, nothing past that page is read. Its first two IFDs are {spacing} bytes apart, so a "
                f"file of {self._src.size} bytes has about {max(1, round(self._src.size / max(spacing, 1)))} pages "
                f"of {self.first.width}x{self.first.height} {self.first.dtype.newbyteorder('=').name} "
                "(an estimate: a z_last past the real last page fails at the read that reaches it, with the count)")
        while not self.ended:
            self._step()
        return len(self._ifds)

    def _values(self, entry: int, tag: int, kind: int, n: int) -> np.ndarray:
        """The values of the IFD entry at byte `entry`: from the entry itself, or from where it points."""
        if kind not in INTS:
            raise ValueError(f"{self._name}: tag {tag} has TIFF type {kind}, not an integer type")
        if n > 1 << 24:
            raise ValueError(f"{self._name}: tag {tag} has {n} values")
        dtype = np.dtype(self._order + INTS[kind])
        at, size = entry + self._entry - struct.calcsize(self._offset), n * dtype.itemsize
        if size > struct.calcsize(self._offset):
            at = self._int(at, self._offset)
            self._src.expect(at + size)
        data = self._src.read(at, size)
        if len(data) != size:
            raise ValueError(f"{self._name}: the file ends inside the values of tag {tag}")
        return np.frombuffer(data, dtype).astype(np.int64)

    def page(self, k: int) -> _Page:
        if k in self._pages:
            self._pages.move_to_end(k)
            return self._pages[k]
        self.reach(k)
        at = self._ifds[k]
        self._src.expect(at)            # not as far as the last read was going
        head = struct.calcsize(self._count)
        n = self._entries(at)
        body = self._src.read(at + head, n * self._entry)
        if len(body) != n * self._entry:
            raise ValueError(f"{self._name}: the file ends inside the IFD of page {k}")
        tags: dict[int, np.ndarray] = {}
        wanted = {256, 257, 258, 259, 266, 273, 277, 278, 279, 284, 317, 322, 324, 339}
        for i in range(n):
            entry = body[i * self._entry:(i + 1) * self._entry]
            tag, kind = struct.unpack(f"{self._order}HH", entry[:4])
            count = struct.unpack(self._order + self._offset, entry[4:4 + struct.calcsize(self._offset)])[0]
            if tag in wanted and count:
                tags[tag] = self._values(at + head + i * self._entry, tag, kind, count)

        def one(tag: int, default: int | None = None) -> int:
            if tag not in tags and default is None:
                raise ValueError(f"{self._name}: page {k} has no tag {tag}")
            return int(tags[tag][0]) if tag in tags else default

        where = f"{self._name}: page {k}"
        if 322 in tags or 324 in tags:
            raise ValueError(f"{where} is tiled; this reader takes pages stored in strips")
        if one(277, 1) != 1:
            raise ValueError(f"{where} has {one(277)} samples per pixel; this reader takes grey pages (one sample)")
        if one(266, 1) != 1:
            raise ValueError(f"{where} has FillOrder {one(266)}; this reader takes FillOrder 1")
        bits, fmt, compression, predictor = one(258, 1), one(339, 1), one(259, 1), one(317, 1)
        fmt = 1 if fmt == 4 else fmt            # 4: undefined, read as unsigned
        if bits not in (8, 16, 32, 64) or fmt not in KINDS or (fmt == 3 and bits < 32):
            raise ValueError(f"{where} has {bits}-bit samples of SampleFormat {fmt}; this reader takes 8-, 16-, "
                             "32- and 64-bit unsigned or signed integers and 32- and 64-bit floats")
        if compression not in COMPRESSIONS:
            raise ValueError(f"{where} has TIFF Compression {compression}; this reader takes "
                             + ", ".join(f"{c} ({name})" for c, name in COMPRESSIONS.items()))
        if predictor not in (1, 2) or (predictor == 2 and fmt == 3):
            raise ValueError(f"{where} has Predictor {predictor} on {'float' if fmt == 3 else 'integer'} samples; "
                             "this reader takes Predictor 1 (none) and 2 (horizontal differences of integers)")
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
            raise ValueError(f"{where} is {a[0]}x{a[1]} {a[2]}, page 0 is {b[0]}x{b[1]} {b[2]}: this reader takes "
                             "a file whose pages are all alike")
        self._pages[k] = page
        while len(self._pages) > PAGES:
            self._pages.popitem(last=False)
        return page

    def _strip(self, k: int, page: _Page, s: int) -> np.ndarray:
        """Strip s of page k, decoded: its rows by the page's width, in the machine's byte order."""
        if (k, s) in self._strips:
            self._strips.move_to_end((k, s))
            return self._strips[k, s]
        offset, count = int(page.offsets[s]), int(page.counts[s])
        data = self._src.read(offset, count)
        if offset < 8 or len(data) != count:
            raise ValueError(f"{self._name}: strip {s} of page {k} ({count} bytes at {offset}) is not inside the "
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
            raise ValueError(f"{self._name}: strip {s} of page {k} decodes to {len(data)} bytes, its {rows} rows "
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
        """Rows lo..hi-1 of page k, from the strips that hold them."""
        page = self.page(k)
        first, last = lo // page.rows, (hi - 1) // page.rows
        self._src.expect(max(int(page.offsets[s]) + int(page.counts[s]) for s in range(first, last + 1)))
        strips = [self._strip(k, page, s) for s in range(first, last + 1)]
        block = strips[0] if len(strips) == 1 else np.concatenate(strips)
        return block[lo - first * page.rows:hi - first * page.rows]


class _Planes:
    """Pages z_first..z_last of the file as a zyx array; with class_id, the uint8 mask of that value."""
    axes = "zyx"
    access = "plane"            # a page is one strip in the files this was written for: a box costs its plane
    voxel_size_nm = None        # see the README: an Avizo BoundingBox names no unit

    def __init__(self, tiff: _Tiff, z_first: int, z_last: int, class_id: int | None):
        self._tiff, self._z_first, self._class_id = tiff, z_first, class_id
        self._lock = threading.Lock()
        self._stored = tiff.first.dtype.newbyteorder("=")
        self.shape = (z_last - z_first + 1, tiff.first.height, tiff.first.width)
        self.dtype = self._stored if class_id is None else np.dtype("uint8")

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        picks: list[range] = []
        cut: list[int | slice] = []
        for axis, n in zip(self.axes, self.shape):
            r = region.get(axis, slice(None))
            if isinstance(r, slice):
                picks.append(range(n)[r])
                cut.append(slice(None))
            else:
                if not -n <= r < n:
                    raise IndexError(f"{axis} index {r} is outside the array's {n}")
                picks.append(range(int(r) % n, int(r) % n + 1))
                cut.append(0)
        zs, ys, xs = picks
        out = np.empty((len(zs), len(ys), len(xs)), self._stored)
        if out.size:
            lo, hi = min(ys[0], ys[-1]), max(ys[0], ys[-1]) + 1
            take = np.ix_(np.arange(ys.start, ys.stop, ys.step) - lo, np.arange(xs.start, xs.stop, xs.step))
            with self._lock:
                for j in sorted(range(len(zs)), key=zs.__getitem__):     # in file order, whatever the slice's step
                    out[j] = self._tiff.rows(self._z_first + zs[j], lo, hi)[take]
        if self._class_id is not None:
            out = (out == self._class_id).astype(np.uint8)
        return out[tuple(cut)]


def _split(url: str) -> tuple[str, str | None]:
    """(zip url, member) or (url, None), "::" being looked for in the path, as io does."""
    i = url.find("::", max(url.find("/", url.find("://") + 3), 0))
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _source(io: IO, url: str) -> _Plain | _Inflated:
    zip_url, member = _split(url)
    try:
        return _Plain(io.open(url))                 # a plain url or a stored member: range reads
    except NeedsFetch:
        if member is None:                          # a server without Range: the whole file, staged
            return _Plain(open(io.fetch(url), "rb"))
    fh = io.open(zip_url)
    with ZipFile(fh) as z:                          # the directory, from the zip's tail; fh stays open
        info = z.getinfo(member)
    if info.flag_bits & 1:
        raise ValueError(f"{url}: the member is encrypted")
    if info.compress_type != 8:
        raise ValueError(f"{url}: the member's zip compression method is {info.compress_type}; this reader "
                         "inflates Deflate (8) and reads stored members (0)")
    fh.seek(info.header_offset)
    head = fh.read(30)
    if len(head) != 30 or head[:4] != b"PK\x03\x04":
        raise ValueError(f"{url}: no local file header at byte {info.header_offset} of the zip")
    name, extra = struct.unpack("<2H", head[26:30])
    return _Inflated(fh, info.header_offset + 30 + name + extra, info.compress_size, info.file_size, url)


def _whole(params: dict, key: str) -> int | None:
    value = params.get(key)
    if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
        raise ValueError(f"params.{key} must be an integer, got {value!r}")
    return value


def open_array(src: Source, io: IO) -> Array:
    urls = [u for url in src.urls for u in io.expand(url)]
    if len(urls) != 1:
        raise ValueError(f"tiff-zip-member-inflate-planes-i922 reads one file, got {len(urls)}: {urls[:20]}")
    z_first, z_last, class_id = (_whole(src.params, key) for key in ("z_first", "z_last", "class_id"))
    z_first = z_first or 0
    if z_first < 0 or (z_last is not None and z_last < z_first):
        raise ValueError(f"params.z_first {z_first} and z_last {z_last}: 0-based pages of the file, "
                         "0 <= z_first <= z_last")
    tiff = _Tiff(_source(io, urls[0]), urls[0])
    if z_last is None:
        z_last = tiff.count() - 1
        if z_first > z_last:
            raise ValueError(f"params.z_first {z_first}: the file has {z_last + 1} pages, 0 to {z_last}")
    elif tiff.ended:
        tiff.reach(z_last)                          # a file of one page: raises with the page count
    if class_id is not None:
        stored = tiff.first.dtype
        if stored.kind not in "iu":
            raise ValueError(f"{urls[0]}: the file's dtype is {stored.newbyteorder('=').name}, not an integer "
                             "class-id map; params.class_id selects an integer id")
        if not np.iinfo(stored).min <= class_id <= np.iinfo(stored).max:
            raise ValueError(f"params.class_id {class_id} cannot occur in a {stored.newbyteorder('=').name} file")
    return _Planes(tiff, z_first, z_last, class_id)
