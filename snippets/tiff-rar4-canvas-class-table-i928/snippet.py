"""Single-page TIFF images of differing height and width that are members of one RAR 4 archive (the format of
RAR 1.5 to 4.x, `Rar!\\x1a\\x07\\x00`), chosen by a glob over the member names: one image per z plane in member
name order, each unchanged in the centre of a canvas plane with 0 around it (`zcyx` for RGB, `zyx` for grey).
With `table` the array is instead the image-level class a CSV member of the archive states for each image: plane
k holds the class id of image k on the image's pixels and 0 on the canvas around it (`zyx`).

No dependency on the allowlist reads RAR and a snippet runs no subprocess, so the format is read here: the block
headers (`_entries`; a RAR 4 archive has no directory, its members are found by walking from header to header)
and the decompression of a member (`_unpack`: the LZ77 and Huffman coding of RAR 3 and 4, unpack version 29),
written from the format's public description and checked against the CRC-32 that the archive keeps of every
member. The archive is staged whole with `io.fetch`.
"""
import csv
import re
import struct
import zlib
from fnmatch import fnmatchcase
from io import BytesIO, StringIO
from pathlib import Path
from typing import Callable, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

SHOWN = 6                   # names or values quoted per group in an error
FOLDERS = 40                # folders, layouts or class values quoted in an error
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
DDECODE: list[int] = []     # the first distance of each of the 60 distance slots, and the bits that follow it
DBITS: list[int] = []
for _n, _count in enumerate((4, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 14, 0, 12)):
    for _ in range(_count):
        DBITS.append(_n)
        DDECODE.append(DDECODE[-1] + (1 << DBITS[-2]) if DDECODE else 0)

_LISTED: dict[str, list["_Entry"]] = {}                     # an archive's files, by its staged path
_LAYOUTS: dict[tuple[str, int], "_Layout"] = {}             # a member's TIFF layout, by archive path and offset


class _Entry(NamedTuple):
    """One file of an archive, from its file header."""
    name: str               # folders divided by /
    offset: int             # of its packed data in the archive
    packed: int
    size: int               # unpacked
    crc: int                # CRC-32 of the unpacked data
    method: int             # 0x30 stored, 0x31 ... 0x35 compressed
    refused: str            # why this snippet cannot unpack it, "" when it can


class _Layout(NamedTuple):
    """What a member's TIFF page is."""
    height: int
    width: int
    samples: int            # 0 for a grey page
    dtype: str
    photometric: str

    def kind(self) -> str:
        return f"{self.photometric} {self.dtype}, {self.samples} samples" if self.samples \
            else f"grey ({self.photometric}) {self.dtype}"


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


def _unpack(packed: bytes, size: int, where: str) -> bytes:
    """The `size` bytes that RAR 3 / 4 packed into `packed` (unpack version 29, LZ blocks; not solid)."""

    def fail(what: str) -> ValueError:
        return ValueError(f"{where}: {what} (corrupted data, or a variant this unpacker does not know)")

    src = packed + bytes(24)                # the bit reader takes 8 bytes at a time
    limit = len(packed) + 8                 # a refill from beyond this byte has run out of the packed data
    out = bytearray()
    append, frombytes = out.append, int.from_bytes
    old = [0] * HUFF
    d0 = d1 = d2 = d3 = last = bit = 0
    while True:                             # one block
        ((ld, ldn), (dd, ddn), (ldd, lddn), (rd, rdn)), bit = _read_tables(src, bit, old, fail)
        ldm, ddm, lddm, rdm = (1 << ldn) - 1, (1 << ddn) - 1, (1 << lddn) - 1, (1 << rdn) - 1
        p, nb = bit + 7 >> 3, -bit & 7      # next byte of src; bits taken from src and not consumed: the low nb of buf
        buf = src[p - 1] if nb else 0
        low = repeats = 0                   # the last low distance bits, and how often they still repeat
        again = False
        while len(out) < size:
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
            elif symbol == 257:
                raise fail("the member is packed with a RAR filter (VM code), which this snippet does not undo")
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
    if bit > len(packed) * 8 or len(out) < size:
        raise fail(f"the packed data ends after {len(out)} of {size} unpacked bytes")
    return bytes(out[:size])


