"""BMP and PNG pictures that are members of one RAR 4 archive (the format of RAR 1.5 to 4.x,
`Rar!\\x1a\\x07\\x00`), chosen by a glob over the member names: one picture per z plane, ordered by member name
with runs of digits as numbers (`zcyx` for RGB, `zyx` for grey). The archive is at a plain url, is a member of a
zip (`<zip>::<member>`), or is the one .rar member of a zip given by its plain url. With `values` the array is a
label: each mask's stored values mapped to ids, a value the mapping lacks raising with what the mask holds. With
`images` the planes are paired by file name with the pictures of another folder and checked against their sizes.

No dependency on the allowlist reads RAR and a snippet runs no subprocess, so the format is read here: the block
headers (`_entries`; a RAR 4 archive has no directory, its members are found by walking from header to header),
the decompression of a member (`_unpack`: the LZ77 and Huffman coding of RAR 3 and 4, unpack version 29) and the
filters RAR lays over pictures before it packs them (`_delta`, `_rgb`, `_audio`), written from the format's
public description and checked against the CRC-32 that the archive keeps of every member.
"""
import re
import struct
import zlib
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Callable, NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SHOWN = 6                   # names or values quoted per group in an error
FOLDERS = 40                # folders or kinds quoted in an error
TEXTS = 3                   # text members quoted in the listing of an archive
TEXT_BYTES = 4096           # the longest text member that is unpacked for it
TEXT_SHOWN = 700            # characters quoted of one
HEAD = 14 + 124 + 1024      # a BMP's file header, its longest info header and a palette of 256 colours
PNG = b"\x89PNG\r\n\x1a\n"
ZIP = b"PK\x03\x04"
Region = dict[str, int | slice]

RAR4 = b"Rar!\x1a\x07\x00"
RAR5 = b"Rar!\x1a\x07\x01\x00"
MAIN, FILE, END = 0x73, 0x74, 0x7B
STORED = 0x30               # the method byte of a member kept as it is; 0x31 ... 0x35 are compressed
NC, DC, LDC, RC, BC = 299, 60, 17, 28, 20       # symbols of the literal/length, distance, low distance, repeat
HUFF = NC + DC + LDC + RC                       # length and code length alphabets of unpack version 29
BAD = 0xFFF1                # table entry of a bit pattern no code has: a symbol out of every alphabet, 1 bit
LDECODE = (0, 1, 2, 3, 4, 5, 6, 7, 8, 10, 12, 14, 16, 20, 24, 28, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192,
           224)
LBITS = (0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5)
SDDECODE = (0, 4, 8, 16, 32, 64, 128, 192)
SDBITS = (2, 2, 3, 4, 5, 6, 6, 6)
DELTA, PICTURE, AUDIO = "the delta filter", "the 24-bit picture filter", "the audio filter"
# RAR 3 writes a filter as a program for its virtual machine. Its own unpacker runs none of them: it knows the six
# programs RAR writes by their length and CRC-32 and undoes them in C. So does this snippet, for the three that pictures get.
PROGRAMS = {(29, 0x0E06077D): DELTA, (149, 0x1C2C5DC8): PICTURE,
            (53, 0xAD576887): "the x86 program filter (E8)", (57, 0x3CD7E57E): "the x86 program filter (E8/E9)",
            (120, 0x3769893F): "the Itanium program filter", (216, 0xBC85E701): AUDIO}
DDECODE: list[int] = []     # the first distance of each of the 60 distance slots, and the bits that follow it
DBITS: list[int] = []
for _n, _count in enumerate((4, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 14, 0, 12)):
    for _ in range(_count):
        DBITS.append(_n)
        DDECODE.append(DDECODE[-1] + (1 << DBITS[-2]) if DDECODE else 0)



class _Filters:
    """The filters of one member while it is unpacked."""

    def __init__(self) -> None:
        self.programs: list[str] = []       # the filter programs seen, by what they are
        self.lengths: list[int] = []        # the block length each was last used with
        self.last = 0                       # the program of the filter announced last
        self.pending: list[tuple[int, int, str, list[int]]] = []    # start, length, program, registers of a block


class _Entry(NamedTuple):
    """One file of an archive, from its file header."""
    name: str               # folders divided by /
    offset: int             # of its packed data in the archive
    packed: int
    size: int               # unpacked
    crc: int                # CRC-32 of the unpacked data
    method: int             # 0x30 stored, 0x31 ... 0x35 compressed
    refused: str            # why this snippet cannot unpack it, "" when it can


def _name(raw: bytes, coded: bool) -> str:
    """A member's name from its header: plain bytes, or RAR's packed UTF-16 behind a zero byte."""
    plain, _, packed = raw.partition(b"\0")
    if coded and packed:
        try:
            units, p, high = bytearray(), 1, packed[0]
            flags = left = 0
            while p < len(packed):
                if not left:
                    flags, left, p = packed[p], 8, p + 1
                    continue
                left -= 2
                how = flags >> left & 3
                if how == 0:
                    units += bytes((packed[p], 0))
                    p += 1
                elif how == 1:
                    units += bytes((packed[p], high))
                    p += 1
                elif how == 2:
                    units += packed[p:p + 2]
                    p += 2
                else:
                    count = packed[p]
                    p += 1
                    add = 0
                    if count & 0x80:
                        add, p = packed[p], p + 1
                    for _ in range((count & 0x7F) + 2):
                        at = len(units) // 2
                        units += bytes(((plain[at] + add) & 0xFF, high if count & 0x80 else 0))
            name = units.decode("utf-16-le", "replace")
        except IndexError:
            name = plain.decode("latin-1")
    else:
        try:
            name = plain.decode("utf-8")
        except UnicodeDecodeError:
            name = plain.decode("latin-1")
    return name.replace("\\", "/")


