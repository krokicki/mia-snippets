"""BMP and PNG pictures that are members of one RAR 4 archive (the format of RAR 1.5 to 4.x,
`Rar!\\x1a\\x07\\x00`), and the mask files that pair with them by file name: one file per z plane (`zcyx` for
RGB, `zyx` for grey and for masks). The archive is at a plain url or is a member of a zip (`<zip>::<member>`); it
is taken whole, since a RAR 4 archive has no directory and a deflated zip member is not read by range.

`members` is a glob over the member names. `pair_members` is the glob of the array this one pairs with: the
array is then the files that have a partner of the same file name without folder and extension, ordered by that
name with runs of digits as numbers. Files without a partner (`unpaired`) and pairs whose two files differ in
height and width (`mismatched`) are left out under a stated count. Files of several sizes are chosen by `size`:
one size, or all on a canvas. With `values` the array is the masks' stored values, checked against that list,
and `remap` gives a listed value the value it is presented as.

No dependency on the allowlist reads RAR and a snippet runs no subprocess, so the format is read here: the block
headers (`_entries`; the members are found by walking from header to header), the decompression of a member
(`_unpack`: the LZ77 and Huffman coding of RAR 3 and 4, unpack version 29) and the filters RAR lays over pictures
before it packs them (`_delta`, `_rgb`, `_audio`), as in bmp-png-rar4-zip-member-paired-masks-i1394, each member
checked against the CRC-32 that the archive keeps of it.
"""
import re
import struct
import zlib
from collections import Counter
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


VALUES = 64                 # distinct stored values listed in an error; more are a picture, not classes


def _archive(url: str, io: IO) -> Path:
    """The RAR archive staged whole. `url` is its plain url or `<zip>::<member>`; the plain url of a zip raises
    with the zip's members."""
    if "::" not in url:
        try:
            with io.open(url) as fh:
                first = fh.read(8)
        except NeedsFetch:
            first = b""                                         # _entries says what the staged file is
        if first.startswith(ZIP):
            names = sorted((n for n in io.list(url) if not n.endswith("/")), key=_natural)
            rars = [f"{url}::{n}" for n in names if n.lower().endswith(".rar")]
            more = f", ... ({len(names) - FOLDERS} more)" if len(names) > FOLDERS else ""
            raise ValueError(f"{url} is a zip, not a RAR archive: give the archive in it as '<zip url>::<member>'"
                             + (f", one of {rars[:FOLDERS]}" if rars else "")
                             + f". The zip's {len(names)} members: {names[:FOLDERS]}{more}")
    return io.fetch(url)