def _member(path: Path, entry: _Entry, url: str) -> bytes:
    """The unpacked bytes of one member, checked against the CRC-32 of its header."""
    where = f"{url}: member {entry.name!r}"
    if entry.refused:
        raise ValueError(f"{where} cannot be unpacked: {entry.refused}")
    with open(path, "rb") as fh:
        fh.seek(entry.offset)
        data = fh.read(entry.packed)
    if len(data) < entry.packed:
        raise ValueError(f"{where}: the archive ends inside its {entry.packed} packed bytes")
    if entry.method != STORED:
        data = _unpack(data, entry.size, where)
    if zlib.crc32(data) != entry.crc:
        raise ValueError(f"{where}: its {len(data)} unpacked bytes fail the CRC-32 of its header (corrupted "
                         "archive, or a variant of RAR's packing this snippet does not know)")
    return data


def _layout(data: bytes, where: str) -> _Layout:
    """What the TIFF in `data` is; raises unless it is one grey or RGB(A) page."""
    try:
        with tifffile.TiffFile(BytesIO(data)) as tif:
            pages = len(tif.pages)
            page = tif.pages[0]
            axes, shape, dtype, photometric = page.axes, page.shape, page.dtype, page.photometric.name
    except (tifffile.TiffFileError, ValueError, IndexError, AttributeError) as e:
        raise ValueError(f"{where} is not a TIFF this snippet reads ({e}); its first bytes: {data[:8]!r}") from None
    if pages != 1:
        raise ValueError(f"{where} is a TIFF of {pages} pages; this snippet reads single-page images")
    if photometric == "PALETTE" or axes not in ("YX", "YXS", "SYX") or dtype is None or dtype.kind not in "uif":
        raise ValueError(f"{where}: a {photometric} page of axes {axes}, shape {shape}, dtype {dtype}; this snippet "
                         "reads a grey page or one with samples (RGB), not a palette")
    if axes == "SYX":
        shape = shape[1:] + shape[:1]
    return _Layout(shape[0], shape[1], shape[2] if len(shape) == 3 else 0, str(dtype.newbyteorder("=")), photometric)


def _pixels(data: bytes) -> np.ndarray:
    """The page of the TIFF in `data`: (height, width) or (height, width, samples), native byte order."""
    with tifffile.TiffFile(BytesIO(data)) as tif:
        page = tif.pages[0]
        a = page.asarray()
        if page.axes == "SYX":
            a = np.moveaxis(a, 0, -1)
    return np.ascontiguousarray(a, a.dtype.newbyteorder("="))


def _natural(name: str) -> list:
    """Order of names with each run of digits as a number: crop_9 before crop_10."""
    return [(int(t), "") if t.isdigit() else (-1, t) for t in re.split(r"(\d+)", name)]


def _offer(entries: list[_Entry]) -> str:
    """The archive's files by folder and extension, for an error."""
    groups: dict[tuple[str, str], list[str]] = {}
    for e in entries:
        folder, _, file = e.name.rpartition("/")
        groups.setdefault((folder + "/" if folder else "", Path(file).suffix), []).append(file)
    shown = [f"'{folder}*{ext}' ({len(files)} file{'s' * (len(files) > 1)}, e.g. {min(files, key=_natural)!r})"
             for (folder, ext), files in sorted(groups.items())]
    more = f", ... ({len(shown) - FOLDERS} more)" if len(shown) > FOLDERS else ""
    return f"the archive's {len(entries)} files are " + ", ".join(shown[:FOLDERS]) + more


def _counted(counts: dict[str, int]) -> str:
    items = sorted(counts.items(), key=lambda kv: _natural(kv[0]))
    more = f", ... ({len(items) - FOLDERS} more)" if len(items) > FOLDERS else ""
    return ", ".join(f"{value!r} ({n})" for value, n in items[:FOLDERS]) + more


