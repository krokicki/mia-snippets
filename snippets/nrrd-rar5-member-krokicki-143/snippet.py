"""One 3D NRRD volume (raw or gzip encoding, data attached) that is a member of a RAR 5.0 archive, as zyx.

The archive is read by range requests and never fetched whole. Its member table comes from the quick open
record at its end when the archive has a complete one (one read), otherwise from a walk over the block headers
(one read per member). A stored member (RAR method 0) is read in place; a compressed one (methods 1 to 5 of
the RAR 5.0 algorithm, not solid) is unpacked here in pure Python, since no library on the allowlist does it.
Every member read whole is checked against the CRC32 its RAR header states.

`open_array` reads the member's NRRD header only (the first bytes of a stored member, or the unpacked start of
a compressed one). `read` takes the planes it is asked for by range when the member is stored and its NRRD
encoding is raw (access `plane`); a gzip encoding or a compressed member is one stream, read and decoded whole
once and kept (access `file`). Values are returned as stored, in the machine's byte order.
"""
import re
import struct
import zlib

import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

SIGNATURE = b"Rar!\x1a\x07\x01\x00"
MAIN, FILE, SERVICE, CRYPT, END = 1, 2, 3, 4, 5     # RAR5 block types
NC, DC, LDC, RC, BC = 306, 64, 16, 44, 20           # sizes of the RAR 5.0 Huffman alphabets
FILTER_MAX = 0x400000                               # the longest block a filter covers
START = 1 << 16         # bytes of a member read for its NRRD header
MARGIN = 256            # bits kept unread at the end of a member's start: no symbol is longer

TYPES = {"i1": ("signed char", "int8", "int8_t"),
         "u1": ("uchar", "unsigned char", "uint8", "uint8_t"),
         "i2": ("short", "short int", "signed short", "signed short int", "int16", "int16_t"),
         "u2": ("ushort", "unsigned short", "unsigned short int", "uint16", "uint16_t"),
         "i4": ("int", "signed int", "int32", "int32_t"),
         "u4": ("uint", "unsigned int", "uint32", "uint32_t"),
         "f4": ("float",),
         "f8": ("double",)}
DTYPE = {name: code for code, names in TYPES.items() for name in names}     # NRRD type -> numpy code
UNITS_NM = {"nm": 1.0, "nanometer": 1.0, "nanometers": 1.0,
            "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "microns": 1e3, "micrometer": 1e3, "micrometers": 1e3,
            "mm": 1e6, "millimeter": 1e6, "millimeters": 1e6}
NUMBER = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
VECTOR = re.compile(rf"\(\s*({NUMBER})\s*,\s*({NUMBER})\s*,\s*({NUMBER})\s*\)")


# -- the RAR 5.0 container

def _vint(buf: bytes, p: int) -> tuple[int, int]:
    """The variable-length integer at buf[p] (7 bits a byte, low bits first) and the position after it."""
    value = shift = 0
    while True:
        if p >= len(buf) or shift > 63:
            raise ValueError("a RAR5 header holds an integer that runs past its end")
        byte = buf[p]
        p += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            return value, p


class _Block:
    """One RAR5 block header: `buf` holds it from its CRC field on, `pos` is where it lies in the archive."""

    def __init__(self, buf: bytes, pos: int, url: str):
        size, p = _vint(buf, 4)
        end = p + size
        if len(buf) < end or zlib.crc32(buf[4:end]) != struct.unpack("<I", buf[:4])[0]:
            raise ValueError(f"{url}: the RAR5 block header at byte {pos} fails its CRC32")
        self.pos, self.length = pos, end
        self.type, p = _vint(buf, p)
        self.flags, p = _vint(buf, p)
        extra = self.packed = 0
        if self.flags & 1:
            extra, p = _vint(buf, p)
        if self.flags & 2:
            self.packed, p = _vint(buf, p)
        self.data = pos + end                       # where the block's data area starts
        self.body, self.extra = buf[p:end - extra], buf[end - extra:end]
        self.name: str | None = None
        if self.type in (FILE, SERVICE):
            b, p = self.body, 0
            self.file_flags, p = _vint(b, p)
            self.size, p = _vint(b, p)
            _, p = _vint(b, p)                      # attributes
            if self.file_flags & 2:
                p += 4                              # mtime
            self.crc: int | None = None
            if self.file_flags & 4:
                if len(b) < p + 4:
                    raise ValueError(f"{url}: the RAR5 file header at byte {pos} ends before its fields do")
                self.crc = struct.unpack("<I", b[p:p + 4])[0]
                p += 4
            self.compression, p = _vint(b, p)
            _, p = _vint(b, p)                      # host OS
            n, p = _vint(b, p)
            self.name = b[p:p + n].decode("utf-8", "replace")

    def records(self) -> dict[int, bytes]:
        """The extra area's records by type."""
        out: dict[int, bytes] = {}
        p = 0
        while p < len(self.extra):
            size, q = _vint(self.extra, p)
            kind, r = _vint(self.extra, q)
            out[kind] = self.extra[r:q + size]
            p = q + size
        return out


