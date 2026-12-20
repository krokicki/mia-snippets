"""JPEG pictures that are members of one RAR 4 archive (the format of RAR 1.5 to 4.x, `Rar!\\x1a\\x07\\x00`),
chosen by globs over the member names: one picture per z plane, ordered by member name with runs of digits as
numbers, each unchanged at the top left of a canvas the binding gives (`zcyx` uint8, c = R, G, B), since the
pictures differ in size. The archive is at a plain url or is a member of a zip (`<zip>::<member>`). With `classes`
the array is the label of the same planes (`zyx` uint8): a class id, from the binding, over each picture's own
height x width and 0 beyond.

No dependency on the allowlist reads RAR and a snippet runs no subprocess, so the format is read here: the block
headers (`_entries`; a RAR 4 archive has no directory, its members are found by walking from header to header),
the decompression of a member (`_unpack`: the LZ77 and Huffman coding of RAR 3 and 4, unpack version 29) and the
filters RAR may lay over data before it packs it (`_delta`, `_rgb`, `_audio`), as
`bmp-png-rar4-zip-member-paired-masks-i1394` reads it, written from the format's public description and checked
against the CRC-32 that the archive keeps of every member.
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

SHOWN = 6                   # names quoted per group in an error
FOLDERS = 40                # folders, endings or sizes quoted in an error
FIRST = 2048                # bytes of a JPEG unpacked first for its frame header; more when its EXIF block is longer
ZIP = b"PK\x03\x04"
JPEG = (".jpg", ".jpeg", ".jpe", ".jfif")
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
    if upto is not None and entry.method == STORED:
        want = min(upto, entry.packed)
    elif upto is not None:
        want = min(entry.packed, 4 * upto + 4096)               # what the first bytes are usually packed into
    else:
        want = entry.packed
    with open(path, "rb") as fh:
        fh.seek(entry.offset)
        data = fh.read(want)
        if len(data) < want:
            raise ValueError(f"{where}: the archive ends inside its {entry.packed} packed bytes")
        if upto is not None:
            if entry.method == STORED:
                return data
            try:
                return _unpack(data, entry.size, where, upto)
            except ValueError:
                if want == entry.packed:
                    raise
                fh.seek(entry.offset)                           # the first bytes took more of the packed data
                return _unpack(fh.read(entry.packed), entry.size, where, upto)
    if entry.method != STORED:
        data = _unpack(data, entry.size, where)
    if zlib.crc32(data) != entry.crc:
        raise ValueError(f"{where}: its {len(data)} unpacked bytes fail the CRC-32 of its header (corrupted "
                         "archive, or a variant of RAR's packing this snippet does not know)")
    return data


class _Size(NamedTuple):
    """What a member's picture is, from its JPEG frame header."""
    height: int
    width: int
    samples: int            # 1 grey, 3 colour


_LISTED: dict[str, list[_Entry]] = {}                       # an archive's files, by its staged path
_SIZES: dict[tuple[str, int], _Size] = {}                   # a member's picture, by archive path and offset


def _frame(head: bytes, where: str) -> _Size | int:
    """The size of the JPEG that starts with `head`, from its frame header (SOF); or, when `head` ends before
    it, the number of bytes of the file that reach the next thing to read."""
    if head[:2] != b"\xff\xd8":
        raise ValueError(f"{where} is not a JPEG file; its first bytes: {head[:8]!r}")
    p = 2
    while True:
        if p + 4 > len(head):
            return p + 4
        marker = head[p + 1]
        if head[p] != 0xFF:
            raise ValueError(f"{where}: no JPEG marker at byte {p} (0x{head[p]:02x}); a damaged file")
        if marker == 0xFF:                                      # a fill byte before a marker
            p += 1
        elif marker == 0x01 or 0xD0 <= marker <= 0xD8:          # markers without a segment
            p += 2
        elif marker in (0xD9, 0xDA):
            raise ValueError(f"{where}: a JPEG whose picture data starts at byte {p} with no frame header "
                             "before it")
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            if p + 10 > len(head):
                return p + 10
            precision, height, width, samples = struct.unpack_from(">BHHB", head, p + 4)
            if precision != 8 or samples not in (1, 3) or not height or not width:
                raise ValueError(f"{where}: a JPEG of {precision} bits a sample, {samples} components, {height} x "
                                 f"{width} (height x width); this snippet reads 8-bit JPEGs, grey or of 3 "
                                 "components")
            return _Size(height, width, samples)
        else:                                                   # any other segment (EXIF, tables): stepped over
            p += 2 + int.from_bytes(head[p + 2:p + 4], "big")


def _size(path: Path, entry: _Entry, url: str) -> _Size:
    """A member's picture size from its JPEG frame header: only the member's first bytes are unpacked."""
    known = _SIZES.get((str(path), entry.offset))
    if known is not None:
        return known
    where = f"{url}: member {entry.name!r}"
    upto = FIRST
    while True:
        head = _member(path, entry, url, min(upto, entry.size))
        found = _frame(head, where)
        if isinstance(found, _Size):
            _SIZES[str(path), entry.offset] = found
            return found
        if len(head) >= entry.size:
            raise ValueError(f"{where}: a JPEG of {entry.size} bytes that ends before its frame header (truncated)")
        upto = max(found + 1024, 2 * upto)                      # e.g. behind an EXIF block with a thumbnail


