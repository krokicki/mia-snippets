"""One image of a 7z archive, or the instance masks a COCO file holds for it. The one url says which: a 7z
archive gives the PNG member `image` names, a COCO JSON file gives the masks of the `images` entry `image` names.

Image: a grey PNG is `yx`, an RGB PNG `cyx`; a palette PNG is `cyx` of its palette colours (`palette: rgb`) or `yx`
of its stored indices where the palette is a ramp over the index (`palette: intensity`). No member of a 7z folder
can be had by range, so the archive is staged whole with `io.fetch`, its header is parsed here (the container,
over the standard library's `lzma`) and a folder is unpacked once per process.

Masks: `yx` uint16 on the height and width the entry states, a pixel holding the 1-based number of its annotation
among the image's annotations. A segmentation is a run-length mask (compressed, the pycocotools string, or a list
of counts; column-major) or polygon rings, drawn as pycocotools draws them. No image is read.
"""
import json
import lzma
import struct
import zlib
from pathlib import Path
from typing import BinaryIO, Iterator, NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

MODES = ("rgb", "intensity")
PNG = b"\x89PNG\r\n\x1a\n"
GREY, RGB, PALETTE = 0, 2, 3    # IHDR colour types this reader takes (4 and 6 carry alpha)
LISTED = 200                    # names an error lists at most
IDS_MAX = 65535                 # the largest id a uint16 plane holds

SIGNATURE = b"7z\xbc\xaf\x27\x1c"
START = 32                      # the signature header's length; the header's offset counts from its end
HEADER_MAX = 1 << 28            # the largest header (packed or unpacked) this reader takes into memory
NESTED = 4                      # a header is looked for this many times: plain, or packed up to 3 times over
PIECE = 1 << 20                 # bytes read from the archive, and at most unpacked, at a time
KEEP = 1 << 30                  # bytes of an array's members (as stored: encoded images) kept once unpacked
# property ids of the 7z header (7zFormat.txt)
(END, HEADER, ARCHIVE_PROPERTIES, ADDITIONAL_STREAMS, MAIN_STREAMS, FILES, PACK_INFO, UNPACK_INFO, SUBSTREAMS,
 SIZE, CRC, FOLDER, UNPACK_SIZES, STREAM_COUNTS, EMPTY_STREAM, EMPTY_FILE, ANTI, NAMES) = range(0x12)
ENCODED_HEADER = 0x17
COPY, LZMA1, LZMA2 = b"\x00", b"\x03\x01\x01", b"\x21"      # the codec ids this reader unpacks


class _Folder(NamedTuple):
    """One packed stream of the archive and how to unpack it."""
    coders: tuple[tuple[bytes, bytes], ...]     # (codec id, properties) of each coder
    plain: bool         # one coder with one input and one output: the packed stream is its input
    offset: int         # of the packed stream in the archive file
    packed: int         # its length there
    size: int           # of the unpacked stream
    crc: int | None     # CRC32 of the unpacked stream, when the archive gives it


class _Member(NamedTuple):
    name: str
    folder: int         # index of its folder
    offset: int         # of its bytes in the folder's unpacked stream
    size: int
    crc: int | None     # CRC32 of its bytes, when the archive gives it