def _class_ids(path: Path, url: str, entries: list[_Entry], chosen: list[_Entry], params: dict) -> list[int]:
    """The class id of every chosen image, from the rows of the CSV member `table`: 1 + the place of the row's
    class in `classes`."""
    table = str(params["table"]).replace("\\", "/")
    found = [e for e in entries if e.name == table]
    if not found:
        others = [e.name for e in entries if not e.name.lower().endswith((".tif", ".tiff"))]
        raise ValueError(f"{url}: table {table!r} is not a member of the archive; its members that are not TIFFs: "
                         f"{sorted(others)[:FOLDERS]}" + (f" ... ({len(others)})" if len(others) > FOLDERS else ""))
    where = f"{url}: table {table!r}"
    text = _member(path, found[0], url).decode("utf-8-sig", "replace")
    first = text.partition("\n")[0]
    rows = list(csv.reader(StringIO(text), delimiter=max(",;\t", key=first.count)))
    if len(rows) < 2:
        raise ValueError(f"{where} has {len(rows)} lines")
    header = [h.strip() for h in rows[0]]
    columns = []
    for param, default in (("name_column", "crop_name"), ("class_column", "class")):
        column = str(params.get(param, default))
        if header.count(column) != 1:
            example = dict(zip(header, (v.strip() for v in rows[1])))
            raise ValueError(f"{where} has no one column {column!r} (param {param}); its columns, with the values "
                             f"of its first row: {example}")
        columns.append(header.index(column))
    name_at, class_at = columns
    by_name: dict[str, str] = {}
    counts: dict[str, int] = {}
    for row in rows[1:]:
        if len(row) <= max(name_at, class_at):
            continue                                            # an empty line
        name, value = row[name_at].strip().replace("\\", "/").rpartition("/")[2], row[class_at].strip()
        if by_name.setdefault(name, value) != value:
            raise ValueError(f"{where} gives {name!r} two classes, {by_name[name]!r} and {value!r}: the table names "
                             "images that `members` must tell apart (one folder, or one table, per array)")
        counts[value] = counts.get(value, 0) + 1
    by_stem = {Path(name).stem: value for name, value in by_name.items()}
    values: list[str | None] = []
    for e in chosen:
        file = e.name.rpartition("/")[2]
        values.append(by_name.get(file, by_name.get(Path(file).stem, by_stem.get(Path(file).stem))))
    missing = [e.name for e, v in zip(chosen, values) if v is None]
    if missing:
        raise ValueError(f"{where} has no row for {len(missing)} of the {len(chosen)} images of `members`, e.g. "
                         f"{missing[:SHOWN]}; its column {header[name_at]!r} names e.g. {list(by_name)[:SHOWN]}")
    here: dict[str, int] = {}
    for v in values:
        here[v] = here.get(v, 0) + 1
    offer = (f"column {header[class_at]!r} of {where} has the values (rows) {_counted(counts)}; the "
             f"{len(chosen)} images of `members` have {_counted(here)}")
    classes = params.get("classes")
    if not isinstance(classes, list) or not classes or len({str(c) for c in classes}) != len(classes):
        raise ValueError(f"with `table`, give `classes`: the class values in the order of their ids (1 for the "
                         f"first), each once; {offer}")
    names = [str(c) for c in classes]
    unknown = sorted(set(here) - set(names))
    if unknown:
        raise ValueError(f"`classes` {names} lacks {unknown}, which images of `members` have: an image's pixels "
                         f"need an id; {offer}")
    return [names.index(v) + 1 for v in values]