def _block(fh, pos: int, url: str) -> _Block:
    fh.seek(pos)
    start = fh.read(7)                              # the CRC and the header's size, at most 3 bytes
    if len(start) < 7:
        raise ValueError(f"{url}: the archive ends inside the RAR5 block header at byte {pos}")
    size, p = _vint(start, 4)
    fh.seek(pos)
    return _Block(fh.read(p + size), pos, url)


def _quick(fh, main: _Block, url: str) -> list[_Block] | None:
    """The archive's blocks from its quick open record (copies of the headers, kept at the archive's end), or
    None when it has none or the copies do not account for every byte between the main header and the record."""
    locator = main.records().get(1)
    if locator is None:
        return None
    flags, p = _vint(locator, 0)
    offset = _vint(locator, p)[0] if flags & 1 else 0
    if offset == 0:
        return None
    record = _block(fh, main.pos + offset, url)
    if record.type != SERVICE or record.name != "QO":
        return None
    fh.seek(record.data)
    data = fh.read(record.packed)
    blocks: list[_Block] = []
    p = 0
    while p < len(data):
        size, q = _vint(data, p + 4)
        end = q + size
        if end > len(data) or zlib.crc32(data[p + 4:end]) != struct.unpack("<I", data[p:p + 4])[0]:
            raise ValueError(f"{url}: an entry of the RAR5 quick open record fails its CRC32")
        _, q = _vint(data, q)                       # flags
        back, q = _vint(data, q)                    # the header lies this far before the record
        length, q = _vint(data, q)
        blocks.append(_Block(data[q:q + length], record.pos - back, url))
        p = end
    blocks.sort(key=lambda b: b.pos)
    at = main.data
    for b in blocks:
        if b.pos != at:
            return None                             # a header the record does not hold: walk instead
        at = b.data + b.packed
    return blocks if at == record.pos else None


def _members(fh, url: str) -> dict[str, _Block]:
    """The archive's files by name."""
    size = fh.seek(0, 2)
    fh.seek(0)
    magic = fh.read(8)
    if magic != SIGNATURE:
        older = " (a RAR 4 archive, which this snippet does not read)" if magic[:7] == b"Rar!\x1a\x07\x00" else ""
        raise ValueError(f"{url}: not a RAR 5.0 archive{older}: it starts {magic!r}")
    main = _block(fh, 8, url)
    if main.type == CRYPT:
        raise ValueError(f"{url}: the archive's headers are encrypted")
    if main.type != MAIN:
        raise ValueError(f"{url}: the RAR5 signature is followed by a block of type {main.type}, not the main header")
    try:
        blocks = _quick(fh, main, url)
    except ValueError:
        blocks = None                               # a damaged record: the headers themselves are read instead
    if blocks is None:
        blocks, pos = [], main.data
        while pos < size:
            b = _block(fh, pos, url)
            if b.type == END:
                break
            blocks.append(b)
            pos = b.data + b.packed
    return {b.name: b for b in blocks if b.type == FILE and b.name is not None and not b.file_flags & 1}


# -- the RAR 5.0 compression