def _entries(path: Path, url: str) -> list[_Entry]:
    """The files (not the directories) of the RAR 4 archive at `path`, in archive order, from its block headers.
    No member's data is read."""
    files: list[_Entry] = []
    solid = False
    with open(path, "rb") as fh:
        first = fh.read(8)
        if not first.startswith(RAR4):
            what = "a RAR 5 archive, which this snippet does not read (the catalog's rar5 snippets do)" \
                if first == RAR5 else "not a RAR archive"
            raise ValueError(f"{url} is {what}; its first bytes: {first!r}")
        p = len(RAR4)
        while True:
            fh.seek(p)
            head = fh.read(512)
            if not head and files:
                return files                                    # older archives have no end block
            if len(head) < 7:
                raise ValueError(f"{url}: the archive ends at byte {p} inside a block header (truncated)")
            crc, kind, flags, size = struct.unpack_from("<HBHH", head)
            if size > len(head):
                head += fh.read(size - len(head))
            if size < 7 or len(head) < size:
                raise ValueError(f"{url}: the block header at byte {p} states {size} bytes (corrupted or truncated "
                                 "archive)")
            head = head[:size]
            if kind in (MAIN, FILE) and zlib.crc32(head[2:]) & 0xFFFF != crc:
                raise ValueError(f"{url}: the header at byte {p} fails its checksum (corrupted archive, or "
                                 "encrypted headers)")
            data = 0
            if kind == END:
                return files
            if kind == MAIN:
                solid = bool(flags & 0x08)
                if flags & 0x80:
                    raise ValueError(f"{url}: the archive's headers are encrypted; this snippet reads no password")
                if flags & 0x01:
                    raise ValueError(f"{url} is one volume of a multi-volume archive, which this snippet does not "
                                     "read")
            elif kind == FILE:
                if size < 32:
                    raise ValueError(f"{url}: the file header at byte {p} has {size} bytes")
                data, unpacked, _, member_crc, _, version, method, length, _ = struct.unpack_from("<IIBIIBBHI", head, 7)
                q = 32
                if flags & 0x100:                               # sizes of 4 GiB and more
                    high_packed, high_unpacked = struct.unpack_from("<II", head, q)
                    data, unpacked, q = data | high_packed << 32, unpacked | high_unpacked << 32, q + 8
                refused = ""
                if flags & 0x03:
                    refused = "it continues in another volume"
                elif flags & 0x04:
                    refused = "it is encrypted; this snippet reads no password"
                elif method == STORED:
                    if data != unpacked:
                        refused = f"it is stored, but as {data} bytes for {unpacked}"
                elif not STORED < method <= 0x35:
                    refused = f"compression method 0x{method:02x}"
                elif version != 29:
                    refused = (f"it is packed for unpack version {version} (RAR {version // 10}.{version % 10}); "
                               "this snippet unpacks version 29, which RAR 3 and 4 write")
                elif solid or flags & 0x10:
                    refused = "the archive is solid (a member is packed against the ones before it)"
                if flags & 0xE0 != 0xE0:                        # not a directory
                    files.append(_Entry(_name(head[q:q + length], bool(flags & 0x200)), p + size, data, unpacked,
                                        member_crc, method, refused))
            elif flags & 0x8000:                                # any other block that carries data
                if size < 11:
                    raise ValueError(f"{url}: the block header at byte {p} has {size} bytes")
                data = struct.unpack_from("<I", head, 7)[0]
            p += size + data


def _table(lengths: list[int], fail: Callable[[str], Exception]) -> tuple[list[int], int]:
    """(table, bits): the canonical Huffman code of these code lengths as a table over the next `bits` bits of
    the stream (first bit highest), each entry `symbol << 4 | code length`."""
    bits = max(lengths)
    size = 1 << bits
    table = [BAD] * size
    pos = 0
    for symbol in sorted(range(len(lengths)), key=lengths.__getitem__):     # by length, then by symbol
        n = lengths[symbol]
        if n:
            span = 1 << (bits - n)
            table[pos:pos + span] = [symbol << 4 | n] * span
            pos += span
    if pos > size:
        raise fail("a Huffman table of the packed data is over-subscribed")
    return table, bits


def _read_tables(src: bytes, bit: int, old: list[int], fail: Callable[[str], Exception]) -> tuple[tuple, int]:
    """The four Huffman tables of the block that starts at the next whole byte from bit `bit` of `src`, and the
    bit behind them. `old` holds the code lengths of the block before, which the new ones are stated against."""
    pos = bit + (-bit & 7)

    def bits(n: int) -> int:
        nonlocal pos
        at = pos >> 3
        if at + 4 > len(src):
            raise fail("the packed data ends inside a block's Huffman tables")
        value = int.from_bytes(src[at:at + 4], "big") >> (32 - (pos & 7) - n) & ((1 << n) - 1)
        pos += n
        return value

    def symbol(table: tuple[list[int], int]) -> int:
        nonlocal pos
        codes, n = table
        e = codes[bits(n)]
        pos -= n - (e & 15)
        return e >> 4

    if bits(1):
        raise fail("a block is packed with PPMd (RAR's text compression), which this snippet does not unpack")
    if not bits(1):
        old[:] = [0] * HUFF
    pre: list[int] = []
    while len(pre) < BC:
        n = bits(4)
        if n == 15:
            zeros = bits(4)
            pre.extend([0] * (zeros + 2) if zeros else [15])
        else:
            pre.append(n)
    code = _table(pre[:BC], fail)
    lengths: list[int] = []
    while len(lengths) < HUFF:
        n = symbol(code)
        if n < 16:
            lengths.append((n + old[len(lengths)]) & 15)
        elif n < 18:
            if not lengths:
                raise fail("the code lengths start with a repeat")
            lengths.extend([lengths[-1]] * (bits(3) + 3 if n == 16 else bits(7) + 11))
        elif n < 20:
            lengths.extend([0] * (bits(3) + 3 if n == 18 else bits(7) + 11))
        else:
            raise fail("a code length symbol that no code has")
    del lengths[HUFF:]
    old[:] = lengths
    return (_table(lengths[:NC], fail), _table(lengths[NC:NC + DC], fail),
            _table(lengths[NC + DC:NC + DC + LDC], fail), _table(lengths[NC + DC + LDC:], fail)), pos