def _whole(value: object) -> int | None:
    """A whole number given as one, or as its digits (a key of a mapping written as JSON); None for anything
    else."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _count(params: dict, name: str) -> int:
    """A param that states how many files or pairs are left out; 0 when it is not given."""
    n = params.get(name, 0)
    if isinstance(n, bool) or not isinstance(n, int) or n < 0:
        raise ValueError(f"`{name}` is a whole number, 0 or more; got {n!r}")
    return n


def _names(names: list[str]) -> str:
    """The first names of a list, for an error."""
    if not names:
        return ""
    return f" ({', '.join(map(repr, names[:SHOWN]))}{', ...' if len(names) > SHOWN else ''})"


def _held(stored: np.ndarray, counts: np.ndarray) -> str:
    """Stored values with their pixel counts, for an error."""
    shown = [f"{int(v)} ({int(n)} px)" for v, n in zip(stored[:VALUES], counts[:VALUES])]
    return ", ".join(shown) + (f", ... ({len(stored) - VALUES} more values)" if len(stored) > VALUES else "")


def _survey(path: Path, url: str, chosen: list[tuple[_Entry, _Kind]]) -> str:
    """What the chosen masks store: every value with the pixels that have it and the files that hold it. Decodes
    every one of them."""
    pixels: Counter[int] = Counter()
    files: dict[int, list[str]] = {}
    for entry, kind in chosen:
        a = _pixels(_member(path, entry, url), kind, f"{url}: member {entry.name!r}")
        for value, n in zip(*np.unique(a, return_counts=True)):
            pixels[int(value)] += int(n)
            files.setdefault(int(value), []).append(entry.name)
    listed = []
    for value in sorted(pixels)[:VALUES]:
        held = files[value]
        listed.append(f"{value}: {pixels[value]} px in {len(held)} file{'s' * (len(held) > 1)}"
                      + (_names(held) if len(held) <= SHOWN and len(held) < len(chosen) else ""))
    text = (f"The {len(chosen)} chosen masks ({chosen[0][1].stored}) store {len(pixels)} distinct "
            f"value{'s' * (len(pixels) > 1)} (value: pixels that have it, files that hold it): " + "; ".join(listed))
    if len(pixels) > VALUES:
        return text + (f"; ... ({len(pixels) - VALUES} more). So many values are a picture or smoothed edges, not "
                       "classes: this snippet thresholds nothing")
    return text + (f". `values` lists every one of them: {sorted(pixels)}. What a value means the files do not "
                   "say. A value that is no class (a few pixels in a few files) is listed as well and given the "
                   "value it stands for with `remap`, e.g. remap {3: 0}, once it is seen where its pixels lie")


class _Planes:
    """One file per z plane: the picture, or a mask's stored values."""

    voxel_size_nm = None
    access = "plane"

    def __init__(self, path: Path, url: str, chosen: list[tuple[_Entry, _Kind]], height: int, width: int,
                 values: list[int] | None, remap: dict[int, int]):
        self._path, self._url, self._chosen = path, url, chosen
        self._kept: tuple[int, np.ndarray] | None = None        # the plane read last
        first = chosen[0][1]
        self.dtype = np.dtype(first.dtype)
        self._label = values is not None
        if self._label or first.samples == 1:
            self.axes = "zyx"
            self.shape: tuple[int, ...] = (len(chosen), height, width)
        else:
            self.axes = "zcyx"
            self.shape = (len(chosen), first.samples, height, width)
        if values is not None:
            levels = 1 << 8 * self.dtype.itemsize
            self._listed = np.zeros(levels, bool)               # whether `values` lists a stored value
            self._listed[values] = True
            self._shown = np.arange(levels, dtype=self.dtype)   # what a stored value is presented as
            for stored, shown in remap.items():
                self._shown[stored] = shown

    def _plane(self, k: int) -> np.ndarray:
        """Plane k whole: (c, height, width) or (height, width)."""
        if self._kept is not None and self._kept[0] == k:
            return self._kept[1]
        entry, kind = self._chosen[k]
        where = f"{self._url}: member {entry.name!r}"
        pixels = _pixels(_member(self._path, entry, self._url), kind, where)
        if self._label:
            if not self._listed[pixels].all():
                stored, counts = np.unique(pixels, return_counts=True)
                foreign = ~self._listed[stored]
                raise ValueError(f"{where} holds values that `values` does not list: "
                                 f"{_held(stored[foreign], counts[foreign])}. It holds {_held(stored, counts)}. "
                                 "Nothing is thresholded: `values: []` lists what all the masks hold, and a "
                                 "value that is no class is listed in `values` and given what it stands for "
                                 "with `remap`")
            plane = self._shown[pixels]
        elif kind.samples == 1:
            plane = pixels
        else:
            plane = np.moveaxis(pixels, 2, 0)
        if plane.shape[-2:] != self.shape[-2:]:                 # on a canvas: the file at the top left, 0 beyond
            canvas = np.zeros(self.shape[1:], self.dtype)
            canvas[..., :kind.height, :kind.width] = plane
            plane = canvas
        else:
            plane = np.ascontiguousarray(plane, self.dtype)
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
        raise ValueError("this snippet reads one RAR 4 archive, at its plain url or as a zip member "
                         f"'<zip url>::<member>', and takes its files from the param `members`; got "
                         f"{len(src.urls)} urls")
    url = src.urls[0]
    path = _archive(url, io)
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

    def hw(e: _Entry) -> tuple[int, int]:
        return kind(e).height, kind(e).width

    files = matches("members", "the BMP or PNG files of this array")
    if "pair_members" not in params:
        for name in ("unpaired", "mismatched"):
            if name in params:
                raise ValueError(f"`{name}` counts what pairing leaves out and needs `pair_members`")
    else:                                                       # the files that have a partner, by file name
        partners = matches("pair_members", "the files of the array that this one pairs with")
        mine: dict[str, list[_Entry]] = {}
        theirs: dict[str, list[_Entry]] = {}
        for e in files:
            mine.setdefault(_stem(e.name), []).append(e)
        for e in partners:
            theirs.setdefault(_stem(e.name), []).append(e)
        twice = [e.name for group in (*mine.values(), *theirs.values()) if len(group) > 1 for e in group]
        if twice:
            raise ValueError(f"{url}: files pair by their file name without folders and extension, and "
                             f"{len(twice)} files share theirs with another file of the same glob{_names(twice)}; "
                             "choose one folder with a narrower `members` or `pair_members`")
        alone = [es[0].name for stem, es in mine.items() if stem not in theirs]
        other = [es[0].name for stem, es in theirs.items() if stem not in mine]
        if len(alone) != _count(params, "unpaired"):
            raise ValueError(f"{url}: files pair by their file name without folders and extension. Of the "
                             f"{len(files)} files of `members`, {len(alone)} have no partner among the "
                             f"{len(partners)} of `pair_members`{_names(alone)}; of those, {len(other)} have none "
                             f"among `members`{_names(other)}. Files without a partner are left out once "
                             f"`unpaired` states how many this array has: {len(alone)} (the array it pairs with "
                             f"states its own, {len(other)}); got unpaired {_count(params, 'unpaired')}")
        pairs = [(mine[stem][0], theirs[stem][0]) for stem in sorted(mine, key=_natural) if stem in theirs]
        if not pairs:
            raise ValueError(f"{url}: no file of `members` has a partner of its file name (without folders and "
                             f"extension) in `pair_members`; `members` holds{_names([e.name for e in files])}, "
                             f"`pair_members`{_names([e.name for e in partners])}")
        odd = [(m, p) for m, p in pairs if hw(m) != hw(p)]
        if len(odd) != _count(params, "mismatched"):
            groups: dict[tuple[tuple[int, int], tuple[int, int]], list[str]] = {}
            for m, p in odd:
                groups.setdefault((hw(m), hw(p)), []).append(m.name)
            said = "; ".join(f"{list(a)} against {list(b)}: {len(names)} pair{'s' * (len(names) > 1)}{_names(names)}"
                             for (a, b), names in sorted(groups.items(), key=lambda g: -len(g[1]))[:FOLDERS])
            raise ValueError(f"{url}: in {len(odd)} of the {len(pairs)} pairs the file of `members` and its "
                             "partner differ in [height, width]" + (f": {said}" if odd else "")
                             + ". Nothing is padded or resampled: such pairs are left out of both arrays once "
                             f"`mismatched` states how many there are, {len(odd)}, on both; got mismatched "
                             f"{_count(params, 'mismatched')}")
        files = [m for m, p in pairs if hw(m) == hw(p)]
        if not files:
            raise ValueError(f"{url}: all {len(pairs)} pairs differ in height and width, none is left")

    sizes: dict[tuple[int, int], list[_Entry]] = {}
    for e in files:
        sizes.setdefault(hw(e), []).append(e)
    height, width = max(h for h, _ in sizes), max(w for _, w in sizes)
    count, canvas = len(files), [height, width]

    def offered() -> str:
        fill = 1 - sum(h * w * len(es) for (h, w), es in sizes.items()) / (canvas[0] * canvas[1] * count)
        said = "; ".join(f"{list(s)}: {len(es)} file{'s' * (len(es) > 1)}, e.g. {es[0].name!r}"
                         for s, es in sorted(sizes.items(), key=lambda s: -len(s[1]))[:FOLDERS])
        more = f"; ... ({len(sizes) - FOLDERS} more sizes)" if len(sizes) > FOLDERS else ""
        return (f"the {count} files have {len(sizes)} size{'s' * (len(sizes) > 1)} [height, width]: {said}"
                f"{more}. `size: [height, width]` takes the files of one size, each plane exactly its file; `size: "
                f"canvas` takes all {count} on planes of {canvas}, each file unchanged at the top "
                f"left and 0 beyond it: {100 * fill:.1f}% of that array would be fill. A raw and its label take the "
                "same `size`")

    size = params.get("size")
    if size is None:
        if len(sizes) > 1:
            raise ValueError(f"{url}: give `size`; {offered()}")
    elif isinstance(size, (list, tuple)) and len(size) == 2 and all(
            isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in size):
        height, width = size
        files = sizes.get((height, width), [])
        if not files:
            raise ValueError(f"{url}: no file is of `size` {list(size)}; {offered()}")
    elif size != "canvas":
        raise ValueError(f"{url}: `size` is [height, width] or the word canvas, got {size!r}; {offered()}")

    chosen = [(e, kind(e)) for e in files]
    kinds: dict[str, list[str]] = {}
    for e, k in chosen:
        kinds.setdefault(k.stored, []).append(e.name)
    first = chosen[0][1]
    if any((k.samples, k.dtype) != (first.samples, first.dtype) for _, k in chosen):
        raise ValueError(f"{url}: the {len(chosen)} chosen files are not of one kind (samples and bit depth): "
                         + "; ".join(f"{k}: {len(names)}{_names(names)}" for k, names in kinds.items())
                         + ". One array holds files of one kind; choose them with a narrower `members`")

    values, remap = params.get("values"), params.get("remap")
    listed: list[int] | None = None
    shown: dict[int, int] = {}
    if values is None:
        if remap is not None:
            raise ValueError("`remap` says what a value listed in `values` is presented as and needs `values`")
    else:
        if first.samples != 1:
            raise ValueError(f"{url}: `values` reads masks that store one value a pixel (grey files); the chosen "
                             f"files are {', '.join(kinds)} with {first.samples} samples a pixel, e.g. "
                             f"{chosen[0][0].name!r}. Without `values` they are read as pictures")
        top = (1 << 8 * np.dtype(first.dtype).itemsize) - 1
        if not isinstance(values, (list, tuple)) or not values:
            raise ValueError(f"{url}: `values` lists every value the masks store, 0 included, e.g. [0, 128, 255]. "
                             + _survey(path, url, chosen))
        listed = [n for n in map(_whole, values) if n is not None and 0 <= n <= top]
        if len(listed) != len(values) or len(set(listed)) != len(listed):
            raise ValueError(f"{url}: `values` lists each stored value once, whole numbers from 0 to {top} (the "
                             f"masks are {', '.join(kinds)}); got {values!r}")
        if remap is not None:
            if not isinstance(remap, dict) or not remap:
                raise ValueError(f"`remap` maps a value listed in `values` to the value it is presented as, e.g. "
                                 f"{{3: 0}}; got {remap!r}")
            for stored, to in remap.items():
                a, b = _whole(stored), _whole(to)
                if a is None or b is None or a not in listed or not 0 <= b <= top:
                    raise ValueError(f"`remap` entry {stored!r}: {to!r} does not fit: it maps a value that "
                                     f"`values` lists ({listed}) to a whole number from 0 to {top}")
                shown[a] = b
    return _Planes(path, url, chosen, height, width, listed, shown)
