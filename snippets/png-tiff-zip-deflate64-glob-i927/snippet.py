"""Images chosen by glob from the members of a zip whose members may be compressed with Deflate64 (zip method
9), which Python's zipfile and the harness's own zip reading refuse. One image per z plane, sorted by member
name; grey files are `zyx`, RGB files `zcyx`, in the files' bit depth. A member is a PNG or a one-page TIFF,
told apart by its first bytes and not by its name: the zip this was written for holds both under names ending
`.png`. Every file has the first file's height, width, bit depth and colour, or the read that meets another
raises.

Each url names one zip; `params.glob` picks the images inside it. The zip is read by range: its directory at
open, then the bytes of each member a read asks for. A Deflate64 member is inflated here (`_inflate`), a Deflate
member by zlib, a stored one is taken as it is; each is checked against the size and CRC-32 of the directory.
`open_array` inflates the first image, for its header, and decodes no pixels.
"""
import struct
import zlib
from collections.abc import Callable
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO
from zipfile import ZipFile, ZipInfo

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

# ---------------------------------------------------------------------------------------------------------------
# Inflate. Deflate64 is Deflate (RFC 1951) with three changes: a match may reach 65,536 bytes back (distance
# codes 30 and 31, 14 extra bits each), length code 285 is 3 plus 16 extra bits (3 to 65,538) where Deflate has
# the single length 258, and the window is 64 KiB. The whole output is kept here, so there is no window to keep.
# ---------------------------------------------------------------------------------------------------------------

LEN_BASE = [3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31, 35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195,
            227, 258]
LEN_EXTRA = [0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0]
DIST_BASE = [1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193, 257, 385, 513, 769, 1025, 1537, 2049, 3073,
             4097, 6145, 8193, 12289, 16385, 24577, 32769, 49153]
DIST_EXTRA = [0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13,
              14, 14]
ORDER = [16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15]   # of the code length code's lengths
NO_CODE = 511 << 4      # table entry of bits that start no code: a symbol no alphabet has, of length 0
FILL = 24               # compressed bytes put into the bit buffer at a time
LOW = 64                # refill below this many bits: one length and distance take at most 15 + 16 + 15 + 14


def _table(lengths: list[int], name: str) -> tuple[list[int], int]:
    """The lookup table of a canonical Huffman code given as its code lengths (0: symbol not used), and the
    mask of its index: the stream's next bits (first bit lowest) -> symbol << 4 | code length."""
    bits = max(lengths, default=0)
    table = [NO_CODE] * (1 << bits)
    code, at = 0, 0
    for n, sym in sorted((n, sym) for sym, n in enumerate(lengths) if n):
        code, at = code << (n - at), n
        if code >> n:
            raise ValueError(f"{name}: a Huffman code of its compressed data has more codes than fit its lengths")
        first = int(format(code, f"0{n}b")[::-1], 2)        # the code as the stream holds it, first bit lowest
        table[first::1 << n] = [sym << 4 | n] * (1 << (bits - n))
        code += 1
    return table, (1 << bits) - 1


FIXED = (_table([8] * 144 + [9] * 112 + [7] * 24 + [8] * 8, "fixed"), _table([5] * 32, "fixed"))