def _number(take: Callable[[int], int]) -> int:
    """One number of a filter's description, in the coding of RAR's virtual machine."""
    kind = take(2)
    if kind == 0:
        return take(4)
    if kind == 1:
        high = take(4)
        return high << 4 | take(4) if high else 0xFFFFFF00 | take(8)
    return take(16) if kind == 2 else take(32)


def _filter(src: bytes, bit: int, at: int, state: _Filters, fail: Callable[[str], Exception]) -> int:
    """Read the filter that is described from bit `bit` of `src`, announced when `at` bytes were unpacked, into
    `state.pending`; returns the bit behind the description."""
    def byte(b: int) -> int:
        return (src[b >> 3] << 8 | src[(b >> 3) + 1]) >> (8 - (b & 7)) & 0xFF

    if (bit >> 3) + 4 > len(src):
        raise fail("the packed data ends inside a filter's description")
    first, bit = byte(bit), bit + 8
    length = (first & 7) + 1
    if length == 7:
        length, bit = byte(bit) + 7, bit + 8
    elif length == 8:
        length, bit = byte(bit) << 8 | byte(bit + 8), bit + 16
    if not length or (bit >> 3) + length + 24 > len(src):
        raise fail("the packed data ends inside a filter's description")
    total = length * 8
    value = int.from_bytes(src[bit >> 3:(bit >> 3) + length + 1], "big") >> (8 - (bit & 7)) & ((1 << total) - 1)
    pos = 0

    def take(n: int) -> int:
        nonlocal pos
        pos += n
        if pos > total:
            raise fail("a filter's description is longer than it states")
        return value >> (total - pos) & ((1 << n) - 1)

    if first & 0x80:                        # the program is named: 0 forgets them all, n is program n - 1
        which = _number(take)
        if which:
            which -= 1
        else:
            state.programs.clear()
            state.lengths.clear()
    else:
        which = state.last                  # the program of the filter before
    if which > len(state.programs):
        raise fail(f"a filter names program {which} of {len(state.programs)}")
    state.last = which
    new = which == len(state.programs)
    if new:
        state.programs.append("")
        state.lengths.append(0)
    start = _number(take) + (258 if first & 0x40 else 0)
    if first & 0x20:
        state.lengths[which] = _number(take)
    registers = [0] * 7
    registers[4] = state.lengths[which]     # without a length of its own: that of the program's last block
    if first & 0x10:
        mask = take(7)
        for r in range(7):
            if mask & 1 << r:
                registers[r] = _number(take)
    if new:                                 # the program itself, which RAR's own unpacker also only recognises
        count = _number(take)
        if not 0 < count < 0x10000:
            raise fail(f"a filter program of {count} bytes")
        program = bytes(take(8) for _ in range(count))
        state.programs[which] = PROGRAMS.get((count, zlib.crc32(program)),
                                             f"an unknown program of {count} bytes, CRC-32 {zlib.crc32(program):08x}")
    state.pending.append((at + start, registers[4], state.programs[which], registers))
    return bit + total


def _delta(block: bytes, registers: list[int], fail: Callable[[str], Exception]) -> bytes:
    """Undo RAR's delta filter: the block holds `channels` runs of differences, one per interleaved channel."""
    size, channels = len(block), registers[0]
    if not 0 < channels <= 1024:
        raise fail(f"a delta filter of {channels} channels")
    data = np.frombuffer(block, np.uint8)
    out = np.empty(size, np.uint8)
    at = 0
    for c in range(channels):
        n = len(range(c, size, channels))
        out[c::channels] = np.negative(np.cumsum(data[at:at + n], dtype=np.uint8))
        at += n
    return out.tobytes()


def _rgb(block: bytes, registers: list[int], fail: Callable[[str], Exception]) -> bytes:
    """Undo RAR's filter for 24-bit pictures: three runs of differences against a prediction from the byte before
    and the bytes one row above (a row is `registers[0] - 3` bytes), then the middle byte of each triple added to
    its neighbours."""
    size, width, first = len(block), registers[0] - 3, registers[1]
    if not (0 <= width <= size and first <= 2 and size >= 3):
        raise fail(f"a picture filter with a row of {width} bytes and first byte {first} for {size} bytes")
    out = bytearray(size)
    at = 0
    for c in range(3):
        prev = 0
        head = range(c, min(size, width + 3), 3)            # no row above yet: the byte before predicts
        for i in head:
            out[i] = prev = (prev - block[at]) & 0xFF
            at += 1
        rest = range(c + 3 * len(head), size, 3)
        for i, x in zip(rest, block[at:at + len(rest)]):
            up, corner = out[i - width], out[i - width - 3]
            pa, pb, pc = abs(up - corner), abs(prev - corner), abs(prev + up - corner - corner)
            if pa <= pb and pa <= pc:
                out[i] = prev = (prev - x) & 0xFF
            elif pb <= pc:
                out[i] = prev = (up - x) & 0xFF
            else:
                out[i] = prev = (corner - x) & 0xFF
        at += len(rest)
    a = np.frombuffer(out, np.uint8)                        # shares the bytearray
    middle = a[first + 1:size - 1:3]
    a[first:size - 2:3] += middle
    a[first + 2:size:3] += middle
    return bytes(out)