def _natural(name: str) -> list:
    """Order of names with each run of digits as a number: 2.jpg before 10.jpg."""
    return [(int(t), "") if t.isdigit() else (-1, t) for t in re.split(r"(\d+)", name)]


def _counted(names: list[str]) -> str:
    """Names with how often each occurs, in natural order, for an error."""
    counts: dict[str, int] = {}
    for n in names:
        counts[n] = counts.get(n, 0) + 1
    shown = [f"{n!r} ({c} file{'s' * (c > 1)})" for n, c in sorted(counts.items(), key=lambda i: _natural(i[0]))]
    return ", ".join(shown[:FOLDERS]) + (f", ... ({len(shown) - FOLDERS} more)" if len(shown) > FOLDERS else "")


def _offer(entries: list[_Entry]) -> str:
    """The archive's files by folder and ending, as ready globs, for an error."""
    groups: dict[tuple[str, str], list[str]] = {}
    for e in entries:
        folder, _, file = e.name.rpartition("/")
        groups.setdefault((folder + "/" if folder else "", Path(file).suffix), []).append(file)
    shown = [f"'{folder}*{ext}' ({len(files)} file{'s' * (len(files) > 1)}, e.g. {min(files, key=_natural)!r})"
             for (folder, ext), files in sorted(groups.items(), key=lambda i: _natural("".join(i[0])))]
    more = f", ... ({len(shown) - FOLDERS} more)" if len(shown) > FOLDERS else ""
    return (f"the archive's {len(entries)} files are " + ", ".join(shown[:FOLDERS]) + more
            + " (`*` also crosses `/`: 'folder/*' takes every file below a folder)")


def _archive(url: str, io: IO) -> Path:
    """The staged RAR archive: `url` is its plain url, or names it as a zip member, `<zip>::<member>`."""
    if "::" in url:
        return io.fetch(url)                                    # a deflated member is inflated by the harness
    try:
        with io.open(url) as fh:
            first = fh.read(8)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as fh:
            first = fh.read(8)
    if first.startswith(ZIP):
        names = sorted((n for n in io.list(url) if not n.endswith("/")), key=_natural)
        rars = [n for n in names if n.lower().endswith(".rar")]
        more = f", ... ({len(names) - FOLDERS} more)" if len(names) > FOLDERS else ""
        raise ValueError(f"{url} is a zip of {len(names)} members, {len(rars)} of them .rar; this snippet reads "
                         f"one RAR 4 archive, named as a zip member by the url '<zip url>::<member>'. Its "
                         f"members: {names[:FOLDERS]}{more}")
    return io.fetch(url)                                        # a RAR 4 archive has no directory: taken whole


def _canvas(given: object, chosen: list[_Entry], sizes: list[_Size], url: str) -> tuple[int, int]:
    """`canvas` as (height, width); raises with the sizes of the matched pictures when it is not that."""
    if isinstance(given, (list, tuple)) and len(given) == 2 and all(
            isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in given):
        return int(given[0]), int(given[1])
    kinds: dict[tuple[int, int], list[str]] = {}
    for e, s in zip(chosen, sizes):
        kinds.setdefault((s.height, s.width), []).append(e.name)
    order = sorted(kinds.items(), key=lambda i: (-len(i[1]), i[0]))
    shown = [f"{h} x {w}: {len(names)} (e.g. {names[0]!r})" for (h, w), names in order[:FOLDERS]]
    more = f"; ... ({len(order) - FOLDERS} more sizes)" if len(order) > FOLDERS else ""
    high, wide = max(s.height for s in sizes), max(s.width for s in sizes)
    grey = sum(s.samples == 1 for s in sizes)
    raise ValueError(f"{url}: give `canvas`, [height, width] of every plane (got {given!r}): a picture lies "
                     f"unchanged at the top left of its plane with 0 beyond it, and one larger than the canvas "
                     f"is cut at it. The {len(chosen)} pictures of `members` have {len(order)} "
                     f"size{'s' * (len(order) > 1)} (height x width: pictures), read from every JPEG frame "
                     f"header: " + "; ".join(shown) + more + f". {grey} of them are grey, the others colour. The "
                     f"smallest canvas that holds every one whole is [{high}, {wide}]")