def _inflate(data: bytes, wide: bool, size: int, name: str) -> bytes:
    """The bytes a raw Deflate64 stream (`wide`) or Deflate stream (not `wide`: zlib reads those here, and this
    function is checked against it) inflates to. `size` is what the zip's directory says they are: a stream
    that gives more, ends early or is not valid raises."""
    out = bytearray()
    bb = bn = pos = 0       # the bit buffer (next bit lowest), the bits in it, the bytes of `data` put into it
    end = len(data) + 8     # a refill from here on means bits were used that `data` does not have
    last_dist = 31 if wide else 29
    final = False
    while not final:
        if bn < 96:         # a block's header before its code lengths: 3 + 14 + 19 * 3 bits. Past the end of
            #                 `data` this fills in zeros, which the block's own reads and the last check refuse
            bb |= int.from_bytes(data[pos:pos + FILL], "little") << bn
            bn += 8 * FILL
            pos += FILL
        final, kind = bool(bb & 1), bb >> 1 & 3
        bb >>= 3
        bn -= 3
        if kind == 0:       # a stored block: to the next whole byte, its length twice, its bytes
            bb >>= bn & 7
            bn -= bn & 7
            n = bb & 0xFFFF
            at = pos - (bn - 32) // 8
            if at > len(data):
                raise ValueError(f"{name}: its compressed data ends within a block")
            if n ^ 0xFFFF != bb >> 16 & 0xFFFF:
                raise ValueError(f"{name}: a stored block of its compressed data states no valid length")
            if at + n > len(data):
                raise ValueError(f"{name}: its compressed data ends within a stored block")
            out += data[at:at + n]
            if len(out) > size:
                raise ValueError(f"{name}: inflates to more than the {size} bytes the zip's directory gives it")
            bb, bn, pos = 0, 0, at + n
            continue
        if kind == 3:
            raise ValueError(f"{name}: its compressed data has a block of type 3, which Deflate does not have")
        if kind == 1:
            (lit, lmask), (dist, dmask) = FIXED
        else:
            n_lit, n_dist, n_len = (bb & 31) + 257, (bb >> 5 & 31) + 1, (bb >> 10 & 15) + 4
            bb >>= 14
            bn -= 14
            code_lengths = [0] * 19
            for k in range(n_len):
                code_lengths[ORDER[k]] = bb & 7
                bb >>= 3
                bn -= 3
            lens, lens_mask = _table(code_lengths, name)
            lengths: list[int] = []
            while len(lengths) < n_lit + n_dist:
                if bn < LOW:
                    if pos >= end:
                        raise ValueError(f"{name}: its compressed data ends within a block's Huffman codes")
                    bb |= int.from_bytes(data[pos:pos + FILL], "little") << bn
                    bn += 8 * FILL
                    pos += FILL
                e = lens[bb & lens_mask]
                bb >>= e & 15
                bn -= e & 15
                sym = e >> 4
                if sym < 16:
                    lengths.append(sym)
                elif sym == 16 and lengths:
                    lengths += [lengths[-1]] * (3 + (bb & 3))
                    bb >>= 2
                    bn -= 2
                elif sym == 17:
                    lengths += [0] * (3 + (bb & 7))
                    bb >>= 3
                    bn -= 3
                elif sym == 18:
                    lengths += [0] * (11 + (bb & 127))
                    bb >>= 7
                    bn -= 7
                else:
                    raise ValueError(f"{name}: the code lengths of a block of its compressed data are not valid")
            if len(lengths) > n_lit + n_dist or n_lit > 286 or n_dist > last_dist + 1 or not lengths[256]:
                raise ValueError(f"{name}: the code lengths of a block of its compressed data are not valid "
                                 f"({n_lit} literal and length codes, {n_dist} distance codes)")
            (lit, lmask), (dist, dmask) = _table(lengths[:n_lit], name), _table(lengths[n_lit:], name)
        while True:
            if bn < LOW:
                if pos >= end:
                    raise ValueError(f"{name}: its compressed data ends within a block")
                bb |= int.from_bytes(data[pos:pos + FILL], "little") << bn
                bn += 8 * FILL
                pos += FILL
            e = lit[bb & lmask]
            bb >>= e & 15
            bn -= e & 15
            sym = e >> 4
            if sym < 256:
                out.append(sym)
                continue
            if sym == 256:
                break
            sym -= 257
            if sym > 28:
                raise ValueError(f"{name}: its compressed data has bits that are no literal or length code")
            if sym == 28 and wide:
                length = 3 + (bb & 0xFFFF)
                bb >>= 16
                bn -= 16
            else:
                extra = LEN_EXTRA[sym]
                length = LEN_BASE[sym] + (bb & (1 << extra) - 1)
                bb >>= extra
                bn -= extra
            e = dist[bb & dmask]
            bb >>= e & 15
            bn -= e & 15
            sym = e >> 4
            if sym > last_dist:
                raise ValueError(f"{name}: its compressed data has bits that are no distance code")
            extra = DIST_EXTRA[sym]
            back = DIST_BASE[sym] + (bb & (1 << extra) - 1)
            bb >>= extra
            bn -= extra
            at = len(out) - back
            if at < 0:
                raise ValueError(f"{name}: its compressed data copies from before the start of the member")
            if back >= length:
                out += out[at:at + length]
            else:               # the copy runs into what it writes: the last `back` bytes, repeated
                out += (out[at:] * (length // back + 1))[:length]
            if len(out) > size:
                raise ValueError(f"{name}: inflates to more than the {size} bytes the zip's directory gives it")
    if 8 * pos - bn > 8 * len(data):
        raise ValueError(f"{name}: its compressed data ends within a block")
    return bytes(out)


# ---------------------------------------------------------------------------------------------------------------
# The zip and its members
# ---------------------------------------------------------------------------------------------------------------

STORED, DEFLATE, DEFLATE64 = 0, 8, 9
METHODS = {STORED: "stored", DEFLATE: "Deflate", DEFLATE64: "Deflate64"}
MEMBER_MAX = 64 << 20       # a member is held whole, compressed and inflated; none longer is read

Zip = tuple[BinaryIO, str]              # the zip's bytes and its url
File = tuple[Zip, ZipInfo]              # one image: its zip and its member


def _name(file: File) -> str:
    return f"{file[0][1]}::{file[1].filename}"


def _member(file: File) -> bytes:
    """The member's bytes, inflated and checked against the size and CRC-32 that the zip's directory states."""
    (f, _), info = file
    name = _name(file)
    if info.flag_bits & 1:
        raise ValueError(f"{name} is encrypted")
    if info.compress_type not in METHODS:
        raise ValueError(f"{name} is compressed with zip method {info.compress_type}; this snippet reads "
                         "stored (0), Deflate (8) and Deflate64 (9) members")
    if max(info.file_size, info.compress_size) > MEMBER_MAX:
        raise ValueError(f"{name} is {info.file_size} bytes ({info.compress_size} in the zip): not an image this "
                         f"snippet reads, which holds a member whole and takes none over {MEMBER_MAX} bytes")
    f.seek(info.header_offset)
    local = f.read(30)
    if len(local) != 30 or local[:4] != b"PK\x03\x04":
        raise ValueError(f"{name}: no local file header at byte {info.header_offset} of the zip")
    name_length, extra_length = struct.unpack("<2H", local[26:30])
    f.seek(info.header_offset + 30 + name_length + extra_length)
    data = f.read(info.compress_size)
    if len(data) != info.compress_size:
        raise ValueError(f"{name}: the zip ends within the member's data")
    if info.compress_type == DEFLATE64:
        data = _inflate(data, True, info.file_size, name)
    elif info.compress_type == DEFLATE:
        try:
            data = zlib.decompressobj(-15).decompress(data, info.file_size + 1)
        except zlib.error as e:
            raise ValueError(f"{name}: its compressed data is not valid ({e})") from None
    if len(data) != info.file_size or zlib.crc32(data) != info.CRC:
        raise ValueError(f"{name}: {len(data)} bytes with CRC-32 {zlib.crc32(data):08x} after "
                         f"{METHODS[info.compress_type]}, but the zip's directory states {info.file_size} bytes "
                         f"and {info.CRC:08x}")
    return data


def _directory(f: BinaryIO) -> list[ZipInfo]:
    """The zip's members that are files. zipfile reads the directory (Zip64 too) whatever the members' methods;
    it is their data that it does not inflate."""
    with ZipFile(f) as z:       # closing a ZipFile leaves a file it was given open
        return [i for i in z.infolist() if not i.is_dir()]


def _open_zip(url: str, io: IO) -> tuple[Zip, list[ZipInfo]]:
    """The zip at `url` and its members, read by range when it can be (a plain URL, a stored member of an outer
    zip), else staged whole (a deflated member of an outer zip, a server without Range)."""
    try:
        f = io.open(url)
        return (f, url), _directory(f)
    except NeedsFetch:
        f = open(io.fetch(url), "rb")
        return (f, url), _directory(f)


# ---------------------------------------------------------------------------------------------------------------
# The images: PNG or TIFF, by their first bytes
# ---------------------------------------------------------------------------------------------------------------

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")       # classic and BigTIFF, either byte order
PNG_COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey+alpha", 6: "RGBA"}
DEPTHS, COLOURS = {"8-bit": "uint8", "16-bit": "uint16"}, {"grey": 1, "RGB": 3}     # what is read

Kind = tuple[int, int, str, str]        # height, width, sample type ("8-bit", "float32", ...), colour
Image = tuple[Kind, str, Callable[[], np.ndarray]]      # ..., "PNG" or "TIFF", its pixels as (Y, X) or (Y, X, S)


def _png(data: bytes, name: str) -> Image:
    """A PNG's kind from its IHDR chunk."""
    if len(data) < 26 or data[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG signature without an IHDR chunk after it")
    w, h, bits, colour = struct.unpack(">IIBB", data[16:26])
    kind = (h, w, f"{bits}-bit", PNG_COLOURS.get(colour, f"colour type {colour}"))
    return kind, "PNG", lambda: np.asarray(imagecodecs.png_decode(data))


def _tiff(data: bytes, name: str) -> Image:
    """A TIFF's kind from the tags of its page; a file of several pages raises."""
    try:
        with tifffile.TiffFile(BytesIO(data)) as tif:
            pages, page = len(tif.pages), tif.pages[0]
            samples, extra, planar = page.samplesperpixel, len(page.extrasamples), int(page.planarconfig)
            depth = f"{page.bitspersample}-bit" if page.dtype.kind == "u" else str(page.dtype)
            colour = page.photometric.name.lower()
            kind = (page.imagelength, page.imagewidth, depth, colour)
    except (tifffile.TiffFileError, IndexError, KeyError, ValueError, struct.error) as e:
        raise ValueError(f"{name}: starts as a TIFF, but its first page could not be read ({e})") from None
    if pages != 1:
        raise ValueError(f"{name} is a TIFF of {pages} pages; this snippet reads one image per member")
    if colour == "minisblack":
        colour = "grey" if samples == 1 else f"{samples}-sample grey"
    elif colour == "rgb":
        colour = "RGB" if (samples, extra) == (3, 0) else f"RGB with {samples - 3} more sample{'s'[:samples != 4]}"

    def pixels() -> np.ndarray:
        img = np.asarray(tifffile.imread(BytesIO(data), key=0))
        if not img.dtype.isnative:
            img = img.astype(img.dtype.newbyteorder("="))
        return np.moveaxis(img, 0, 2) if planar == 2 and img.ndim == 3 else img     # 2: one plane per sample

    return (kind[0], kind[1], depth, colour), "TIFF", pixels


def _image(data: bytes, name: str) -> Image:
    """What a member is, by its first bytes, without decoding its pixels."""
    if data[:8] == PNG_MAGIC:
        return _png(data, name)
    if data[:4] in TIFF_MAGIC:
        return _tiff(data, name)
    raise ValueError(f"{name} is neither a PNG nor a TIFF (starts {data[:8]!r})")


def _say(kind: Kind, form: str) -> str:
    return f"{kind[0]}x{kind[1]} (height x width) {kind[2]} {kind[3]} {form}"


class _Planes:
    access = "plane"            # one file per z plane: any y/x region costs inflating and decoding that image
    voxel_size_nm = None        # a PNG's pHYs chunk and a TIFF's resolution tags are not read

    def __init__(self, files: list[File], first: bytes) -> None:
        self._files = files                             # one per z plane
        self._kind, self._form, _ = _image(first, _name(files[0]))      # every file must have the first file's kind
        h, w, depth, colour = self._kind
        if depth not in DEPTHS or colour not in COLOURS or not h or not w:
            raise ValueError(f"{_name(files[0])} is a {_say(self._kind, self._form)}; this snippet reads 8- and "
                             "16-bit grey and RGB images only, since the decoder would rescale 1/2/4-bit samples "
                             "and replace palette indices by colours, and it does not choose what an alpha "
                             "sample means")
        self.dtype = np.dtype(DEPTHS[depth])
        self._samples = COLOURS[colour]
        self.axes = "zyx" if self._samples == 1 else "zcyx"
        self._plane_shape = (() if self._samples == 1 else (self._samples,)) + (h, w)
        self.shape = (len(files), *self._plane_shape)
        self._bytes: tuple[int, bytes] | None = (0, first)      # the first file, inflated at open for its header
        self._last: tuple[int, np.ndarray] | None = None        # the last plane decoded (its c planes share it)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self._plane_shape, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k: image k as (Y, X) or (3, Y, X)."""
        if self._last is None or self._last[0] != k:
            name = _name(self._files[k])
            data = self._bytes[1] if self._bytes is not None and self._bytes[0] == k else _member(self._files[k])
            self._bytes = None
            kind, form, pixels = _image(data, name)
            if kind != self._kind:
                raise ValueError(f"{name} is a {_say(kind, form)}, but the first file, {_name(self._files[0])}, is "
                                 f"a {_say(self._kind, self._form)}; all files of one array must agree in size, "
                                 "bit depth and colour (a PNG and a TIFF may be mixed), and this snippet neither "
                                 "pads nor converts")
            img = pixels()
            if self._samples > 1 and img.ndim == 3:
                img = np.ascontiguousarray(np.moveaxis(img, 2, 0))
            if img.shape != self._plane_shape or img.dtype != self.dtype:
                raise ValueError(f"{name}: decoded as {img.dtype} {img.shape}, not the {_say(kind, form)} of its "
                                 "header (a PNG's tRNS chunk adds an alpha sample); not read")
            self._last = (k, img)
        return self._last[1]


def _endings(names: list[str]) -> str:
    """How many of the names have each ending, the most frequent first: what a glob has to choose from."""
    count: dict[str, int] = {}
    for n in names:
        ending = "." + n.rpartition(".")[2] if "." in n.rpartition("/")[2] else "(none)"
        count[ending] = count.get(ending, 0) + 1
    return ", ".join(f"{n} {e}" for e, n in sorted(count.items(), key=lambda item: (-item[1], item[0]))[:8])


def open_array(src: Source, io: IO) -> Array:
    glob = src.params.get("glob")
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be a member name pattern such as 'images/*.png', got {glob!r}")
    if not src.urls:
        raise ValueError("no urls: each url names one zip that holds the images")
    if len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls name the same zip twice")
    files: list[File] = []
    for url in src.urls:
        if any(ch in url.partition("::")[2] for ch in "*?["):
            raise ValueError(f"{url}: a url names the zip that holds the images; the pattern for the images "
                             "inside it goes in params.glob")
        z, infos = _open_zip(url, io)
        found = sorted((i for i in infos if fnmatchcase(i.filename, glob)), key=lambda i: i.filename)
        if not found:
            names = [i.filename for i in infos]
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; it holds {len(names)} files "
                             f"({_endings(names)}), the first of them {names[:5]}")
        files += [(z, i) for i in found]
    return _Planes(files, _member(files[0]))