def _table(lengths: list[int], where: str) -> tuple[list[int], int]:
    """A canonical Huffman code as a lookup over its longest code's bits: entry = symbol << 4 | code length,
    0 where no code leads."""
    width = max(lengths, default=0)
    look = [0] * (1 << width)
    code = last = 0
    for n, symbol in sorted((n, s) for s, n in enumerate(lengths) if n):
        code <<= n - last
        last = n
        if code >> n:
            raise ValueError(f"{where}: the RAR data are corrupt (a Huffman table has too many codes)")
        span = 1 << (width - n)
        look[code * span:(code + 1) * span] = [symbol << 4 | n] * span
        code += 1
    return look, width


def _unfilter(kind: int, channels: int, block: bytes, where: str) -> bytes:
    if kind != 0:
        name = {1: "x86 E8", 2: "x86 E8/E9", 3: "ARM"}.get(kind, f"type {kind}")
        raise ValueError(f"{where}: the RAR data use the {name} filter (for executable code); this snippet "
                         "undoes the delta filter only")
    src = np.frombuffer(block, np.uint8)
    out = np.empty(len(src), np.uint8)
    at = 0
    for c in range(channels):                       # each channel's bytes are stored together, as differences
        n = len(range(c, len(src), channels))
        out[c::channels] = np.negative(np.cumsum(src[at:at + n], dtype=np.uint8))
        at += n
    return out.tobytes()