def _ids(classes: object, chosen: list[_Entry], url: str) -> list[int]:
    """The class id of each chosen member: one id for all, or the id `classes` gives its top folder."""
    tops = [e.name.partition("/")[0] if "/" in e.name else "" for e in chosen]
    offer = (f"The {len(chosen)} files of `members` lie in these top folders ('' is no folder): "
             f"{_counted(tops)}")

    def is_id(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 255

    if isinstance(classes, int) and is_id(classes):
        return [classes] * len(chosen)
    if not isinstance(classes, dict) or not classes or not all(is_id(v) for v in classes.values()):
        raise ValueError(f"{url}: `classes` is one class id from 1 to 255 for every picture of the array, or a "
                         f"mapping of top folder names (the first folder of a member name, never the last) to "
                         f"ids from 1 to 255, e.g. {{BC_IDC_Grade_1: 1}}; got {classes!r}. {offer}")
    named = {str(k).replace("\\", "/").strip("/"): int(v) for k, v in classes.items()}
    missing = [t for t in tops if t not in named]
    if missing:
        raise ValueError(f"{url}: `classes` names no id for the top folder of {len(missing)} of the "
                         f"{len(chosen)} files of `members`: {_counted(missing)}; it names {sorted(named)}. "
                         f"{offer}")
    return [named[t] for t in tops]


class _Planes:
    """One picture per z plane on a canvas, or the class id of each over its picture's own extent."""

    voxel_size_nm = None
    access = "plane"

    def __init__(self, path: Path, url: str, chosen: list[_Entry], sizes: list[_Size], canvas: tuple[int, int],
                 ids: list[int] | None):
        self._path, self._url, self._chosen, self._sizes, self._canvas, self._ids = \
            path, url, chosen, sizes, canvas, ids
        self._kept: tuple[int, np.ndarray] | None = None        # the plane built last
        self.dtype = np.dtype(np.uint8)
        if ids is None:
            self.axes = "zcyx"
            self.shape: tuple[int, ...] = (len(chosen), 3, *canvas)
        else:
            self.axes = "zyx"
            self.shape = (len(chosen), *canvas)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k whole: (3, canvas height, canvas width), or (canvas height, canvas width) for the label."""
        if self._kept is not None and self._kept[0] == k:
            return self._kept[1]
        entry, size = self._chosen[k], self._sizes[k]
        high, wide = min(size.height, self._canvas[0]), min(size.width, self._canvas[1])
        if self._ids is not None:
            plane = np.zeros(self._canvas, np.uint8)
            plane[:high, :wide] = self._ids[k]
        else:
            where = f"{self._url}: member {entry.name!r}"
            pixels = np.asarray(imagecodecs.jpeg_decode(_member(self._path, entry, self._url)))
            want = (size.height, size.width) + ((3,) if size.samples == 3 else ())
            if pixels.shape != want or pixels.dtype != np.uint8:
                raise ValueError(f"{where} decodes to shape {pixels.shape} {pixels.dtype}; its frame header says "
                                 f"{want} uint8")
            plane = np.zeros((3, *self._canvas), np.uint8)
            part = pixels[:high, :wide]
            plane[:, :high, :wide] = np.moveaxis(part, 2, 0) if size.samples == 3 else part     # grey: R = G = B
        self._kept = (k, plane)
        return plane

    def read(self, region: Region) -> np.ndarray:
        z, *rest = (region.get(a, slice(None)) for a in self.axes)
        within = tuple(rest)
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[int(z)])[within].copy()
        planes = [self._plane(k)[within].copy() for k in range(self.shape[0])[z]]
        if not planes:
            return np.empty((0, *self.shape[1:]), self.dtype)[(slice(None), *within)]
        return np.stack(planes)


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    if len(src.urls) != 1:
        raise ValueError("this snippet reads one RAR 4 archive, at its plain url or as a zip member "
                         f"('<zip url>::<member>'), and takes the pictures from the param `members`; got "
                         f"{len(src.urls)} urls")
    url = src.urls[0]
    path = _archive(url, io)
    entries = _LISTED.get(str(path))
    if entries is None:
        entries = _LISTED[str(path)] = _entries(path, url)
    given = params.get("members")
    globs = [str(g).replace("\\", "/") for g in (given if isinstance(given, (list, tuple)) else [given]) if g]
    chosen = sorted((e for e in entries if any(fnmatchcase(e.name, g) for g in globs)),
                    key=lambda e: _natural(e.name))
    if not chosen:
        raise ValueError(f"{url}: " + (f"`members` {given!r} matches no file" if globs else "give `members`, a "
                         "glob over the member names (or a list of globs) that chooses the JPEG pictures")
                         + f"; {_offer(entries)}")
    other = [e.name for e in chosen if not e.name.lower().endswith(JPEG)]
    if other:
        raise ValueError(f"{url}: {len(other)} of the {len(chosen)} files of `members` {given!r} are not named as "
                         f"JPEG files ({', '.join(JPEG)}, in any case), e.g. {other[:SHOWN]}; give the globs of "
                         f"the pictures. {_offer(entries)}")
    for e in chosen:
        if e.refused:
            raise ValueError(f"{url}: member {e.name!r} cannot be unpacked: {e.refused}")
    sizes = [_size(path, e, url) for e in chosen]
    canvas = _canvas(params.get("canvas"), chosen, sizes, url)
    ids = _ids(params["classes"], chosen, url) if "classes" in params else None
    return _Planes(path, url, chosen, sizes, canvas, ids)