def _audio(block: bytes, registers: list[int], fail: Callable[[str], Exception]) -> bytes:
    """Undo RAR's audio filter: per interleaved channel, differences against a prediction from the byte before
    and the last three changes, whose weights are adjusted every 32 bytes to what would have predicted best."""
    size, channels = len(block), registers[0]
    if not 0 < channels <= 128:
        raise fail(f"an audio filter of {channels} channels")
    out = bytearray(size)
    at = 0
    for c in range(channels):
        prev = delta = d1 = d2 = k1 = k2 = k3 = 0
        s0 = s1 = s2 = s3 = s4 = s5 = s6 = 0
        count = 0
        places = range(c, size, channels)
        for i, x in zip(places, block[at:at + len(places)]):
            d3, d2, d1 = d2, delta - d1, delta
            byte = ((8 * prev + k1 * d1 + k2 * d2 + k3 * d3 >> 3) - x) & 0xFF
            out[i] = byte
            delta = (byte - prev + 128 & 0xFF) - 128        # the change, as a signed byte
            prev = byte
            d = (x - 256 if x > 127 else x) << 3
            s0 += abs(d)
            s1 += abs(d - d1)
            s2 += abs(d + d1)
            s3 += abs(d - d2)
            s4 += abs(d + d2)
            s5 += abs(d - d3)
            s6 += abs(d + d3)
            if not count & 0x1F:
                sums = (s0, s1, s2, s3, s4, s5, s6)
                best = sums.index(min(sums))                # the first of the smallest
                s0 = s1 = s2 = s3 = s4 = s5 = s6 = 0
                if best == 1:
                    k1 -= k1 >= -16
                elif best == 2:
                    k1 += k1 < 16
                elif best == 3:
                    k2 -= k2 >= -16
                elif best == 4:
                    k2 += k2 < 16
                elif best == 5:
                    k3 -= k3 >= -16
                elif best == 6:
                    k3 += k3 < 16
            count += 1
        at += len(places)
    return bytes(out)


UNDO: dict[str, Callable[[bytes, list[int], Callable[[str], Exception]], bytes]] = {
    DELTA: _delta, PICTURE: _rgb, AUDIO: _audio}


def _filtered(out: bytearray, state: _Filters, upto: int, fail: Callable[[str], Exception]) -> None:
    """Undo the announced filters on the unpacked bytes, in place: those of blocks that start before `upto`."""
    done = (-1, -1)
    border = 0
    for start, length, program, registers in state.pending:
        if start >= upto:
            continue
        if (start, length) != done and start < border:
            raise fail(f"the filter blocks at {done[0]} (+{done[1]}) and {start} (+{length}) overlap")
        if start + length > len(out) or length > 0x20000:
            raise fail(f"a filter block of {length} bytes at byte {start} of {len(out)}")
        undo = UNDO.get(program)
        if undo is None:
            raise fail(f"the member is packed with {program} of RAR's filters; this snippet undoes "
                       f"{sorted(UNDO)}")
        if length:
            out[start:start + length] = undo(bytes(out[start:start + length]), registers, fail)
        done, border = (start, length), start + length