class _Canvases:
    """One image per z plane on a canvas, or its class id on the image's pixels."""

    voxel_size_nm = None
    access = "plane"

    def __init__(self, path: Path, url: str, chosen: list[_Entry], first: _Layout, canvas: tuple[int, int],
                 channels: list[int] | None, ids: list[int] | None):
        self._path, self._url, self._chosen, self._first = path, url, chosen, first
        self._canvas, self._channels, self._ids = canvas, channels, ids
        self._kept: tuple[int, np.ndarray] | None = None        # the plane read last
        if ids is not None:
            self.axes = "zyx"
            self.shape: tuple[int, ...] = (len(chosen), *canvas)
            self.dtype = np.dtype(np.uint8 if max(ids) < 256 else np.uint16)
        elif first.samples:
            self.axes = "zcyx"
            self.shape = (len(chosen), first.samples if channels is None else len(channels), *canvas)
            self.dtype = np.dtype(first.dtype)
        else:
            self.axes = "zyx"
            self.shape = (len(chosen), *canvas)
            self.dtype = np.dtype(first.dtype)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k whole: (c, height, width) or (height, width) of the canvas."""
        if self._kept is not None and self._kept[0] == k:
            return self._kept[1]
        entry = self._chosen[k]
        where = f"{self._url}: member {entry.name!r}"
        layout = _LAYOUTS.get((str(self._path), entry.offset))
        data = b""
        if layout is None or self._ids is None:
            data = _member(self._path, entry, self._url)
            layout = _LAYOUTS[str(self._path), entry.offset] = _layout(data, where)
        if layout[2:] != self._first[2:]:
            raise ValueError(f"{where} is {layout.kind()}, the first image of `members` {self._first.kind()}: one "
                             "array holds images of one kind; choose them with a narrower `members`")
        (height, width), (h, w) = self._canvas, layout[:2]
        if h > height or w > width:
            raise ValueError(f"{where} is {h} x {w} (height x width), larger than the canvas {[height, width]}; "
                             "leave `canvas` out to have it measured, nothing is cropped")
        y, x = (height - h) // 2, (width - w) // 2
        if self._ids is not None:
            plane = np.zeros((height, width), self.dtype)
            plane[y:y + h, x:x + w] = self._ids[k]
        elif layout.samples:
            pixels = _pixels(data)
            if self._channels is not None:
                pixels = pixels[:, :, self._channels]
            plane = np.zeros((pixels.shape[2], height, width), self.dtype)
            plane[:, y:y + h, x:x + w] = np.moveaxis(pixels, 2, 0)
        else:
            plane = np.zeros((height, width), self.dtype)
            plane[y:y + h, x:x + w] = _pixels(data)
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
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"this snippet reads one RAR archive at its plain url and takes the members from the param "
                         f"`members`, not from <url>::<member>; got {list(src.urls)}")
    url = src.urls[0]
    path = io.fetch(url)
    entries = _LISTED.get(str(path))
    if entries is None:
        entries = _LISTED[str(path)] = _entries(path, url)
    glob = str(params.get("members") or "").replace("\\", "/")
    chosen = sorted((e for e in entries if glob and fnmatchcase(e.name, glob)), key=lambda e: _natural(e.name))
    if not chosen:
        raise ValueError(f"{url}: " + (f"`members` {glob!r} matches no file" if glob else "give `members`, a glob "
                         "over the member names that chooses the TIFF images") + f"; {_offer(entries)}")
    for e in chosen:
        if e.refused:
            raise ValueError(f"{url}: member {e.name!r} cannot be unpacked: {e.refused}")

    def layout(e: _Entry) -> _Layout:
        known = _LAYOUTS.get((str(path), e.offset))
        if known is None:
            known = _LAYOUTS[str(path), e.offset] = _layout(_member(path, e, url), f"{url}: member {e.name!r}")
        return known

    first = layout(chosen[0])
    canvas = params.get("canvas")
    if canvas is None:                                          # measured: every chosen image is unpacked
        kinds: dict[str, list[str]] = {}
        height = width = 0
        for e in chosen:
            found = layout(e)
            kinds.setdefault(found.kind(), []).append(e.name)
            height, width = max(height, found.height), max(width, found.width)
        if len(kinds) > 1:
            raise ValueError(f"{url}: the {len(chosen)} images of `members` {glob!r} are not of one kind: "
                             + "; ".join(f"{kind}: {len(names)}, e.g. {names[:SHOWN]}"
                                         for kind, names in list(kinds.items())[:FOLDERS])
                             + ". One array holds images of one kind; choose them with a narrower `members`")
        canvas = [height, width]
    elif not (isinstance(canvas, list) and len(canvas) == 2
              and all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in canvas)):
        raise ValueError(f"`canvas` is [height, width] in pixels, two whole numbers above 0; got {canvas!r}")
    labelled = params.get("table") is not None
    for param in ("classes", "name_column", "class_column"):
        if param in params and not labelled:
            raise ValueError(f"`{param}` belongs to the class planes of `table`; this array has no `table`")
    channels = params.get("channels")
    if channels is not None:
        offer = f"the images are {first.kind()}" + (f": samples 0 ... {first.samples - 1} in file order (red, "
                                                   "green, blue for RGB)" if first.samples else ", without samples")
        if labelled:
            raise ValueError("`channels` chooses the samples of the images; the class planes of `table` have none")
        if not first.samples or not isinstance(channels, list) or not channels or not all(
                isinstance(c, int) and not isinstance(c, bool) and 0 <= c < first.samples for c in channels):
            raise ValueError(f"`channels` {channels!r} does not fit: it lists 0-based samples; {offer}")
    ids = _class_ids(path, url, entries, chosen, params) if labelled else None
    return _Canvases(path, url, chosen, first, (canvas[0], canvas[1]), channels, ids)