class _Fields:
    """A 7z header's bytes, read field by field. Running off the end raises."""

    def __init__(self, data: bytes, url: str):
        self._data, self._pos, self._url = data, 0, url

    def take(self, n: int) -> bytes:
        if n < 0 or self._pos + n > len(self._data):
            raise ValueError(f"{self._url}: the 7z header ends inside a field (at byte {self._pos} of "
                             f"{len(self._data)})")
        self._pos += n
        return self._data[self._pos - n:self._pos]

    def byte(self) -> int:
        return self.take(1)[0]

    def rest(self) -> bytes:
        return self.take(len(self._data) - self._pos)

    def number(self) -> int:
        """A 7z variable-length integer: the leading 1 bits of the first byte count the bytes that follow
        (little-endian), and its other bits are the value's high bits."""
        first, value = self.byte(), 0
        for i in range(8):
            mask = 0x80 >> i
            if not first & mask:
                return value | ((first & (mask - 1)) << (8 * i))
            value |= self.byte() << (8 * i)
        return value

    def count(self, what: str) -> int:
        """A number that says how many items follow: each takes at least a bit of the header, so one larger than
        the header is long is a damaged header, not a list to allocate."""
        n = self.number()
        if n > 8 * len(self._data):
            raise ValueError(f"{self._url}: the 7z header says {n} {what}, more than its {len(self._data)} bytes "
                             "can describe")
        return n

    def bits(self, n: int) -> list[bool]:
        """A bit vector of n items, the first in the high bit of the first byte."""
        packed = self.take((n + 7) // 8)
        return [bool(packed[i >> 3] & (0x80 >> (i & 7))) for i in range(n)]

    def digests(self, n: int) -> list[int | None]:
        """The CRC32s of n streams: those the archive defines, None for the others."""
        defined = [True] * n if self.byte() else self.bits(n)
        return [struct.unpack("<I", self.take(4))[0] if d else None for d in defined]

    def unknown(self, kind: int, where: str) -> ValueError:
        return ValueError(f"{self._url}: property 0x{kind:02x} in the 7z header's {where} is not one this reader "
                          "knows")


def _streams(r: _Fields, url: str) -> tuple[list[_Folder], list[list[tuple[int, int | None]]]]:
    """A StreamsInfo structure: the folders, and for each folder the (size, CRC32) of the streams packed in it,
    in the order they lie in its unpacked stream."""
    pack_pos, pack_sizes = 0, []
    # per folder: its coders, whether it is plain, how many packed streams it takes and outputs it has, and
    # which output is the folder's own
    parsed: list[tuple[list[tuple[bytes, bytes]], bool, int, int, int]] = []
    out_sizes: list[list[int]] = []
    folder_crcs: list[int | None] = []
    counts: list[int] | None = None
    sub_sizes: list[list[int]] | None = None
    sub_crcs: list[int | None] | None = None
    kind = r.byte()
    if kind == PACK_INFO:
        pack_pos, n = r.number(), r.count("packed streams")
        while (kind := r.byte()) != END:
            if kind == SIZE:
                pack_sizes = [r.number() for _ in range(n)]
            elif kind == CRC:
                r.digests(n)
            else:
                raise r.unknown(kind, "PackInfo")
        if len(pack_sizes) != n:
            raise ValueError(f"{url}: the 7z header gives no sizes for its {n} packed streams")
        kind = r.byte()
    if kind == UNPACK_INFO:
        if r.byte() != FOLDER:
            raise ValueError(f"{url}: the 7z header's UnpackInfo does not start with its folders")
        n = r.count("folders")
        if r.byte():
            raise ValueError(f"{url}: the 7z header keeps its folders in an external stream, which this reader "
                             "does not follow")
        for _ in range(n):
            coders, ins, outs = [], 0, 0
            for _ in range(r.count("coders")):
                flags = r.byte()
                if flags & 0xC0:
                    raise ValueError(f"{url}: a coder with flags 0x{flags:02x} (alternative methods) in the 7z "
                                     "header")
                codec = r.take(flags & 0x0F)
                i, o = (r.count("coder inputs"), r.count("coder outputs")) if flags & 0x10 else (1, 1)
                coders.append((codec, r.take(r.number()) if flags & 0x20 else b""))
                ins, outs = ins + i, outs + o
            if not outs:
                raise ValueError(f"{url}: a folder without coders in the 7z header")
            bound = [(r.number(), r.number())[1] for _ in range(outs - 1)]      # (in index, out index) pairs
            packed = ins - (outs - 1)
            if packed < 1:
                raise ValueError(f"{url}: a folder with {ins} coder inputs and {outs} outputs in the 7z header")
            if packed > 1:
                for _ in range(packed):
                    r.number()
            free = [o for o in range(outs) if o not in bound]       # the output no coder takes in: the folder's
            if len(free) != 1:
                raise ValueError(f"{url}: a folder whose coders leave {len(free)} outputs unbound in the 7z header")
            parsed.append((coders, len(coders) == 1 and ins == 1 and outs == 1, packed, outs, free[0]))
        if r.byte() != UNPACK_SIZES:
            raise ValueError(f"{url}: the 7z header's UnpackInfo has no unpack sizes after its folders")
        out_sizes = [[r.number() for _ in range(f[3])] for f in parsed]
        folder_crcs = [None] * n
        while (kind := r.byte()) != END:
            if kind != CRC:
                raise r.unknown(kind, "UnpackInfo")
            folder_crcs = r.digests(n)
        kind = r.byte()
    sizes = [out[f[4]] for f, out in zip(parsed, out_sizes)]        # each folder's unpacked size
    if kind == SUBSTREAMS:
        kind = r.byte()
        if kind == STREAM_COUNTS:
            counts = [r.count("streams in a folder") for _ in parsed]
            kind = r.byte()
        counts = counts if counts is not None else [1] * len(parsed)
        if kind == SIZE:
            sub_sizes = []
            for count, size in zip(counts, sizes):
                first = [r.number() for _ in range(count - 1)]
                sub_sizes.append(first + [size - sum(first)] if count else [])
            kind = r.byte()
        unknown = sum(c for c, crc in zip(counts, folder_crcs) if not (c == 1 and crc is not None))
        while kind != END:
            if kind != CRC:
                raise r.unknown(kind, "SubStreamsInfo")
            sub_crcs = r.digests(unknown)
            kind = r.byte()
        kind = r.byte()
    if kind != END:
        raise r.unknown(kind, "StreamsInfo")
    counts = counts if counts is not None else [1] * len(parsed)
    if sub_sizes is None:
        if any(c > 1 for c in counts):
            raise ValueError(f"{url}: the 7z header packs several streams in a folder without their sizes")
        sub_sizes = [[size] * c for c, size in zip(counts, sizes)]
    if any(s < 0 for sub in sub_sizes for s in sub):
        raise ValueError(f"{url}: the 7z header's stream sizes are larger than their folder")
    crcs = iter(sub_crcs if sub_crcs is not None else [])
    folders, streams, offset, k = [], [], START + pack_pos, 0
    for (coders, plain, packed, _, _), size, crc, count, sub in zip(parsed, sizes, folder_crcs, counts, sub_sizes):
        if k + packed > len(pack_sizes):
            raise ValueError(f"{url}: the 7z header's folders name more packed streams than it lists")
        folders.append(_Folder(tuple(coders), plain, offset, pack_sizes[k], size, crc))
        offset, k = offset + sum(pack_sizes[k:k + packed]), k + packed
        if count == 1 and crc is not None:
            streams.append([(sub[0], crc)])
        else:
            streams.append([(s, next(crcs, None)) for s in sub])
    return folders, streams


def _decoder(folder: _Folder, url: str) -> lzma.LZMADecompressor | None:
    """What unpacks the folder's packed stream; None for a stored (Copy) folder."""
    codec, props = folder.coders[0] if folder.plain else (b"", b"")
    if codec == COPY:
        return None
    if codec == LZMA2 and len(props) == 1 and props[0] <= 40:
        size = 0xFFFFFFFF if props[0] == 40 else (2 | (props[0] & 1)) << (props[0] // 2 + 11)
        return lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[{"id": lzma.FILTER_LZMA2, "dict_size": size}])
    if codec == LZMA1 and len(props) == 5 and props[0] < 225:
        size = max(struct.unpack("<I", props[1:])[0], 4096)
        return lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[{
            "id": lzma.FILTER_LZMA1, "dict_size": size, "lc": props[0] % 9, "lp": props[0] // 9 % 5,
            "pb": props[0] // 45}])
    raise ValueError(f"{url}: a 7z folder packed with the coders "
                     f"{[(c.hex(), p.hex()) for c, p in folder.coders]} (codec id, properties); this reader "
                     "unpacks a folder of one coder, Copy (00), LZMA (030101) or LZMA2 (21): no filter chains "
                     "(BCJ, Delta), no PPMd, BZip2, Deflate or AES-encrypted folders")


def _unpacked(fh: BinaryIO, folder: _Folder, url: str) -> Iterator[bytes]:
    """The folder's unpacked stream from its first byte, in pieces of at most PIECE bytes: `folder.size` bytes in
    all, and a packed stream that gives fewer raises."""
    decoder = _decoder(folder, url)
    at, packed, left = folder.offset, folder.packed, folder.size
    short = ValueError(f"{url}: the 7z folder at byte {folder.offset} ends before its {folder.size} unpacked bytes")
    while left:
        data = b""
        if decoder is None or decoder.needs_input:
            fh.seek(at)             # the place in the file is kept here, not left to the file object
            data = fh.read(min(PIECE, packed))
            at, packed = at + len(data), packed - len(data)
            if not data:
                raise short
        if decoder is None:
            out = data[:left]
        elif decoder.eof:
            raise short
        else:
            try:
                out = decoder.decompress(data, min(PIECE, left))
            except lzma.LZMAError as e:
                raise ValueError(f"{url}: the 7z folder at byte {folder.offset} does not unpack: {e}") from e
        left -= len(out)
        if out:
            yield out


def _archive(path: Path, url: str) -> tuple[list[_Folder], list[_Member]]:
    """The folders of a 7z archive and its members that have bytes (directories and empty files have none), in
    the archive's order."""
    with open(path, "rb") as fh:
        start = fh.read(START)
        if start[:6] != SIGNATURE:
            raise ValueError(f"{url}: not a 7z archive: header={start[:8]!r}")
        if len(start) < START or zlib.crc32(start[12:]) != struct.unpack("<I", start[8:12])[0]:
            raise ValueError(f"{url}: the 7z signature header fails its CRC")
        offset, size, crc = struct.unpack("<QQI", start[12:])
        if size > HEADER_MAX:
            raise ValueError(f"{url}: a 7z header of {size} bytes, more than the {HEADER_MAX} this reader takes")
        fh.seek(START + offset)
        header = fh.read(size)
        if len(header) != size or zlib.crc32(header) != crc:
            raise ValueError(f"{url}: the 7z header at byte {START + offset} is cut short or fails its CRC (an "
                             "archive in several volumes, or a damaged one)")
        if not header:
            return [], []           # an empty archive
        for _ in range(NESTED):     # a packed header unpacks to the header, which may be packed again
            r = _Fields(header, url)
            kind = r.byte()
            if kind == HEADER:
                break
            if kind != ENCODED_HEADER:
                raise ValueError(f"{url}: the 7z header starts with property 0x{kind:02x}, not a header")
            folders, _ = _streams(r, url)
            if len(folders) != 1 or folders[0].size > HEADER_MAX:
                raise ValueError(f"{url}: a packed 7z header in {len(folders)} folders or of more than "
                                 f"{HEADER_MAX} bytes")
            header = b"".join(_unpacked(fh, folders[0], url))
            if folders[0].crc is not None and zlib.crc32(header) != folders[0].crc:
                raise ValueError(f"{url}: the unpacked 7z header fails its CRC")
        else:
            raise ValueError(f"{url}: a 7z header packed more than {NESTED - 1} times over")
    folders, streams, names, empty = [], [], None, None
    kind = r.byte()
    if kind == ARCHIVE_PROPERTIES:
        while r.byte() != END:
            r.take(r.number())
        kind = r.byte()
    if kind == ADDITIONAL_STREAMS:
        _streams(r, url)
        kind = r.byte()
    if kind == MAIN_STREAMS:
        folders, streams = _streams(r, url)
        kind = r.byte()
    if kind == FILES:
        n = r.count("files")
        while (kind := r.byte()) != END:
            body = _Fields(r.take(r.number()), url)
            if kind == EMPTY_STREAM:
                empty = body.bits(n)
            elif kind == NAMES:
                if body.byte():
                    raise ValueError(f"{url}: the 7z header keeps its file names in an external stream, which "
                                     "this reader does not follow")
                names = body.rest().decode("utf-16-le", "replace").split("\0")[:-1]
        if names is None or len(names) != n:
            raise ValueError(f"{url}: the 7z header lists {n} files and "
                             f"{'no' if names is None else len(names)} names")
        kind = r.byte()
    if kind != END:
        raise ValueError(f"{url}: property 0x{kind:02x} where the 7z header should end")
    filled = [name for name, e in zip(names or [], empty or [False] * len(names or [])) if not e]
    places = [(f, at, size, crc) for f, sub in enumerate(streams)
              for at, (size, crc) in zip(_starts([s for s, _ in sub]), sub)]
    if len(filled) != len(places):
        raise ValueError(f"{url}: the 7z header lists {len(filled)} files with bytes and {len(places)} streams")
    return folders, [_Member(name, *place) for name, place in zip(filled, places)]


def _starts(sizes: list[int]) -> list[int]:
    out, at = [], 0
    for size in sizes:
        out.append(at)
        at += size
    return out


def _key(path: Path) -> tuple[str, int, int]:
    """What a staged file is known by within the process."""
    stat = path.stat()
    return str(path), stat.st_size, stat.st_mtime_ns


_ARCHIVES: dict[tuple[str, int, int], tuple[list[_Folder], list[_Member]]] = {}    # the last archive's header
_STREAMS: dict[tuple[str, int, int, int], bytes] = {}       # (archive, folder) -> its unpacked stream, KEEP at most
_COCO: dict[tuple[str, int, int], dict] = {}                # the last COCO file, parsed


def _member_bytes(path: Path, key: tuple[str, int, int], folders: list[_Folder], member: _Member, url: str) -> bytes:
    """The member's bytes as the archive stores them, checked against its CRC32. A folder of at most KEEP bytes is
    unpacked once per process and kept (KEEP bytes of folders at most, the oldest dropped first); a longer one is
    unpacked forward to the member, and only the member is kept."""
    folder, at, end = folders[member.folder], member.offset, member.offset + member.size
    stream = _STREAMS.get(key + (member.folder,))
    if stream is None:
        parts, pos, whole = [], 0, folder.size <= KEEP
        with open(path, "rb") as fh:
            for piece in _unpacked(fh, folder, url):
                if whole:
                    parts.append(piece)
                elif pos < end and pos + len(piece) > at:
                    parts.append(piece[max(at - pos, 0):end - pos])
                pos += len(piece)
                if not whole and pos >= end:
                    break
        if not whole:
            stream, at, end = b"".join(parts), 0, member.size
        else:
            stream = _STREAMS[key + (member.folder,)] = b"".join(parts)
            while sum(len(s) for s in _STREAMS.values()) > KEEP and len(_STREAMS) > 1:
                del _STREAMS[next(iter(_STREAMS))]
    data = stream[at:end]
    if len(data) != member.size or (member.crc is not None and zlib.crc32(data) != member.crc):
        raise ValueError(f"{url}::{member.name}: the unpacked member fails the archive's CRC32")
    return data


def _last(name: str) -> str:
    """A name's last path step."""
    return name.replace("\\", "/").rsplit("/", 1)[-1]


def _listed(names: list[str]) -> str:
    return ", ".join(names[:LISTED]) + (f", ... ({len(names) - LISTED} more)" if len(names) > LISTED else "")


def _chosen(image: object, names: list[str], url: str, what: str, shown: list[str]) -> int:
    """The index of the one name `image` is: the whole name, or else its last path step. Anything else raises
    with the names the file offers (`shown`, one per name)."""
    if not isinstance(image, str) or not image:
        raise ValueError(f"params.image must name one of the {len(names)} {what} of {url}, got {image!r}; it has: "
                         f"{_listed(shown)}")
    found = [k for k, name in enumerate(names) if name == image]
    found = found or [k for k, name in enumerate(names) if _last(name) == _last(image)]
    if not found:
        raise ValueError(f"params.image {image!r} is none of the {len(names)} {what} of {url} (by whole name or by "
                         f"last path step); it has: {_listed(shown)}")
    if len(found) > 1:
        raise ValueError(f"params.image {image!r} is {len(found)} of the {what} of {url}: "
                         f"{_listed([shown[k] for k in found])}; this snippet reads a name that is there once")
    return found[0]


def _chunks(data: bytes, url: str) -> list[tuple[bytes, bytes]]:
    """The PNG's chunks up to IEND as (type, body)."""
    out, pos = [], len(PNG)
    while pos + 12 <= len(data):
        n, kind = struct.unpack(">I4s", data[pos:pos + 8])
        if pos + 12 + n > len(data):
            break
        out.append((kind, data[pos + 8:pos + 8 + n]))
        if kind == b"IEND":
            return out
        pos += 12 + n
    raise ValueError(f"{url}: a truncated PNG (no IEND chunk)")


def _ramp(colours: np.ndarray, depth: int) -> list[int]:
    """The samples (0 R, 1 G, 2 B) that equal the index in every entry of a palette that is a ramp over the index:
    one entry per index the bit depth allows, each sample of an entry being the index or, throughout, 0. Empty
    for any other palette."""
    index = np.arange(len(colours))
    carries = [c for c in range(3) if np.array_equal(colours[:, c], index)]
    empty = [c for c in range(3) if not colours[:, c].any()]
    return carries if carries and len(carries) + len(empty) == 3 and len(colours) == 1 << depth else []


def _palette_says(colours: np.ndarray, depth: int) -> str:
    """What the palette is, for an error the binding's author chooses `palette` from."""
    carries = _ramp(colours, depth)
    if carries:
        return (f"{len(colours)} colours, a ramp over the index: entry i is ("
                + ", ".join("i" if c in carries else "0" for c in range(3)) + ") as (R, G, B)")
    return (f"{len(colours)} colours, not a ramp over the index: the first are "
            + ", ".join(str(tuple(int(v) for v in rgb)) for rgb in colours[:6]))


class _Image:
    """One PNG as (Y, X) or (C, Y, X); decoded at the first read."""
    _decoded: tuple[object, np.ndarray] | None = None       # the array last decoded and its pixels: one per process

    def __init__(self, data: bytes, name: str, mode: object):
        if data[:8] != PNG:
            raise ValueError(f"{name}: not a PNG file: header={data[:8]!r}; this snippet reads PNG members only")
        chunks = _chunks(data, name)
        if not chunks or chunks[0][0] != b"IHDR" or len(chunks[0][1]) != 13:
            raise ValueError(f"{name}: a PNG without an IHDR chunk first")
        width, height, depth, colour = struct.unpack(">IIBB", chunks[0][1][:10])
        alpha = b"".join(body for kind, body in chunks if kind == b"tRNS")
        if colour not in (GREY, RGB, PALETTE) or depth not in ((1, 2, 4, 8) if colour == PALETTE else (8, 16)):
            raise ValueError(f"{name}: PNG colour type {colour}, bit depth {depth}; this snippet reads grey and RGB "
                             "PNGs of 8 or 16 bit and palette PNGs, none with an alpha channel")
        self._channel: int | None = None        # palette: intensity: the decoded sample that is the index
        self._palette = colour == PALETTE
        if colour == PALETTE:
            plte = [body for kind, body in chunks if kind == b"PLTE"]
            if len(plte) != 1 or not plte[0] or len(plte[0]) % 3 or len(plte[0]) > 3 << depth:
                raise ValueError(f"{name}: a palette PNG without one valid PLTE chunk")
            colours = np.frombuffer(plte[0], np.uint8).reshape(-1, 3)
            says, carries = _palette_says(colours, depth), _ramp(colours, depth)
            if mode not in MODES:
                raise ValueError(
                    f"{name}: a palette PNG ({says}); params.palette must say which value a pixel gets, one of "
                    f"{MODES}, got {mode!r}: rgb is its palette colour (a c axis R, G, B); intensity is its stored "
                    "index (no c axis), read only where the palette is a ramp over the index, "
                    + ("as this one is" if carries else "which this one is not, so rgb it is"))
            if any(v != 255 for v in alpha):
                raise ValueError(f"{name}: a palette PNG with transparent entries (tRNS chunk), whose pixels have "
                                 "no one colour; this snippet does not read it")
            if mode == "intensity":
                if not carries:
                    raise ValueError(f"{name}: palette: intensity reads the stored index where the palette is a "
                                     f"ramp over it, and this palette is {says}; use palette: rgb")
                self._channel = carries[0]
        elif mode is not None:
            raise ValueError(f"{name}: a {'grey' if colour == GREY else 'RGB'} PNG of {depth} bit; params.palette "
                             "is for palette PNG files, drop it")
        elif alpha:
            raise ValueError(f"{name}: a PNG with a transparent colour (tRNS chunk); this snippet does not read it")
        self._data, self._name = data, name
        colours_axis = colour == RGB or (colour == PALETTE and mode == "rgb")
        self.axes = "cyx" if colours_axis else "yx"
        self.shape: tuple[int, ...] = ((3,) if colours_axis else ()) + (height, width)
        self.dtype = np.dtype(np.uint16 if depth == 16 else np.uint8)
        self.access = "plane"           # a PNG is one deflate stream: any region costs the whole image
        self.voxel_size_nm = None       # pHYs, where there is one, describes print size

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        last = _Image._decoded
        if last is None or last[0] is not self:
            _Image._decoded = last = (self, self._decode())
        return last[1][tuple(region.get(k, slice(None)) for k in self.axes)]

    def _decode(self) -> np.ndarray:
        a = np.asarray(imagecodecs.png_decode(self._data))      # libpng: a palette PNG comes as its colours
        if a.ndim == 3:
            a = np.moveaxis(a, 2, 0)                            # (Y, X, S) -> (C, Y, X), R, G, B
            if self._palette and a.shape[0] == 4:
                a = a[:3]               # a tRNS chunk makes libpng add alpha, which open found opaque throughout
            if self._channel is not None:
                if a.shape[0] != 3 or not self._ramp_holds(a):
                    raise ValueError(f"{self._name}: decoded colours that are not the palette's ramp")
                a = a[self._channel]
        a = np.ascontiguousarray(a)
        if a.shape != self.shape or a.dtype != self.dtype:
            raise ValueError(f"{self._name}: decoded as {a.dtype} {a.shape}, the header says {self.dtype} "
                             f"{self.shape}")
        return a

    def _ramp_holds(self, a: np.ndarray) -> bool:
        """Whether every pixel's colour is an entry of the ramp: each sample the index or 0, as open found."""
        index = a[self._channel]
        return all(np.array_equal(c, index) or not c.any() for c in a)


def _rle_counts(text: str, what: str) -> list[int]:
    """The run lengths of a compressed COCO run-length mask (pycocotools' rleFrString): each number is a row of
    characters holding 5 bits each, lowest first, bit 5 saying that another follows and bit 4 of the last one
    being the sign; from the fourth number on a number is the difference to the one two before it."""
    counts: list[int] = []
    pos, n = 0, len(text)
    while pos < n:
        value, k, more = 0, 0, True
        while more:
            if pos >= n:
                raise ValueError(f"{what}: the run-length string ends inside a number")
            c = ord(text[pos]) - 48
            if not 0 <= c < 64:
                raise ValueError(f"{what}: character {text[pos]!r} is not one of a COCO run-length string")
            value |= (c & 0x1F) << (5 * k)
            more = bool(c & 0x20)
            pos, k = pos + 1, k + 1
            if not more and c & 0x10:
                value |= -1 << (5 * k)
        counts.append(value + (counts[-2] if len(counts) > 2 else 0))
    return counts


def _runs(counts: list[int], size: int, what: str) -> tuple[np.ndarray, np.ndarray]:
    """(starts, ends) of the runs of ones, as positions in the column-major mask of `size` pixels. The lengths are
    of zeros and ones in turn, zeros first, and must fill the mask."""
    c = np.asarray(counts, dtype=np.int64)
    if c.ndim != 1 or (c < 0).any():
        raise ValueError(f"{what}: run lengths that are not a row of numbers from 0 up")
    if int(c.sum()) != size:
        raise ValueError(f"{what}: run lengths that add up to {int(c.sum())}, not to the mask's {size} pixels")
    edges = np.cumsum(c)
    return edges[0::2][:len(c) // 2], edges[1::2]


def _ring_runs(ring: list[float], h: int, w: int) -> tuple[np.ndarray, np.ndarray]:
    """(starts, ends) of the runs of ones of one polygon ring (x0, y0, x1, y1, ...), drawn as pycocotools draws it
    (rleFrPoly): the outline is traced on a grid 5 times finer, and each column is filled between the places where
    the outline crosses it."""
    scale = 5.0
    xy = np.asarray(ring, dtype=np.float64).reshape(-1, 2)
    x = np.trunc(scale * xy[:, 0] + 0.5).astype(np.int64)
    y = np.trunc(scale * xy[:, 1] + 0.5).astype(np.int64)
    us, vs = [], []
    for j in range(len(x)):
        xs, xe, ys, ye = int(x[j]), int(x[(j + 1) % len(x)]), int(y[j]), int(y[(j + 1) % len(x)])
        dx, dy = abs(xe - xs), abs(ys - ye)
        if not dx and not dy:           # a point given twice: one point of the outline
            us.append(np.array([xs]))
            vs.append(np.array([ys]))
            continue
        flip = (dx >= dy and xs > xe) or (dx < dy and ys > ye)
        if flip:
            xs, xe, ys, ye = xe, xs, ye, ys
        t = np.arange(max(dx, dy) + 1)
        if flip:
            t = t[::-1]
        if dx >= dy:
            us.append(t + xs)
            vs.append(np.trunc(ys + (ye - ys) / dx * t + 0.5).astype(np.int64))
        else:
            vs.append(t + ys)
            us.append(np.trunc(xs + (xe - xs) / dy * t + 0.5).astype(np.int64))
    u, v = np.concatenate(us), np.concatenate(vs)
    j = np.flatnonzero(u[1:] != u[:-1]) + 1                     # where the outline steps to another fine column
    xd = (np.where(u[j] < u[j - 1], u[j], u[j] - 1) + 0.5) / scale - 0.5
    yd = np.ceil(np.clip((np.minimum(v[j], v[j - 1]) + 0.5) / scale - 0.5, 0, h))
    keep = (np.floor(xd) == xd) & (xd >= 0) & (xd <= w - 1)     # the steps that cross a pixel column's centre
    at, times = np.unique(xd[keep].astype(np.int64) * h + yd[keep].astype(np.int64), return_counts=True)
    flips = at[(times % 2 == 1) & (at < h * w)]                 # the mask changes where an odd number cross
    if len(flips) % 2:
        flips = np.append(flips, h * w)
    return flips[0::2], flips[1::2]


class _Mask(NamedTuple):
    """One annotation's pixels: `ones[i, j]` is the pixel at column `x + i`, row `y + j`."""
    x: int
    y: int
    ones: np.ndarray


def _mask(runs: list[tuple[np.ndarray, np.ndarray]], h: int) -> _Mask | None:
    """The union of the runs' pixels, cut to the columns and rows that hold them; None when there are none."""
    runs = [(s, e) for s, e in runs if len(s)]
    if not runs:
        return None
    first = min(int(s[0]) for s, _ in runs) // h
    stop = (max(int(e[-1]) for _, e in runs) - 1) // h + 1
    steps = np.zeros((stop - first) * h + 1, np.int32)
    for starts, ends in runs:
        np.add.at(steps, starts - first * h, 1)
        np.add.at(steps, ends - first * h, -1)
    ones = (np.cumsum(steps[:-1]) > 0).reshape(stop - first, h)
    rows = np.flatnonzero(ones.any(axis=0))
    if not len(rows):
        return None
    cols = np.flatnonzero(ones.any(axis=1))
    return _Mask(first + int(cols[0]), int(rows[0]),
                 ones[cols[0]:cols[-1] + 1, rows[0]:rows[-1] + 1].copy())


class _Instances:
    """The annotations of one image as (Y, X) uint16 ids; drawn at the first read."""
    _drawn: tuple[object, np.ndarray] | None = None         # the array last drawn and its plane: one per process

    def __init__(self, annotations: list[dict], height: int, width: int, name: str):
        self._name, self._h, self._w = name, height, width
        self._annotations = annotations
        self.axes, self.shape, self.dtype = "yx", (height, width), np.dtype(np.uint16)
        self.access = "plane"           # a mask's runs go down the columns of the whole image
        self.voxel_size_nm = None       # a COCO file states none

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        last = _Instances._drawn
        if last is None or last[0] is not self:
            _Instances._drawn = last = (self, self._draw())
        return last[1][tuple(region.get(k, slice(None)) for k in self.axes)]

    def _draw(self) -> np.ndarray:
        """Each annotation's pixels hold its 1-based number among the image's annotations, in file order. Where
        annotations overlap, the one covering fewer pixels is on top, of equals the later in the file."""
        h, w = self._h, self._w
        masks = []
        for number, a in enumerate(self._annotations, 1):
            what, seg = f"{self._name}: annotation {a.get('id')}", a["segmentation"]
            if isinstance(seg, dict):
                counts = seg["counts"]
                runs = [_runs(_rle_counts(counts, what) if isinstance(counts, str) else counts, h * w, what)]
            else:
                runs = [_ring_runs(ring, h, w) for ring in seg]
            mask = _mask(runs, h)
            if mask is not None:
                masks.append((int(mask.ones.sum()), number, mask))
        out = np.zeros((w, h), np.uint16)       # columns first, as the runs go; turned at the end
        for _, number, m in sorted(masks, key=lambda t: (-t[0], t[1])):
            out[m.x:m.x + m.ones.shape[0], m.y:m.y + m.ones.shape[1]][m.ones] = number
        return np.ascontiguousarray(out.T)


def _coco(path: Path, url: str) -> dict:
    """The COCO file, parsed once per process: its `images` entries, its annotations by image id in file order,
    and its categories."""
    key = _key(path)
    if key not in _COCO:
        try:
            doc = json.loads(path.read_bytes())
        except ValueError as e:
            raise ValueError(f"{url}: neither a 7z archive nor JSON (header={path.read_bytes()[:8]!r}): {e}") from e
        if not isinstance(doc, dict) or not all(isinstance(doc.get(k), list) for k in ("images", "annotations")):
            raise ValueError(f"{url}: JSON without the `images` and `annotations` lists of a COCO file")
        images = [e for e in doc["images"] if isinstance(e, dict) and isinstance(e.get("file_name"), str)]
        if len(images) != len(doc["images"]):
            raise ValueError(f"{url}: {len(doc['images']) - len(images)} `images` entries without a file_name")
        by_image: dict[object, list[dict]] = {}
        for a in doc["annotations"]:
            if not isinstance(a, dict) or "image_id" not in a:
                raise ValueError(f"{url}: an annotation without an image_id")
            by_image.setdefault(a["image_id"], []).append(a)
        categories = [c for c in doc.get("categories") or [] if isinstance(c, dict)]
        _COCO.clear()
        _COCO[key] = {"images": images, "annotations": by_image, "categories": categories}
    return _COCO[key]


def _checked(a: dict, h: int, w: int, what: str) -> None:
    """Raise unless the annotation's segmentation is one this snippet draws, on the image's grid."""
    seg = a.get("segmentation")
    if a.get("iscrowd"):
        raise ValueError(f"{what}: iscrowd is {a['iscrowd']!r}: one mask over a group of objects, which is not an "
                         "instance; this snippet does not read crowd annotations")
    if isinstance(seg, dict) and isinstance(seg.get("counts"), (str, list)):
        if seg.get("size") != [h, w]:
            raise ValueError(f"{what}: a run-length mask of size {seg.get('size')!r} (height, width) on an image "
                             f"whose entry states {[h, w]}")
        if isinstance(seg["counts"], list) and not all(type(c) is int for c in seg["counts"]):
            raise ValueError(f"{what}: run lengths that are not whole numbers")
    elif isinstance(seg, list) and seg and all(
            isinstance(ring, list) and len(ring) >= 6 and not len(ring) % 2
            and all(type(v) in (int, float) and abs(v) < 1e6 for v in ring) for ring in seg):
        pass
    else:
        raise ValueError(f"{what}: the segmentation {str(seg)[:80]!r} is neither a run-length mask (size and "
                         "counts) nor polygon rings (lists of x, y, x, y, ... with three points or more)")


def _open_instances(path: Path, url: str, image: object, category: object) -> Array:
    coco = _coco(path, url)
    images, by_image = coco["images"], coco["annotations"]
    shown = [f"{e['file_name']} ({e.get('height')}x{e.get('width')}, {len(by_image.get(e.get('id'), []))} "
             "annotations)" for e in images]
    entry = images[_chosen(image, [e["file_name"] for e in images], url, "`images` entries (height x width)", shown)]
    name = f"{url}: {entry['file_name']!r}"
    h, w = entry.get("height"), entry.get("width")
    if type(h) is not int or type(w) is not int or h < 1 or w < 1:
        raise ValueError(f"{name}: the entry states height {h!r} and width {w!r}, which is no grid to draw on")
    annotations = by_image.get(entry.get("id"), [])
    names = {c.get("id"): c.get("name") for c in coco["categories"]}
    used = sorted({a.get("category_id") for a in by_image.get(entry.get("id"), [])}, key=str)
    offers = ", ".join(f"{names.get(c)!r} (id {c}, "
                       f"{sum(1 for a in annotations if a.get('category_id') == c)} annotations)" for c in used)
    if category is not None:
        ids = [c for c, n in names.items() if n == category]
        if len(ids) != 1:
            raise ValueError(f"{name}: params.category {category!r} is not one category of the file, whose "
                             f"categories are {sorted(map(str, names.values()))}; this image has {offers or 'none'}")
        annotations = [a for a in annotations if a.get("category_id") == ids[0]]
    elif len(used) > 1:
        raise ValueError(f"{name}: annotations of {len(used)} categories: {offers}; params.category must name the "
                         "one whose instances this array holds")
    if len(annotations) > IDS_MAX:
        raise ValueError(f"{name}: {len(annotations)} annotations, more than the {IDS_MAX} ids of a uint16 plane")
    for a in annotations:
        _checked(a, h, w, f"{name}: annotation {a.get('id')}")
    return _Instances(annotations, h, w, name)


def open_array(src: Source, io: IO) -> Array:
    image, mode, category = (src.params.get(k) for k in ("image", "palette", "category"))
    if len(src.urls) != 1 or "::" in src.urls[0].split("://", 1)[-1].partition("/")[2]:
        raise ValueError("urls must be one plain url, of a 7z archive (for the image params.image names) or of a "
                         "COCO JSON file (for that image's masks); not <url>::<member>, which is a zip member's "
                         f"address; got {list(src.urls)}")
    url = src.urls[0]
    path = io.fetch(url)        # no member of a 7z folder can be had by range, and JSON is parsed whole
    with open(path, "rb") as fh:
        archive = fh.read(len(SIGNATURE)) == SIGNATURE
    if not archive:
        if mode is not None:
            raise ValueError(f"{url}: not a 7z archive, so it is read as a COCO file, whose masks take no "
                             "params.palette; drop it")
        return _open_instances(path, url, image, category)
    if category is not None:
        raise ValueError(f"{url}: a 7z archive, read for an image, which takes no params.category; drop it")
    key = _key(path)
    if key not in _ARCHIVES:
        _ARCHIVES.clear()
        _ARCHIVES[key] = _archive(path, url)
    folders, members = _ARCHIVES[key]
    names = [m.name for m in members]
    member = members[_chosen(image, names, url, "members with bytes", names)]
    _decoder(folders[member.folder], url)       # a folder this reader cannot unpack is refused before any work
    return _Image(_member_bytes(path, key, folders, member, url), f"{url}::{member.name}", mode)