def _unpack(packed: bytes, size: int, where: str, upto: int | None = None) -> bytes:
    """The `size` bytes that RAR 3 / 4 packed into `packed` (unpack version 29, LZ blocks and filters; not
    solid). With `upto`, only the member's first `upto` bytes: unpacking stops where they are complete."""

    def fail(what: str) -> ValueError:
        return ValueError(f"{where}: {what} (corrupted data, or a variant this unpacker does not know)")

    src = packed + bytes(24)                # the bit reader takes 8 bytes at a time
    limit = len(packed) + 8                 # a refill from beyond this byte has run out of the packed data
    out = bytearray()
    append, frombytes = out.append, int.from_bytes
    old = [0] * HUFF
    state = _Filters()
    target = size if upto is None else min(size, upto)
    d0 = d1 = d2 = d3 = last = bit = 0
    while True:                             # one block
        ((ld, ldn), (dd, ddn), (ldd, lddn), (rd, rdn)), bit = _read_tables(src, bit, old, fail)
        ldm, ddm, lddm, rdm = (1 << ldn) - 1, (1 << ddn) - 1, (1 << lddn) - 1, (1 << rdn) - 1
        p, nb = bit + 7 >> 3, -bit & 7      # next byte of src; bits taken from src and not consumed: the low nb of buf
        buf = src[p - 1] if nb else 0
        low = repeats = 0                   # the last low distance bits, and how often they still repeat
        again = False
        while len(out) < target:
            if nb < 64:                     # one symbol with everything behind it takes at most 64 bits
                if p > limit:
                    raise fail(f"the packed data ends after {len(out)} of {size} unpacked bytes")
                buf = (buf & ((1 << nb) - 1)) << 64 | frombytes(src[p:p + 8], "big")
                p += 8
                nb += 64
            e = ld[buf >> (nb - ldn) & ldm]
            nb -= e & 15
            symbol = e >> 4
            if symbol < 256:
                append(symbol)
                continue
            if symbol >= 271:                               # a match: length, then distance
                slot = symbol - 271
                if slot >= 28:
                    raise fail("a literal/length symbol that no code has")
                length = LDECODE[slot] + 3
                n = LBITS[slot]
                if n:
                    nb -= n
                    length += buf >> nb & ((1 << n) - 1)
                e = dd[buf >> (nb - ddn) & ddm]
                nb -= e & 15
                slot = e >> 4
                if slot >= DC:
                    raise fail("a distance symbol that no code has")
                dist = DDECODE[slot] + 1
                n = DBITS[slot]
                if slot > 9:                                # its low 4 bits have a code of their own
                    if n > 4:
                        nb -= n - 4
                        dist += (buf >> nb & ((1 << (n - 4)) - 1)) << 4
                    if repeats:
                        repeats -= 1
                        dist += low
                    else:
                        e = ldd[buf >> (nb - lddn) & lddm]
                        nb -= e & 15
                        slot = e >> 4
                        if slot == 16:
                            repeats = 15
                            dist += low
                        elif slot < 16:
                            dist += slot
                            low = slot
                        else:
                            raise fail("a low distance symbol that no code has")
                elif n:
                    nb -= n
                    dist += buf >> nb & ((1 << n) - 1)
                if dist >= 0x2000:
                    length += 1
                    if dist >= 0x40000:
                        length += 1
                d3, d2, d1, d0 = d2, d1, d0, dist
                last = length
            elif symbol == 256:                             # end of the block: new tables, or the member's end
                nb -= 1
                again = bool(buf >> nb & 1)
                break
            elif symbol == 257:                             # a filter for a block of the bytes to come
                bit = _filter(src, p * 8 - nb, len(out), state, fail)
                p, nb = bit + 7 >> 3, -bit & 7
                buf = src[p - 1] if nb else 0
                start, length = state.pending[-1][:2]
                if start < target:                          # the bytes asked for end inside its block
                    target = max(target, min(size, start + length))
                continue
            elif symbol == 258:                             # the last match again
                if not last:
                    continue
                dist, length = d0, last
            elif symbol < 263:                              # one of the four last distances, with a new length
                if symbol == 260:
                    d0, d1 = d1, d0
                elif symbol == 261:
                    d0, d1, d2 = d2, d0, d1
                elif symbol == 262:
                    d0, d1, d2, d3 = d3, d0, d1, d2
                dist = d0
                e = rd[buf >> (nb - rdn) & rdm]
                nb -= e & 15
                slot = e >> 4
                if slot >= RC:
                    raise fail("a repeat length symbol that no code has")
                length = LDECODE[slot] + 2
                n = LBITS[slot]
                if n:
                    nb -= n
                    length += buf >> nb & ((1 << n) - 1)
                last = length
            else:                                           # 263 ... 270: two bytes from a short distance
                slot = symbol - 263
                n = SDBITS[slot]
                nb -= n
                dist = SDDECODE[slot] + 1 + (buf >> nb & ((1 << n) - 1))
                d3, d2, d1, d0 = d2, d1, d0, dist
                length = last = 2
            start = len(out) - dist
            if start < 0 or not dist:
                raise fail(f"a match reaches {dist} bytes back after {len(out)} unpacked bytes")
            if dist >= length:
                out += out[start:start + length]
            else:
                out += (out[start:] * (length // dist + 1))[:length]
        bit = p * 8 - nb
        if not again:
            break
    if bit > len(packed) * 8 or len(out) < target:
        raise fail(f"the packed data ends after {len(out)} of {size} unpacked bytes")
    del out[target:]
    _filtered(out, state, target, fail)
    return bytes(out[:target if upto is None else upto])


def _member(path: Path, entry: _Entry, url: str, upto: int | None = None) -> bytes:
    """The unpacked bytes of one member, checked against the CRC-32 of its header. With `upto`, its first `upto`
    bytes only (a picture's header), which the CRC-32 of the whole cannot check."""
    where = f"{url}: member {entry.name!r}"
    if entry.refused:
        raise ValueError(f"{where} cannot be unpacked: {entry.refused}")
    with open(path, "rb") as fh:
        fh.seek(entry.offset)
        data = fh.read(entry.packed)
    if len(data) < entry.packed:
        raise ValueError(f"{where}: the archive ends inside its {entry.packed} packed bytes")
    if upto is not None:
        return data[:upto] if entry.method == STORED else _unpack(data, entry.size, where, upto)
    if entry.method != STORED:
        data = _unpack(data, entry.size, where)
    if zlib.crc32(data) != entry.crc:
        raise ValueError(f"{where}: its {len(data)} unpacked bytes fail the CRC-32 of its header (corrupted "
                         "archive, or a variant of RAR's packing this snippet does not know)")
    return data




class _Kind(NamedTuple):
    """What a member's picture is, from its header."""
    height: int
    width: int
    samples: int            # as presented: 1 grey, 2 grey and alpha, 3 red green blue, 4 with alpha
    dtype: str
    stored: str             # the file's own layout, for messages

    def kind(self) -> str:
        return f"{self.height} x {self.width} (height x width), {self.samples} sample{'s' * (self.samples > 1)} " \
               f"{self.dtype}"


_LISTED: dict[str, list[_Entry]] = {}                       # an archive's files, by its staged path
_KINDS: dict[tuple[str, int], _Kind] = {}                   # a member's picture, by archive path and offset


def _bmp(data: bytes, where: str) -> tuple[int, int, int, bool, int, np.ndarray | None]:
    """A BMP's layout from its headers: (offset of the rows, height, width, whether the first stored row is the
    top one, bits a pixel, the palette as (colours, 3) red green blue or None)."""
    if len(data) < 54:
        raise ValueError(f"{where}: a BMP of {len(data)} bytes")
    offset, header = struct.unpack_from("<II", data, 10)
    width, height, _, bits, compression = struct.unpack_from("<iiHHI", data, 18)
    if header < 40 or compression or bits not in (8, 24, 32) or width <= 0 or not height:
        raise ValueError(f"{where}: a BMP with a header of {header} bytes, {bits} bits a pixel, compression "
                         f"{compression}, {width} x {height} (width x height); this snippet reads uncompressed "
                         "BMPs (compression 0, header of 40 bytes or more) of 8 bits with a palette, 24 or 32 bits")
    palette = None
    if bits == 8:
        colours = struct.unpack_from("<I", data, 46)[0] or 256
        table = data[14 + header:14 + header + 4 * colours]
        if colours > 256 or len(table) < 4 * colours:
            raise ValueError(f"{where}: a BMP whose palette states {colours} colours")
        palette = np.frombuffer(table, np.uint8).reshape(colours, 4)[:, 2::-1]      # stored blue, green, red
    return offset, abs(height), width, height < 0, bits, palette


def _grey(palette: np.ndarray) -> bool:
    return bool((palette[:, 0] == palette[:, 1]).all() and (palette[:, 0] == palette[:, 2]).all())


def _kind(head: bytes, where: str) -> _Kind:
    """What the picture that starts with `head` is; raises unless it is a BMP or PNG this snippet reads."""
    if head[:2] == b"BM":
        _, height, width, _, bits, palette = _bmp(head, where)
        if palette is None:
            return _Kind(height, width, 3, "uint8", f"{bits}-bit BMP")
        return _Kind(height, width, 1 if _grey(palette) else 3, "uint8",
                     f"8-bit BMP with a {'grey' if _grey(palette) else 'colour'} palette")
    if head[:8] == PNG and len(head) >= 29 and head[12:16] == b"IHDR":
        width, height, depth, colour, _, _, interlace = struct.unpack_from(">IIBBBBB", head, 16)
        samples = {0: 1, 2: 3, 4: 2, 6: 4}.get(colour)
        if samples is None or depth not in (8, 16):
            raise ValueError(f"{where}: a PNG of colour type {colour} (3 is a palette) and {depth} bits a sample; "
                             "this snippet reads grey and RGB PNGs, with or without alpha, of 8 or 16 bits")
        return _Kind(height, width, samples, f"uint{depth}",
                     f"{depth}-bit {('grey', 'grey + alpha', 'RGB', 'RGBA')[samples - 1]} PNG")
    raise ValueError(f"{where} is neither a BMP nor a PNG; its first bytes: {head[:8]!r}")


def _pixels(data: bytes, kind: _Kind, where: str) -> np.ndarray:
    """The picture in `data` as (height, width) or (height, width, samples), top row first, red green blue."""
    if data[:2] == b"BM":
        offset, height, width, top, bits, palette = _bmp(data, where)
        stride = (width * bits + 31) // 32 * 4                  # rows are padded to 4 bytes
        if len(data) < offset + stride * height:
            raise ValueError(f"{where}: a BMP of {len(data)} bytes, whose {height} rows of {stride} bytes start at "
                             f"byte {offset} (truncated)")
        rows = np.frombuffer(data, np.uint8, stride * height, offset).reshape(height, stride)
        if not top:
            rows = rows[::-1]                                   # a BMP's rows are stored bottom row first
        if palette is None:
            n = bits // 8                                       # blue, green, red, and an unused byte in 32 bits
            a = rows[:, :width * n].reshape(height, width, n)[:, :, 2::-1]
        else:
            index = rows[:, :width]
            if int(index.max()) >= len(palette):
                raise ValueError(f"{where}: a pixel names colour {int(index.max())} of a palette of {len(palette)}")
            a = palette[:, 0][index] if _grey(palette) else palette[index]
    else:
        a = np.asarray(imagecodecs.png_decode(data))
    want = (kind.height, kind.width) + ((kind.samples,) if kind.samples > 1 else ())
    if a.shape != want or a.dtype != np.dtype(kind.dtype):
        raise ValueError(f"{where} decodes to shape {a.shape} {a.dtype}, its header says {want} {kind.dtype}")
    return a


def _natural(name: str) -> list:
    """Order of names with each run of digits as a number: 2.bmp before 10.bmp."""
    return [(int(t), "") if t.isdigit() else (-1, t) for t in re.split(r"(\d+)", name)]


def _stem(name: str) -> str:
    """A member's file name without folders and extension: what pairs a mask with its picture."""
    return Path(name.rpartition("/")[2]).stem


def _text(data: bytes) -> str:
    """A text member for a message: decoded, cut, control characters replaced."""
    for coding in ("utf-8-sig", "gb18030", "latin-1"):          # a deposit's notes are not always UTF-8
        try:
            text = data.decode(coding)
            break
        except UnicodeDecodeError:
            continue
    text = "".join(ch if ch.isprintable() else " " for ch in " ".join(text.split()))
    return text[:TEXT_SHOWN] + (" ... (cut)" if len(text) > TEXT_SHOWN else "")


def _offer(path: Path, url: str, entries: list[_Entry]) -> str:
    """The archive's files by folder and extension, and what its short text members say, for an error."""
    groups: dict[tuple[str, str], list[str]] = {}
    for e in entries:
        folder, _, file = e.name.rpartition("/")
        groups.setdefault((folder + "/" if folder else "", Path(file).suffix), []).append(file)
    shown = [f"'{folder}*{ext}' ({len(files)} file{'s' * (len(files) > 1)}, e.g. {min(files, key=_natural)!r})"
             for (folder, ext), files in sorted(groups.items())]
    more = f", ... ({len(shown) - FOLDERS} more)" if len(shown) > FOLDERS else ""
    offer = f"the archive's {len(entries)} files are " + ", ".join(shown[:FOLDERS]) + more
    texts = [e for e in entries if e.size <= TEXT_BYTES and (
        e.name.lower().endswith((".txt", ".md")) or "readme" in e.name.lower())]
    for e in sorted(texts, key=lambda e: _natural(e.name))[:TEXTS]:
        try:
            said = repr(_text(_member(path, e, url)))
        except ValueError as error:
            said = f"not shown ({error})"
        offer += f"; its text member {e.name!r} ({e.size} bytes) says: {said}"
    return offer


def _archive(url: str, named: object, io: IO) -> tuple[Path, str]:
    """The staged RAR archive, and the url that names it in messages. `url` is the archive's plain url, a zip
    member `<zip>::<member>`, or the plain url of a zip that holds the archive."""
    if "::" in url:
        if named is not None:
            raise ValueError(f"`archive` names the .rar member of a zip that is given by its plain url; {url} "
                             "names a member already")
        return io.fetch(url), url
    try:
        with io.open(url) as fh:
            first = fh.read(8)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as fh:
            first = fh.read(8)
    if not first.startswith(ZIP):
        if named is not None:
            raise ValueError(f"`archive` names a member of a zip, and {url} is not a zip; its first bytes: "
                             f"{first!r}")
        return io.fetch(url), url                               # _entries says what it is, if not a RAR 4 archive
    names = [n for n in io.list(url) if not n.endswith("/")]
    rars = [n for n in names if n.lower().endswith(".rar")]
    if named is None and len(rars) == 1:
        member = rars[0]
    elif named is not None and str(named) in names:
        member = str(named)
    else:
        more = f", ... ({len(names) - FOLDERS} more)" if len(names) > FOLDERS else ""
        raise ValueError(f"{url} is a zip of {len(names)} members, {len(rars)} of them .rar; "
                         + (f"`archive` {named!r} is not one of them" if named is not None else
                            "give `archive`, the member that is the RAR archive")
                         + f". Its members: {sorted(names, key=_natural)[:FOLDERS]}{more}")
    return io.fetch(f"{url}::{member}"), f"{url}::{member}"


def _mapping(values: object, samples: int, first: Callable[[], str]) -> dict[int, int]:
    """`values` as {stored value, its samples packed into one number: id}. `first` says what the first mask
    holds, for the error of a mapping that does not fit."""
    form = "a whole number" if samples == 1 else f"'{','.join('rgba'[:samples])}', {samples} numbers in quotes"
    if not isinstance(values, dict) or not values:
        raise ValueError(f"`values` maps every stored value of the masks to its id, e.g. {{0: 0, 255: 1}}; a "
                         f"stored value is {form}. {first()}")
    packed: dict[int, int] = {}
    for stored, label in values.items():
        try:
            parts = [int(p) for p in str(stored).split(",")]
        except ValueError:
            parts = []
        if len(parts) != samples or not all(0 <= p < 65536 for p in parts) or isinstance(label, bool) \
                or not isinstance(label, int) or not 0 <= label < 65536:
            raise ValueError(f"`values` entry {stored!r}: {label!r} does not fit: a stored value is {form}, an id "
                             f"a whole number from 0 to 65535. {first()}")
        key = 0
        for p in parts:
            key = key << 16 | p
        packed[key] = label
    return packed


def _pack(pixels: np.ndarray, samples: int) -> np.ndarray:
    """The samples of each pixel as one number, 16 bits a sample."""
    if samples == 1:
        return pixels.astype(np.int64)
    packed = np.zeros(pixels.shape[:-1], np.int64)
    for c in range(samples):
        packed = packed << 16 | pixels[..., c]
    return packed


def _held(pixels: np.ndarray, samples: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The distinct stored values of a picture (packed), where each pixel's is among them, and their counts."""
    return np.unique(_pack(pixels, samples), return_inverse=True, return_counts=True)


def _said(stored: np.ndarray, counts: np.ndarray, samples: int) -> str:
    """Distinct stored values with their pixel counts, the most frequent first, for an error."""
    order = np.argsort(-counts, kind="stable")[:2 * SHOWN]
    shown = []
    for i in order:
        value = int(stored[i])
        parts = [value >> 16 * (samples - 1 - c) & 0xFFFF for c in range(samples)]
        shown.append((str(parts[0]) if samples == 1 else "'" + ",".join(map(str, parts)) + "'")
                     + f" ({int(counts[i])} px)")
    text = f"{len(stored)} distinct value{'s' * (len(stored) > 1)}: " + ", ".join(shown)
    if len(stored) > len(order):
        text += f", ... ({len(stored) - len(order)} more"
        text += "; so many are a picture, not a mask of class values)" if len(stored) > 64 else ")"
    return text


class _Planes:
    """One picture per z plane, or its stored values mapped to ids."""

    voxel_size_nm = None
    access = "plane"

    def __init__(self, path: Path, url: str, chosen: list[_Entry], kind: _Kind, ids: dict[int, int] | None):
        self._path, self._url, self._chosen, self._kind, self._ids = path, url, chosen, kind, ids
        self._kept: tuple[int, np.ndarray] | None = None        # the plane read last
        if ids is not None:
            self.axes = "zyx"
            self.shape: tuple[int, ...] = (len(chosen), kind.height, kind.width)
            self.dtype = np.dtype(np.uint8 if max(ids.values()) < 256 else np.uint16)
        elif kind.samples == 1:
            self.axes = "zyx"
            self.shape = (len(chosen), kind.height, kind.width)
            self.dtype = np.dtype(kind.dtype)
        else:
            self.axes = "zcyx"
            self.shape = (len(chosen), kind.samples, kind.height, kind.width)
            self.dtype = np.dtype(kind.dtype)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k whole: (c, height, width) or (height, width)."""
        if self._kept is not None and self._kept[0] == k:
            return self._kept[1]
        entry = self._chosen[k]
        where = f"{self._url}: member {entry.name!r}"
        pixels = _pixels(_member(self._path, entry, self._url), self._kind, where)
        if self._ids is not None:
            stored, inverse, counts = _held(pixels, self._kind.samples)
            unmapped = [i for i, value in enumerate(stored) if int(value) not in self._ids]
            if unmapped:
                raise ValueError(f"{where} holds {_said(stored[unmapped], counts[unmapped], self._kind.samples)} "
                                 f"that `values` does not map; it holds "
                                 f"{_said(stored, counts, self._kind.samples)}")
            ids = np.array([self._ids[int(value)] for value in stored], self.dtype)
            plane = ids[inverse.reshape(pixels.shape[:2])]
        elif self._kind.samples == 1:
            plane = np.ascontiguousarray(pixels)
        else:
            plane = np.ascontiguousarray(np.moveaxis(pixels, 2, 0))
        self._kept = (k, plane)
        return plane

    def read(self, region: Region) -> np.ndarray:
        z, *rest = (region.get(a, slice(None)) for a in self.axes)
        within = tuple(rest)
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[int(z)])[within].copy()
        planes = [self._plane(k)[within] for k in range(self.shape[0])[z]]
        if not planes:
            return np.empty((0, *self.shape[1:]), self.dtype)[(slice(None), *within)]
        return np.stack(planes)


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    if len(src.urls) != 1:
        raise ValueError(f"this snippet reads one RAR archive and takes its members from the param `members`; got "
                         f"{len(src.urls)} urls")
    path, url = _archive(src.urls[0], params.get("archive"), io)
    entries = _LISTED.get(str(path))
    if entries is None:
        entries = _LISTED[str(path)] = _entries(path, url)

    def matches(param: str, what: str) -> list[_Entry]:
        glob = str(params.get(param) or "").replace("\\", "/")
        found = sorted((e for e in entries if glob and fnmatchcase(e.name, glob)), key=lambda e: _natural(e.name))
        if not found:
            raise ValueError(f"{url}: " + (f"`{param}` {glob!r} matches no file" if glob else f"give `{param}`, a "
                             f"glob over the member names that chooses {what}") + f"; {_offer(path, url, entries)}")
        for e in found:
            if e.refused:
                raise ValueError(f"{url}: member {e.name!r} cannot be unpacked: {e.refused}")
        return found

    def kind(e: _Entry) -> _Kind:
        known = _KINDS.get((str(path), e.offset))
        if known is None:
            known = _KINDS[str(path), e.offset] = _kind(_member(path, e, url, HEAD), f"{url}: member {e.name!r}")
        return known

    chosen = matches("members", "the BMP or PNG pictures")
    kinds: dict[str, list[str]] = {}
    for e in chosen:
        kinds.setdefault(kind(e).kind(), []).append(e.name)
    if len(kinds) > 1:
        raise ValueError(f"{url}: the {len(chosen)} pictures of `members` are not of one size and kind: "
                         + "; ".join(f"{k}: {len(names)}, e.g. {names[:SHOWN]}" for k, names in
                                     list(kinds.items())[:FOLDERS])
                         + ". One array holds pictures of one size and kind; choose them with a narrower `members`")
    if "images" in params:                                      # the planes are those pictures' masks, by name
        images = matches("images", "the pictures that the masks of `members` belong to")
        masks: dict[str, list[_Entry]] = {}
        for e in chosen:
            masks.setdefault(_stem(e.name), []).append(e)
        stems = [_stem(e.name) for e in images]
        twice = sorted({s for s in stems if stems.count(s) > 1} | {s for s, es in masks.items() if len(es) > 1},
                       key=_natural)
        without = [e.name for e in images if _stem(e.name) not in masks]
        unused = [es[0].name for s, es in masks.items() if s not in set(stems)]
        if twice or without or unused:
            raise ValueError(f"{url}: a mask belongs to the picture of its file name (without folders and "
                             f"extension), and `members` ({len(chosen)} files) and `images` ({len(images)}) do not "
                             f"pair one to one: {len(twice)} names are there twice {twice[:SHOWN]}, {len(without)} "
                             f"pictures have no mask {without[:SHOWN]}, {len(unused)} masks have no picture "
                             f"{unused[:SHOWN]}")
        chosen = [masks[s][0] for s in stems]                   # plane k is the mask of picture k of `images`
        odd = [f"{m.name!r} is {kind(m).height} x {kind(m).width}, {e.name!r} {kind(e).height} x {kind(e).width}"
               for m, e in zip(chosen, images) if kind(m)[:2] != kind(e)[:2]]
        if odd:
            raise ValueError(f"{url}: {len(odd)} of the {len(chosen)} masks of `members` differ in size (height x "
                             f"width) from their pictures of `images`: " + "; ".join(odd[:SHOWN])
                             + ("; ..." if len(odd) > SHOWN else "") + ". Nothing is resampled")
    first = kind(chosen[0])
    ids = None
    if "values" in params:
        def held() -> str:
            where = f"{url}: member {chosen[0].name!r}"
            pixels = _pixels(_member(path, chosen[0], url), first, where)
            stored, _, counts = _held(pixels, first.samples)
            return f"The first mask, {chosen[0].name!r} ({first.stored}), holds {_said(stored, counts, first.samples)}"

        ids = _mapping(params["values"], first.samples, held)
    return _Planes(path, url, chosen, first, ids)