def _unpack(packed: bytes, whole: bool, where: str) -> bytes:
    """What RAR 5.0 compressed data unpack to. With `whole`, `packed` is all of a member's data and the result
    all of the member; without, `packed` is its start and the result is as much of the member's start as it
    surely gives (nothing, when a filter covers it)."""
    data = packed + bytes(8)
    nbits = len(packed) * 8 - (0 if whole else MARGIN)
    corrupt = ValueError(f"{where}: the RAR data are corrupt")
    pos = 0                                         # in bits
    out = bytearray()
    filters: list[tuple[int, int, int, int]] = []   # kind, start, length, channels
    old = [0, 0, 0, 0]                              # the last distances, newest first
    last_length = 0
    look: list[int] = []
    shift = mask = 0
    dd = ldd = rd = (look, 0)
    block_end = stop = 0
    last = False

    def bits(n: int) -> int:
        nonlocal pos
        i = pos >> 3
        value = (int.from_bytes(data[i:i + 5], "big") >> (40 - (pos & 7) - n)) & ((1 << n) - 1)
        pos += n
        return value

    def symbol(table: tuple[list[int], int]) -> int:
        nonlocal pos
        i = pos >> 3
        e = table[0][(int.from_bytes(data[i:i + 4], "big") >> (32 - (pos & 7) - table[1])) & ((1 << table[1]) - 1)]
        if not e:
            raise corrupt
        pos += e & 15
        return e >> 4

    def length_of(slot: int) -> int:
        if slot < 8:
            return slot + 2
        extra = (slot >> 2) - 1
        return 2 + ((4 | (slot & 3)) << extra) + bits(extra)

    def number() -> int:                            # a filter's start or length: 1 to 4 bytes, low byte first
        value = 0
        for k in range(bits(2) + 1):
            value |= bits(8) << (8 * k)
        return value

    while True:
        if pos >= stop:
            if block_end > nbits:                   # the block goes on past the bytes given
                if whole:
                    raise ValueError(f"{where}: the RAR data end inside a block")
                break
            if last:
                break
            pos = (pos + 7) & ~7                    # a block header starts on a byte
            flags, check = bits(8), bits(8)
            count = ((flags >> 3) & 3) + 1
            size = 0
            for k in range(count):
                size |= bits(8) << (8 * k)
            if count == 4 or check != (0x5A ^ flags ^ size ^ (size >> 8) ^ (size >> 16)) & 0xFF:
                if whole or pos <= nbits:
                    raise corrupt
                break
            block_end = pos + (size - 1) * 8 + (flags & 7) + 1
            last = bool(flags & 0x40)
            if flags & 0x80:                        # new Huffman tables, their code lengths Huffman coded too
                lengths: list[int] = []
                while len(lengths) < BC:
                    n = bits(4)
                    if n == 15 and (zeros := bits(4)):
                        lengths.extend([0] * (zeros + 2))
                    else:
                        lengths.append(n)
                bd = _table(lengths[:BC], where)
                lengths = []
                while len(lengths) < NC + DC + LDC + RC:
                    s = symbol(bd)
                    if s < 16:
                        lengths.append(s)
                    else:
                        n = bits(3) + 3 if s in (16, 18) else bits(7) + 11
                        if s < 18 and not lengths:
                            raise corrupt
                        lengths.extend([lengths[-1] if s < 18 else 0] * n)
                look, width = _table(lengths[:NC], where)
                shift, mask = 32 - width, (1 << width) - 1
                dd = _table(lengths[NC:NC + DC], where)
                ldd = _table(lengths[NC + DC:NC + DC + LDC], where)
                rd = _table(lengths[NC + DC + LDC:NC + DC + LDC + RC], where)
            elif not look:
                raise corrupt
            stop = min(block_end, nbits)
            continue
        i = pos >> 3
        e = look[(int.from_bytes(data[i:i + 4], "big") >> (shift - (pos & 7))) & mask]
        if not e:
            raise corrupt
        pos += e & 15
        s = e >> 4
        if s < 256:
            out.append(s)
            continue
        if s >= 262:                                # a match: its length, then its distance
            length = length_of(s - 262)
            slot = symbol(dd)
            if slot < 4:
                distance = slot + 1
            else:
                extra = (slot >> 1) - 1
                distance = 1 + ((2 | (slot & 1)) << extra)
                if extra < 4:
                    distance += bits(extra)
                else:
                    if extra > 4:
                        distance += bits(extra - 4) << 4
                    distance += symbol(ldd)
            length += (distance > 0x100) + (distance > 0x2000) + (distance > 0x40000)
            old = [distance, old[0], old[1], old[2]]
            last_length = length
        elif s == 256:                              # a filter over bytes yet to come
            start, n = number(), number()
            kind = bits(3)
            filters.append((kind, len(out) + start, n, bits(5) + 1 if kind == 0 else 0))
            continue
        elif s == 257:                              # the last match again
            if not last_length:
                continue
            length, distance = last_length, old[0]
        else:                                       # one of the last four distances, with a new length
            distance = old.pop(s - 258)
            old.insert(0, distance)
            length = last_length = length_of(symbol(rd))
        have = len(out)
        if not 0 < distance <= have:
            raise corrupt
        if length <= distance:
            out += out[have - distance:have - distance + length]
        else:
            out += (out[have - distance:] * (length // distance + 1))[:length]
    if not whole:
        return bytes(out[:min([start for _, start, _, _ in filters] + [len(out)])])
    done = 0
    for kind, start, n, channels in filters:        # in order and apart, as unrar applies them
        if 0 < n <= FILTER_MAX and start >= done and start + n <= len(out):
            out[start:start + n] = _unfilter(kind, channels, bytes(out[start:start + n]), where)
            done = start + n
    return bytes(out)


# -- NRRD

class _Header:
    """What an NRRD header says of a 3D volume: its size, how its values are stored, its voxel size."""

    def __init__(self, data: bytes, end: int, where: str):
        fields: dict[str, str] = {}
        for line in data[:end].decode("utf-8", "replace").splitlines()[1:]:
            if line.startswith("#") or ":=" in line.split(": ")[0]:
                continue                            # a comment or a `key:=value` pair
            name, colon, value = line.partition(":")
            if colon:
                fields[name.strip().lower()] = value.strip()
        self.fields = fields
        try:
            sizes = [int(s) for s in fields["sizes"].split()]
            dimension = int(fields["dimension"])
        except (KeyError, ValueError):
            raise ValueError(f"{where}: the NRRD header has no readable `dimension` and `sizes`") from None
        if dimension != 3 or len(sizes) != 3 or min(sizes) < 1:
            raise ValueError(f"{where}: NRRD dimension {dimension}, sizes {sizes}; this snippet reads one 3D volume, "
                             "sizes `nx ny nz`")
        self.shape = (sizes[2], sizes[1], sizes[0])     # NRRD's first axis (x) varies fastest
        code = DTYPE.get(fields.get("type", "").lower())
        if code is None:
            raise ValueError(f"{where}: NRRD type {fields.get('type')!r}; this snippet reads integers of 8 to 32 "
                             "bits, float and double")
        order = {"little": "<", "big": ">"}.get(fields.get("endian", "").lower())
        if code[1] != "1" and order is None:
            raise ValueError(f"{where}: NRRD type {fields['type']!r} needs `endian: little` or `big`, got "
                             f"{fields.get('endian')!r}")
        self.stored = np.dtype(code if code[1] == "1" else order + code)
        self.encoding = fields.get("encoding", "").lower()
        if self.encoding not in ("raw", "gzip", "gz"):
            raise ValueError(f"{where}: NRRD encoding {fields.get('encoding')!r}; this snippet reads raw and gzip")
        for name in ("data file", "datafile", "line skip", "lineskip", "byte skip", "byteskip"):
            if fields.get(name, "0") != "0":
                raise ValueError(f"{where}: NRRD field {name!r} = {fields[name]!r} is not supported; this snippet "
                                 "reads data that follow the header directly")
        self.voxel_size_nm = self._voxel(where)

    def _voxel(self, where: str) -> dict[str, float] | None:
        """The length of each axis's step, when the header gives both the steps and their unit."""
        f = self.fields
        if "space directions" in f:
            vectors = VECTOR.findall(f["space directions"])
            if len(vectors) != 3:
                raise ValueError(f"{where}: space directions {f['space directions']!r} are not three vectors: an "
                                 "axis that is not spatial (channels) is not read by this snippet")
            steps = [sum(float(v) ** 2 for v in vector) ** 0.5 for vector in vectors]
            units = re.findall(r'"([^"]*)"', f.get("space units", ""))
        elif "spacings" in f:
            try:
                steps = [float(v) for v in f["spacings"].split()]
            except ValueError:
                return None
            units = re.findall(r'"([^"]*)"', f.get("units", ""))
        else:
            return None
        scale = [UNITS_NM.get(u.strip().lower()) for u in units]
        if len(steps) != 3 or len(scale) != 3 or None in scale or not all(0 < s < float("inf") for s in steps):
            return None
        return {axis: steps[k] * scale[k] for k, axis in enumerate("xyz")}


def _header_end(data: bytes) -> tuple[int, int] | None:
    """Where the NRRD header's text ends and where the data start, or None when its blank line is not in `data`."""
    ends = [(i, i + len(sep)) for sep in (b"\n\n", b"\r\n\r\n") if (i := data.find(sep)) >= 0]
    return min(ends) if ends else None


class _Volume:
    def __init__(self, io: IO, url: str, block: _Block):
        self._io, self._url, self._block = io, url, block
        self._where = where = f"{url} member {block.name!r}"
        self._stored = block.compression >> 7 & 7 == 0
        if block.flags & 0x18:
            raise ValueError(f"{where}: the member continues in another volume of the archive")
        if 1 in block.records():
            raise ValueError(f"{where}: the member is encrypted")
        if not self._stored and (block.compression & 0x3F or block.compression & 0x40 or block.file_flags & 8):
            raise ValueError(f"{where}: the member is compressed with algorithm version {block.compression & 0x3F}"
                             f"{', solid' if block.compression & 0x40 else ''}"
                             f"{', of unknown size' if block.file_flags & 8 else ''}; this snippet unpacks "
                             "RAR 5.0 data (version 0) of a member that does not depend on the ones before it")
        with io.open(url) as fh:
            fh.seek(block.data)
            start = fh.read(min(block.packed, START))
        if not self._stored:
            try:
                start = _unpack(start, len(start) == block.packed, where)
            except ValueError:
                if len(start) == block.packed:
                    raise
                start = b""                         # the start read ends where it cannot be told from damage
        if start[:7] != b"NRRD000" and len(start) >= 7:
            raise ValueError(f"{where}: not an NRRD file: it starts {start[:8]!r}")
        if _header_end(start) is None and len(start) < block.size:
            start = self._member()                  # a header longer than the start read
        ends = _header_end(start)
        if start[:7] != b"NRRD000" or ends is None:
            raise ValueError(f"{where}: no NRRD header with data after it (a blank line ends the header)")
        head = _Header(start, ends[0], where)
        self._head, self._offset = head, ends[1]
        self._ranged = self._stored and head.encoding == "raw"
        self._data: np.ndarray | None = None
        self.axes = "zyx"
        self.shape = head.shape
        self.dtype = head.stored.newbyteorder("=")
        self.voxel_size_nm = head.voxel_size_nm
        self.access = "plane" if self._ranged else "file"

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in "zyx")
        if not self._ranged:
            return self._volume()[idx]
        nz = self.shape[0]
        if not isinstance(idx[0], slice):
            return self._plane(range(nz)[idx[0]], idx[1], idx[2])   # IndexError when out of range, like numpy
        planes = [self._plane(z, idx[1], idx[2]) for z in range(nz)[idx[0]]]
        if not planes:
            return np.empty((0,) + np.empty(self.shape[1:], self.dtype)[idx[1:]].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, z: int, ysel: int | slice, xsel: int | slice) -> np.ndarray:
        """Plane z of a stored member with raw encoding: only the rows asked for are read."""
        _, ny, nx = self.shape
        rows = range(ny)[ysel] if isinstance(ysel, slice) else range(range(ny)[ysel], range(ny)[ysel] + 1)
        if len(rows) == 0:
            return np.empty((ny, nx), self.dtype)[ysel, xsel]
        low, high = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        row = nx * self._head.stored.itemsize
        with self._io.open(self._url) as fh:
            fh.seek(self._block.data + self._offset + (z * ny + low) * row)
            data = fh.read((high - low) * row)
        if len(data) != (high - low) * row:
            raise ValueError(f"{self._where}: the member ends before plane {z} does")
        part = np.frombuffer(data, self._head.stored).reshape(high - low, nx)
        ypart = slice(rows.start - low, rows.stop - low if rows.stop >= low else None, rows.step)
        return part[ypart if isinstance(ysel, slice) else 0][..., xsel].astype(self.dtype, copy=False)

    def _member(self) -> bytes:
        """The whole member, unpacked and checked against the CRC32 its RAR header states."""
        b = self._block
        with self._io.open(self._url) as fh:
            fh.seek(b.data)
            data = fh.read(b.packed)
        if len(data) != b.packed:
            raise ValueError(f"{self._where}: the archive ends inside the member")
        if not self._stored:
            data = _unpack(data, True, self._where)
        if len(data) != b.size or (b.crc is not None and zlib.crc32(data) != b.crc):
            raise ValueError(f"{self._where}: the member read is {len(data)} bytes with CRC32 "
                             f"{zlib.crc32(data):08x}; its RAR header states {b.size} bytes"
                             + (f" and {b.crc:08x}" if b.crc is not None else ""))
        return data

    def _volume(self) -> np.ndarray:
        if self._data is None:
            head = self._head
            count = head.shape[0] * head.shape[1] * head.shape[2] * head.stored.itemsize
            body = memoryview(self._member())[self._offset:]
            if head.encoding != "raw":
                body = zlib.decompressobj(31).decompress(body, count + 1)   # gzip; bounded, whatever the file claims
            if len(body) != count:
                raise ValueError(f"{self._where}: the data are {'more than ' if len(body) > count else ''}"
                                 f"{len(body)} bytes, not the {count} of a {head.stored.name} volume {head.shape}")
            self._data = np.frombuffer(body, head.stored).reshape(head.shape).astype(self.dtype, copy=False)
        return self._data


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1 or "::" in src.urls[0].split("://", 1)[-1]:
        raise ValueError("urls must be the one plain url of the RAR archive; the member is named by params.member, "
                         f"not by <url>::<member>, got {list(src.urls)}")
    url = src.urls[0]
    with io.open(url) as fh:
        members = _members(fh, url)
    name = src.params.get("member")
    if not isinstance(name, str) or name not in members:
        offered = sorted(n for n in members if n.lower().endswith(".nrrd")) or sorted(members)
        raise ValueError(f"params.member must be the full name of one NRRD member of the archive, got {name!r}; "
                         f"{url} holds {offered}")
    return _Volume(io, url, members[name])
