"""One object of a Dragonfly (Object Research Systems) `.ORSSession` file: a volume ROI as a zyx uint8 {0,1} mask,
or an image channel as a zyx volume, both on the grid the session holds them on. The session may be a Deflate
member of a zip, which is then inflated in order and never staged.

The format is not published. This is the layout of `Mecoptera_20260220.ORSSession` of Zenodo record 24819877
(Dragonfly 2025.1, build 14177), found by reading it (README). All integers little-endian:

    0     7   b"CAIFZ\\0\\0"
    7     5   the build number in ASCII ("14177")
    12    8   u64  L, the length of the XML region
    20    L   <XVision_Objects> ... </XVision_Objects>, the session's objects, padded with NUL
    20+L      the records, one after another to the end of the file

    record:   u64 n, the record's length when decoded, then one or more Zstandard frames whose content sizes add
              up to n; each frame is cut into chunks, `u64 length` then that many bytes (131,591 at most seen)

The records have no names and no offsets (every RecordOffset in the XML is 2**64 - 1). They come in the order of
the XML elements that carry `_dataRecordCount`, in document order, so record k is found by walking the k records
before it: the frame headers and the 3-byte block headers of each, without decoding anything.

    CxvChannel      one record: its voxels, linear index i + ni * (j + nj * k), 2 bytes each (uint16)
    CxvVolume_ROI   two records (the ROI element and its UserInfo child): UTF-16BE properties, then the runs,
                    pairs (u32 first, u32 last) of linear voxel indices, both included, sorted

i, j, k count along the object's orientationBox direction0, direction1, direction2. A deflated member has no
index, so the walk inflates the member up to the record it is going to; marks (the place in the zip and a copy
of the inflater there) are kept on the way, so that nothing is inflated twice in a job."""
import struct
import threading
import xml.etree.ElementTree as ET
import zlib
from collections import OrderedDict
from typing import Any, BinaryIO
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MAGIC = b"CAIFZ"
ZSTD = b"\x28\xb5\x2f\xfd"
ROI, CHANNEL = "CxvVolume_ROI", "CxvChannel"
XML_MAX = 64 << 20      # the XML region of the session seen is 4.3 MB
CHUNK_MAX = 1 << 24     # a chunk longer than this is not this layout (131,591 is the longest seen)
CELL = 4 << 20          # inflated bytes between two marks, at least
MARKS = 1024            # marks one member may have, about (each is an inflater: its 32 KiB window and state)
KEPT = 64 << 20         # inflated cells kept, in bytes
FEED = 1 << 16          # compressed bytes handed to the inflater at a time
BATCH = 32 << 20        # asked of the zip at once while walking: io gets it as 4 requests side by side

_LOCK = threading.RLock()
_SESSIONS: dict[tuple[int, str], tuple[IO, "_Session"]] = {}     # one walk per file and job, shared by its arrays


class _Plain:
    """Bytes of a file that is read by range: a plain url or a stored member."""

    def __init__(self, fh: BinaryIO):
        self._fh = fh
        self.size = fh.seek(0, 2)

    def read(self, offset: int, n: int) -> bytes:
        self._fh.seek(offset)
        return self._fh.read(n)


class _Inflated:
    """The inflated bytes of a Deflate member, by offset: cells, a mark at the start of each one that inflating
    has reached, the last cells kept."""

    def __init__(self, fh: BinaryIO, start: int, stored: int, size: int, name: str):
        self._fh, self._start, self._stored, self.size, self._name = fh, start, stored, size, name
        self._cell = max(CELL, -(-size // MARKS))
        self._marks: list[tuple[int, Any]] = [(0, zlib.decompressobj(-15))]   # (compressed offset, inflater)
        self._cells: OrderedDict[int, bytes] = OrderedDict()
        self._buf, self._at = b"", 0        # compressed bytes read ahead, and where in the member they start

    def _input(self, pos: int, far: bool) -> bytes:
        """Compressed bytes from `pos` on (up to FEED of them); `far`: more cells follow, so read ahead."""
        if not self._at <= pos < self._at + len(self._buf):
            n = min(BATCH if far else 4 * FEED, self._stored - pos)
            self._fh.seek(self._start + pos)
            self._buf, self._at = self._fh.read(n), pos
        return self._buf[pos - self._at:pos - self._at + FEED]

    def _inflate(self, i: int, far: bool) -> bytes:
        """Cell i from its mark; the first time, the mark of the next cell is made."""
        pos, inflater = self._marks[i]
        inflater = inflater.copy()
        want = min(self._cell, self.size - i * self._cell)
        parts, got = [], 0
        while got < want:
            data = self._input(pos, far)
            if not data or inflater.eof:
                raise ValueError(f"{self._name}: the member's Deflate stream ends at byte {i * self._cell + got} "
                                 f"of the {self.size} its zip entry gives")
            part = inflater.decompress(data, want - got)
            pos += len(data) - len(inflater.unconsumed_tail)
            parts.append(part)
            got += len(part)
        if i + 1 == len(self._marks) and (i + 1) * self._cell < self.size:
            self._marks.append((pos, inflater))
        return b"".join(parts)

    def _get(self, i: int) -> bytes:
        if i in self._cells:
            self._cells.move_to_end(i)
            return self._cells[i]
        data = b""
        first = min(i, len(self._marks) - 1)                    # on from the furthest mark, or just this cell
        for j in range(first, i + 1):
            data = self._inflate(j, far=i - j > 0 or j + 1 == len(self._marks))
            self._cells[j] = data
            while len(self._cells) > max(2, KEPT // self._cell):
                self._cells.popitem(last=False)
        return data

    def read(self, offset: int, n: int) -> bytes:
        end = min(offset + n, self.size)
        if end <= offset:
            return b""
        first, last = offset // self._cell, (end - 1) // self._cell
        if first == last:
            return self._get(first)[offset - first * self._cell:end - first * self._cell]
        data = b"".join(self._get(i) for i in range(first, last + 1))
        return data[offset - first * self._cell:end - first * self._cell]


class _Cursor:
    """The bytes of a record's frames in order, the chunk lengths between them taken out."""

    def __init__(self, src: _Plain | _Inflated, at: int, name: str):
        self._src, self.at, self.left, self._name = src, at, 0, name     # left: bytes left of the chunk

    def _chunk(self) -> None:
        head = self._src.read(self.at, 8)
        self.left = int.from_bytes(head, "little")
        if len(head) != 8 or not 0 < self.left <= CHUNK_MAX:
            raise ValueError(f"{self._name}: no chunk length at byte {self.at} ({head.hex()}): not the record "
                             "layout this snippet reads")
        self.at += 8

    def skip(self, n: int) -> None:
        while n:
            if not self.left:
                self._chunk()
            m = min(n, self.left)
            self.at, self.left, n = self.at + m, self.left - m, n - m

    def take(self, n: int) -> bytes:
        parts = []
        while n:
            if not self.left:
                self._chunk()
            m = min(n, self.left)
            data = self._src.read(self.at, m)
            if len(data) != m:
                raise ValueError(f"{self._name}: the file ends inside a record, at byte {self.at + len(data)}")
            parts.append(data)
            self.at, self.left, n = self.at + m, self.left - m, n - m
        return parts[0] if len(parts) == 1 else b"".join(parts)


def _frame(cur: _Cursor, keep: bytearray | None, name: str) -> int:
    """Go through one Zstandard frame by its headers; its content size. With `keep`, the frame's bytes go there."""
    at = cur.at
    head = cur.take(6)
    if head[:4] != ZSTD:
        raise ValueError(f"{name}: no Zstandard frame at byte {at} ({head[:4].hex()}): not the record layout this "
                         "snippet reads")
    desc = head[4]
    single = desc >> 5 & 1
    sized = (single, 2, 4, 8)[desc >> 6]                    # bytes of the frame content size
    more = (0 if single else 1) + (0, 1, 2, 4)[desc & 3] + sized - 1
    head += cur.take(more) if more else b""
    if not sized:
        raise ValueError(f"{name}: the Zstandard frame at byte {at} does not give its content size")
    size = int.from_bytes(head[len(head) - sized:], "little") + (256 if sized == 2 else 0)
    if keep is not None:
        keep += head
    while True:
        block = cur.take(3)
        value = int.from_bytes(block, "little")
        last, kind, n = value & 1, value >> 1 & 3, value >> 3
        if kind == 3:
            raise ValueError(f"{name}: reserved Zstandard block type in the frame at byte {at}")
        n = 1 if kind == 1 else n                           # an RLE block is one byte, repeated
        if keep is None:
            cur.skip(n)
        else:
            keep += block
            keep += cur.take(n)
        if last:
            break
    if desc >> 2 & 1:                                       # the frame's checksum
        tail = cur.take(4)
        if keep is not None:
            keep += tail
    if cur.left:
        raise ValueError(f"{name}: the Zstandard frame at byte {at} ends {cur.left} bytes before its chunk does")
    return size


def _floats(node: ET.Element | None, names: list[str], what: str) -> list[float]:
    values = [None if node is None else node.get(n) for n in names]
    if None in values:
        raise ValueError(f"{what} has no {names[values.index(None)]}")
    return [float(v) for v in values]


class _Object:
    """A channel or a ROI of the session, as its XML says it."""

    def __init__(self, number: int, node: ET.Element, record: int, own: int, child: int):
        self.number, self.kind, self.record = number, node.tag, record
        self.title = (node.findtext("title") or "").strip()
        self.records = (own, child)             # records of the element itself and of its UserInfo child
        what = f"{node.tag} {self.title!r}"
        box = node.find("orientationBox")
        spacing = _floats(box, [f"direction{d}Spacing" for d in range(3)], f"{what}: orientationBox")
        extent = _floats(box, [f"direction{d}Size" for d in range(3)], f"{what}: orientationBox")
        if min(spacing) <= 0:
            raise ValueError(f"{what}: orientationBox spacing {spacing} is not positive")
        counts = [e / s for e, s in zip(extent, spacing)]
        self.n = [round(c) for c in counts]                     # ni, nj, nk
        if any(n < 1 or abs(c - n) > 1e-3 for c, n in zip(counts, self.n)):
            raise ValueError(f"{what}: orientationBox size / spacing = {counts} is not a whole number of voxels")
        self.spacing_nm = [s * 1e9 for s in spacing]            # the box is in metres
        self.box = [[round(v, 4) for v in _floats(box.find(f"direction{d}"), list("xyz"), f"{what}: direction{d}")]
                    for d in range(3)]
        self.times = (node.findtext("TSize") or "1").strip()
        self.data_type = (node.findtext("DataType") or "").strip()

    def grid(self) -> str:
        return ("{} x {} x {} voxels along direction0, direction1, direction2 (zyx {} x {} x {}) of "
                "{:.4g} x {:.4g} x {:.4g} nm, box directions {}").format(
                    *self.n, *self.n[::-1], *self.spacing_nm, self.box)


class _Session:
    """The file: its objects from the XML, and its records, found by walking them in order."""

    def __init__(self, src: _Plain | _Inflated, name: str):
        self._src, self.name = src, name
        head = src.read(0, 20)
        if len(head) < 20 or head[:5] != MAGIC:
            raise ValueError(f"{name}: not an ORSSession as this snippet reads it: it starts with {head[:8]!r}, "
                             f"not {MAGIC!r} (a file starting b'ORSD' is an .ORSObject, which "
                             "dragonfly-ors-roi-i448 reads)")
        (length,) = struct.unpack("<Q", head[12:20])
        if not 0 < length <= XML_MAX or 20 + length > src.size:
            raise ValueError(f"{name}: the header gives an XML region of {length} bytes in a file of {src.size}")
        root = ET.fromstring(src.read(20, length).rstrip(b"\0\n\r\t "))
        self.version: str = root.get("Version", "")
        self.objects: list[_Object] = []
        self.others: dict[str, int] = {}        # other classes of object, counted
        count = 0                               # records before the element being looked at
        for top in root:
            first = count
            own = int(top.get("_dataRecordCount") or 0)
            child = sum(int(e.get("_dataRecordCount") or 0) for e in top if e.tag == "UserInfo")
            count += sum(int(e.get("_dataRecordCount") or 0) for e in top.iter())
            if top.tag in (ROI, CHANNEL):
                self.objects.append(_Object(len(self.objects) + 1, top, first, own, child))
            else:
                self.others[top.tag] = self.others.get(top.tag, 0) + 1
        self.count = count
        self._starts = [20 + length]            # where each record found so far starts
        self._volumes: dict[int, np.ndarray] = {}
        self._runs: dict[int, tuple[np.ndarray, np.ndarray]] = {}

    def offers(self) -> str:
        """What the file holds, for an error: each channel and ROI by number, class, title and grid."""
        grids: list[str] = []
        lines = []
        for o in self.objects:
            if o.grid() not in grids:
                grids.append(o.grid())
            lines.append(f"{o.number} {o.kind} {o.title!r}, grid {grids.index(o.grid()) + 1}")
        named = "; ".join(f"grid {n + 1}: {g}" for n, g in enumerate(grids))
        rest = ", ".join(f"{n} {tag}" for tag, n in sorted(self.others.items(), key=lambda kv: -kv[1])[:12])
        return (f"{self.name} (Dragonfly {self.version}) holds {len(self.objects)} objects with voxels, by number, "
                f"class and title: {'; '.join(lines) or 'none'}. {named}. Objects this snippet does not read: "
                f"{rest or 'none'}")

    def _start(self, k: int) -> int:
        """Where record k starts: the records before it are gone through, header by header."""
        if not 0 <= k < self.count:
            raise ValueError(f"{self.name}: record {k} of {self.count}")
        while len(self._starts) <= k:
            at = self._starts[-1]
            head = self._src.read(at, 8)
            if len(head) != 8:
                raise ValueError(f"{self.name}: the file ends after {len(self._starts) - 1} records; its XML counts "
                                 f"{self.count}")
            size, done, cur = int.from_bytes(head, "little"), 0, _Cursor(self._src, at + 8, self.name)
            while done < size:
                done += _frame(cur, None, self.name)
            if done != size or not size:
                raise ValueError(f"{self.name}: record {len(self._starts) - 1} at byte {at} says {size} bytes and "
                                 f"its frames hold {done}: not the record layout this snippet reads")
            self._starts.append(cur.at)
        return self._starts[k]

    def _decode(self, k: int, size: int, what: str) -> np.ndarray:
        """Record k decoded, as bytes; it must hold `size` of them (0: any number)."""
        at = self._start(k)
        (stated,) = struct.unpack("<Q", self._src.read(at, 8))
        if size and stated != size:
            raise ValueError(f"{self.name}: {what} is expected in record {k} as {size} bytes, but that record "
                             f"holds {stated}: not the session layout this snippet reads")
        out = np.empty(stated, np.uint8)        # allocated before the frames are read: a record too large fails here
        done, cur = 0, _Cursor(self._src, at + 8, self.name)
        while done < stated:
            frame = bytearray()
            n = _frame(cur, frame, self.name)
            if done + n > stated:
                raise ValueError(f"{self.name}: the frames of record {k} hold more than its {stated} bytes")
            got = imagecodecs.zstd_decode(frame, out=out[done:done + n])
            del frame
            if got is None or len(got) != n:
                raise ValueError(f"{self.name}: a frame of record {k} decodes to another length than its header's {n}")
            done += n
        if len(self._starts) == k + 1:
            self._starts.append(cur.at)
        return out

    def volume(self, obj: _Object) -> np.ndarray:
        """A channel's voxels [k, j, i]: its record, decoded whole (one Zstandard frame has no way in but its start)."""
        if obj.number not in self._volumes:
            self._volumes.clear()               # one channel at a time: they are gigabytes
            ni, nj, nk = obj.n
            data = self._decode(obj.record, ni * nj * nk * 2, f"channel {obj.title!r} ({ni} x {nj} x {nk} uint16)")
            self._volumes[obj.number] = data.view("<u2").reshape(nk, nj, ni)
        return self._volumes[obj.number]

    def runs(self, obj: _Object) -> tuple[np.ndarray, np.ndarray]:
        """A ROI's runs as (first voxels, last voxels), checked: sorted, apart, on the grid."""
        if obj.number not in self._runs:
            data = self._decode(obj.record + 1, 0, f"the runs of ROI {obj.title!r}")
            if len(data) % 8:
                raise ValueError(f"{self.name}: record {obj.record + 1}, where the runs of ROI {obj.title!r} are "
                                 f"expected, holds {len(data)} bytes, not pairs of u32")
            pairs = data.view("<u4").astype(np.int64).reshape(-1, 2)
            first, last = np.ascontiguousarray(pairs[:, 0]), np.ascontiguousarray(pairs[:, 1])
            voxels = int(np.prod(obj.n))
            if np.any(last < first) or np.any(first[1:] <= last[:-1]) or (len(last) and last[-1] >= voxels):
                raise ValueError(f"{self.name}: record {obj.record + 1} is not the runs of ROI {obj.title!r}: its "
                                 f"pairs are not sorted stretches of the grid's {voxels} voxels")
            self._runs[obj.number] = (first, last)
        return self._runs[obj.number]


class _Array:
    axes, access = "zyx", "file"

    def __init__(self, session: _Session, obj: _Object):
        self._session, self._obj = session, obj
        self.title, self.kind = obj.title, obj.kind
        self.grid = "{} x {} x {} voxels along direction0, direction1, direction2".format(*obj.n)
        self.shape: tuple[int, ...] = tuple(obj.n[::-1])        # z = direction2, y = direction1, x = direction0
        self.dtype: np.dtype = np.dtype("uint8" if obj.kind == ROI else "uint16")
        self.voxel_size_nm: dict[str, float] | None = dict(zip("xyz", obj.spacing_nm))

    def _rows(self, k: int, j0: int, j1: int) -> np.ndarray:
        """Rows j0..j1 of the ROI's plane k as a bool array [j, i]."""
        first, last = self._session.runs(self._obj)
        ni, nj, _ = self._obj.n
        lo, hi = (k * nj + j0) * ni, (k * nj + j1) * ni
        a, b = int(np.searchsorted(last, lo)), int(np.searchsorted(first, hi))
        edges = np.zeros(hi - lo + 1, np.int32)
        if b > a:
            np.add.at(edges, np.clip(first[a:b], lo, hi) - lo, 1)
            np.add.at(edges, np.clip(last[a:b] + 1, lo, hi) - lo, -1)
        return (np.cumsum(edges[:-1], dtype=np.int32) > 0).reshape(j1 - j0, ni)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        want = tuple(region.get(a, slice(None)) for a in "zyx")
        with _LOCK:
            if self._obj.kind == CHANNEL:
                return np.ascontiguousarray(self._session.volume(self._obj)[want]).astype(np.uint16, copy=False)
            k, j, i = (np.atleast_1d(np.arange(n)[w]) for n, w in zip(self.shape, want))
            out = np.zeros((len(k), len(j), len(i)), np.uint8)
            if out.size:
                j0, j1 = int(j.min()), int(j.max()) + 1
                for n, plane in enumerate(k):
                    out[n] = self._rows(int(plane), j0, j1)[j - j0][:, i]
        return out[tuple(0 if isinstance(w, (int, np.integer)) else slice(None) for w in want)]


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


def _choose(session: _Session, title: str | None, number: int | None) -> _Object:
    if title is None and number is None:
        raise ValueError(f"params.title or params.number is required: which object of the session to read. "
                         f"{session.offers()}")
    found = [o for o in session.objects
             if (title is None or o.title == title) and (number is None or o.number == number)]
    if len(found) != 1:
        asked = ", ".join(f"{k} {v!r}" for k, v in (("title", title), ("number", number)) if v is not None)
        raise ValueError(f"{asked} names {len(found)} objects of the session, and one is read (a title that "
                         f"several objects have is told apart by number). {session.offers()}")
    obj = found[0]
    what = f"{obj.kind} {obj.title!r}"
    if obj.times != "1":
        raise ValueError(f"{what} has TSize {obj.times}: a time series is not read")
    if obj.kind == ROI and (obj.records != (1, 1) or int(np.prod(obj.n)) > 1 << 32):
        raise ValueError(f"{what} has {obj.records[0]} + {obj.records[1]} records (the ROI's and its UserInfo's) on "
                         f"a grid of {int(np.prod(obj.n))} voxels; this snippet reads a ROI of 1 + 1 records, "
                         "properties then 32-bit runs, as the session it was written on has them")
    if obj.kind == CHANNEL and (obj.records != (1, 0) or obj.data_type != "2"):
        raise ValueError(f"{what} has {obj.records[0]} + {obj.records[1]} records and DataType {obj.data_type!r}; "
                         "this snippet reads a channel of one record and DataType 2 (uint16), as the session it "
                         "was written on has them")
    return obj


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"dragonfly-orssession-zip-inflate-i1690 reads one .ORSSession file, got {len(src.urls)} "
                         "urls")
    title, number = src.params.get("title"), src.params.get("number")
    if title is not None and not isinstance(title, str):
        raise ValueError(f"title must be a string, got {title!r}")
    if number is not None and (isinstance(number, bool) or not isinstance(number, int)):
        raise ValueError(f"number must be a whole number, got {number!r}")
    url = src.urls[0]
    with _LOCK:
        key = (id(io), url)
        if key not in _SESSIONS or _SESSIONS[key][0] is not io:
            _SESSIONS[key] = (io, _Session(_source(io, url), url))
        session = _SESSIONS[key][1]
        return _Array(session, _choose(session, title, number))
