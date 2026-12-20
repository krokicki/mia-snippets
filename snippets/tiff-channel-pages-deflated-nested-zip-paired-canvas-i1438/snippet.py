"""TIFFs of differing height and width, chosen by glob from the members of a zip, one file per z plane on a centred
canvas: files whose pages are channels (an OME-TIFF of 52 float32 pages: zcyx) and files of one grey page (masks:
zyx), ordered by a key taken from each name and, with `pairs`, held to the files that every paired set has.

The zip may be a large DEFLATED zip nested in another zip. Such a zip cannot be read by range, and staging it whole
means all of it before the first plane. It is read here from the middle of its deflate stream instead:

- a block of a deflate stream can be inflated from its start without what came before, but for the bytes it copies
  from the 32 KiB before it. A block start is found by trying every bit of a stretch of the stream (`_sync`), and
  the stream is inflated from there twice, over two made-up 32 KiB histories that differ in every byte. A byte that
  comes out the same both times does not depend on the unknown history; once 32 KiB in a row agree, everything
  after is exact (`_from`);
- where in the inner zip a block start lies is told by the first local file header that is inflated after it (its
  name is looked up in the inner zip's directory) or by the end of the stream (`_land`);
- the inner zip's directory is the end of the stream (`directory`), and a member is the bytes from its local header
  on, inflated and checked against the CRC the directory gives (`read`).

So a plane costs about its own member, not the zip. Every byte still comes through `io` (range reads of the outer
zip). A small deflated inner zip is staged whole with `io.fetch`, and a stored one or a plain zip is read by range.
"""
import re
import struct
import zlib
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO, Iterator, NamedTuple
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

WINDOW = 1 << 15            # how far back a deflate block may copy from
ZEROS, ONES = bytes(WINDOW), b"\xff" * WINDOW   # two histories that differ in every byte
SCAN = 1 << 14              # bytes of a stream searched for a block start at a time
# Bytes that must inflate without error from a block start. Where the outer zip stores a stretch as it is, the
# stretch is the inner zip's own bytes, and those hold the block starts of its deflated members. Inflating from
# one of them meets, within 64 KiB, the 5 bytes that begin the outer zip's next stored block, and what follows is
# chance, which can go on for a block or two but not for this long
PROOF = 1 << 20
LANDS = 64                  # block starts tried in a row before a place in the stream is given up
CHUNK = 1 << 18             # bytes of a stream inflated at a time
STEP = 8 << 20              # bytes of a stream asked for at a time once a first guess of the need is used up
MARGIN = 1 << 18            # how far before the bytes wanted a new block start is looked for
NEAR = 2 << 20              # a known block start this close before the bytes wanted is read from (more than TAIL)
TAIL = 1 << 20              # bytes of the stream's end inflated first for the inner zip's directory
TAIL_MAX = 256 << 20        # and the most
SMALL = 64 << 20            # a deflated inner zip up to this size is staged whole
SLACK = 1024                # bytes read past a local header as the directory gives it: its extra field may be longer
TRIES = 12
SIG = b"PK\x03\x04"
OFFER_MAX = 40
HEAD = 512                  # bytes that hold a dynamic block's header, tried before PROOF
PIXELS = re.compile(r"<(?:\w+:)?Pixels\b[^>]*>")       # an OME-XML's first Pixels element
READS = ("this snippet reads TIFFs of one series, one sample a pixel: one page (axes YX), or pages that the file "
         "calls channels (tifffile reads its axes as CYX, or its OME-XML has a Pixels element whose SizeC is the "
         "number of pages and whose SizeZ and SizeT are 1)")
Key = tuple[str, ...]


class _Anchor(NamedTuple):
    """A block start of the stream: the inner zip's offset its first byte inflates to, the offset from which the
    bytes inflated from it are exact, and the byte and bit of the stream it lies at (bit 8: a stored block whose
    length field starts that byte)."""
    inner: int
    clean: int
    pos: int
    bit: int


class _Before(Exception):
    """A read before the part of a file that is held."""


class _Lost(ValueError):
    """What is inflated is not the stream: it ends where the stream does not."""


class _End:
    """The last bytes of a file of `size` bytes, as a file: `zipfile` reads a zip's directory from them."""

    def __init__(self, size: int, start: int, data: bytes):
        self._size, self._start, self._data, self._pos = size, start, data, 0

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        self._pos = pos + (0, self._pos, self._size)[whence]
        return self._pos

    def read(self, n: int = -1) -> bytes:
        end = self._size if n is None or n < 0 else min(self._size, self._pos + n)
        if end <= self._pos:
            return b""
        if self._pos < self._start:
            raise _Before()
        data = self._data[self._pos - self._start:end - self._start]
        self._pos = end
        return data


def _shift(raw: bytes, bit: int, n: int) -> bytes:
    """`n` bytes of a bit stream that starts `bit` bits into `raw` (which holds a byte more, but at its end)."""
    if not bit:
        return raw[:n]
    a = np.frombuffer(raw + b"\0", np.uint8)
    return ((a[:n] >> bit) | (a[1:n + 1] << (8 - bit))).astype(np.uint8).tobytes()


class _Stream:
    """A deflated member of a zip, `csize` bytes from `start` of the file `fh` that inflate to `size` bytes: any
    part of what it inflates to, without inflating what lies before."""

    def __init__(self, fh: BinaryIO, start: int, csize: int, size: int, name: str):
        self._fh, self._start, self.csize, self.size, self.name = fh, start, csize, size, name
        self.anchors = [_Anchor(0, 0, 0, 0)]        # the stream's own start
        self.marks: dict[bytes, int] = {}           # member name as its local header writes it -> header offset
        self.tail: tuple[int, bytes] = (size, b"")  # the exact bytes inflated up to the stream's end, and their offset

    def _raw(self, pos: int, n: int) -> bytes:
        self._fh.seek(self._start + pos)
        return self._fh.read(max(0, min(n, self.csize - pos)))

    def _sync(self, pos: int) -> tuple[int, int]:
        """The first block start at or after byte `pos` of the stream, as (byte, bit). A dynamic block starts with
        the bits 0, 0, 1 and two counts of at most 29, and a stored one with a length and its complement; zlib
        says which of those places a deflate stream goes on from for PROOF bytes."""
        while pos < self.csize:
            raw = self._raw(pos, SCAN + PROOF + 5)
            n = min(SCAN, len(raw))
            a = np.frombuffer(raw + bytes(5), np.uint8)
            found: list[tuple[int, int]] = []
            size = a[1:n + 1].astype(np.uint16) | (a[2:n + 2].astype(np.uint16) << 8)
            turned = a[3:n + 3].astype(np.uint16) | (a[4:n + 4].astype(np.uint16) << 8)
            streams = [raw] + [((a[:-1] >> bit) | (a[1:] << (8 - bit))).tobytes()[:len(raw)] for bit in range(1, 8)]
            for q in (np.flatnonzero((size ^ turned) == 0xFFFF) + 1).tolist():   # a stored block's length field
                if self._goes(memoryview(b"\x00" + raw[q:q + PROOF]), pos + q):
                    found.append((q, 8))
                    break
            last = found[0][0] if found else n
            starts = []
            for bit in range(8):
                s = np.frombuffer(streams[bit] + b"\0", np.uint8)
                head = np.flatnonzero(((s[:last] & 7) == 4) & ((s[:last] >> 3) <= 29) & ((s[1:last + 1] & 31) <= 29))
                starts.append(head * 8 + bit)
            for at in np.sort(np.concatenate(starts)).tolist():
                p, bit = divmod(at, 8)
                if self._goes(memoryview(streams[bit])[p:p + PROOF], pos + p):
                    found.append((p, bit))
                    break
            if found:
                p, bit = min(found)
                return pos + p, bit
            pos += n
        raise ValueError(f"{self.name}: no deflate block starts in the last bytes of the stream")

    def _goes(self, data: memoryview, at: int) -> bool:
        try:        # the block's header first, without a history: most places fail here, at little cost
            zlib.decompressobj(-15).decompress(data[:HEAD])
        except zlib.error as e:
            if "too far back" not in str(e):    # a header that holds, and a copy from before the block
                return False
        d = zlib.decompressobj(-15, zdict=ZEROS)
        try:
            d.decompress(data)
        except zlib.error:
            return False
        return not d.eof or at + len(data) >= self.csize

    def _from(self, pos: int, bit: int, ahead: int) -> Iterator[tuple[bytes, int]]:
        """Inflate from the block start at (pos, bit), about `ahead` bytes of the stream asked for at first. Gives
        the bytes piece by piece, each with the number of bytes inflated so far that end in one which depends on
        what came before the block start: everything after that count is exact."""
        fresh = pos == 0 and bit == 0
        one = zlib.decompressobj(-15) if fresh else zlib.decompressobj(-15, zdict=ZEROS)
        two = None if fresh else zlib.decompressobj(-15, zdict=ONES)
        lead, bit = (b"\x00", 0) if bit == 8 else (b"", bit)
        done = bad = 0
        while pos < self.csize and not one.eof:
            n = min(max(ahead, CHUNK), self.csize - pos)
            data = lead + _shift(self._raw(pos, n + 1), bit, n)     # a shifted byte holds bits of two
            base = pos - len(lead)      # the byte of the stream that data[0] stands for
            pos, ahead, lead = pos + n, STEP, b""
            view = memoryview(data)
            for k in range(0, len(data), CHUNK):
                piece = one.decompress(view[k:k + CHUNK])
                if two is not None:
                    other = two.decompress(view[k:k + CHUNK])
                    differ = np.flatnonzero(np.frombuffer(piece, np.uint8) != np.frombuffer(other, np.uint8))
                    if differ.size:
                        bad = done + int(differ[-1]) + 1
                done += len(piece)
                if two is not None and done - bad >= WINDOW:
                    two = None      # both histories gave the same last 32 KiB: they give the same from here on
                if piece:
                    yield piece, bad
                if one.eof:
                    # the last block ends in the stream's last byte, which a shift may spread over two
                    if self.csize - (base + min(k + CHUNK, len(data)) - len(one.unused_data)) > 1:
                        raise _Lost(f"{self.name}: its deflate stream ends before its member does")
                    break
        if not one.eof:
            raise _Lost(f"{self.name}: its deflate stream does not end where its member does")

    def _land(self, guess: int) -> _Anchor:
        """A new block start at or after byte `guess` of the stream, with the inner offset it inflates to: told by
        the first local header of a known member inflated after it, else by the stream's end."""
        for _ in range(LANDS):
            pos, bit = self._sync(guess)
            out, bad, seen = bytearray(), 0, 0
            try:
                for piece, bad in self._from(pos, bit, NEAR):
                    out += piece
                    while (i := out.find(SIG, seen)) >= 0:
                        if len(out) < i + 30 or len(out) < i + 30 + int.from_bytes(out[i + 26:i + 28], "little"):
                            break       # the header is not all here yet
                        name = bytes(out[i + 30:i + 30 + int.from_bytes(out[i + 26:i + 28], "little")])
                        at = self.marks.get(name)
                        if at is not None and i >= bad:
                            return self._keep(_Anchor(at - i, at - i + bad, pos, bit))
                        seen = i + 1
                    else:
                        seen = max(seen, len(out) - 3)
            except (zlib.error, _Lost):     # not a block start of this stream after all: the next one is tried
                guess = pos + 1
                continue
            start = self.size - len(out)
            if start < 0:
                raise ValueError(f"{self.name}: its end inflates to more than the {self.size} bytes it should hold")
            self.tail = (start + bad, bytes(out[bad:]))
            return self._keep(_Anchor(start, start + bad, pos, bit))
        raise ValueError(f"{self.name}: no deflate block start was found near byte {guess} of its stream")

    def _keep(self, anchor: _Anchor) -> _Anchor:
        self.anchors = sorted({*self.anchors, anchor})
        return anchor

    def _guess(self, inner: int) -> int:
        """About where in the stream the inner offset lies: on the line between the block starts known around it."""
        lo = max(x for x in self.anchors if x.inner <= inner)
        hi = min((x for x in self.anchors if x.inner > inner), default=_Anchor(self.size, self.size, self.csize, 0))
        along = (inner - lo.inner) * (hi.pos - lo.pos) // max(1, hi.inner - lo.inner)
        return min(self.csize - 1, lo.pos + along)

    def directory(self) -> list[ZipInfo]:
        """The inner zip's members, from its directory at the end of the stream."""
        span = TAIL
        while True:
            self._land(max(0, self.csize - span))
            try:
                with ZipFile(_End(self.size, *self.tail)) as zf:    # type: ignore[arg-type]
                    infos = zf.infolist()
                break
            except _Before:
                if span >= min(self.csize, TAIL_MAX):
                    raise ValueError(f"{self.name}: its directory was not found in the last {span} bytes of its "
                                     "deflate stream") from None
                span *= 4
            except BadZipFile as e:
                raise ValueError(f"{self.name} is not a zip ({e}); a url names the zip that holds the images, and "
                                 "params.glob the images inside it") from e
        self.marks = {i.orig_filename.encode("utf-8" if i.flag_bits & 0x800 else "cp437"): i.header_offset
                      for i in infos}
        return infos

    def read(self, a: int, b: int) -> bytes:
        """Bytes [a, b) of the inner zip."""
        margin, last = MARGIN, None
        for _ in range(TRIES):
            anchor = max(x for x in self.anchors if x.clean <= a)
            if a - anchor.inner > NEAR and anchor != last:
                # a nearer start: where the offset a margin before `a` should lie. One that turns out to lie after
                # `a` is a known place above it, and the next guess is made from there with twice the margin
                landed = self._land(self._guess(max(0, a - margin)))
                margin *= 2
                if landed.clean > a or landed == anchor:
                    last = anchor if landed == anchor else None
                    continue
                anchor = landed
            last = None
            skip, need = a - anchor.inner, b - anchor.inner
            out, bad = bytearray(), 0
            for piece, bad in self._from(anchor.pos, anchor.bit, need + (need >> 10) + PROOF):
                out += piece
                if len(out) >= need:
                    break
            if len(out) < need:
                raise ValueError(f"{self.name}: bytes {a}..{b} lie past the {self.size} bytes it inflates to")
            if bad <= skip:
                return bytes(out[skip:need])
            # bytes wanted depend on what lies before this start: it is exact only later, so an earlier one is used
            self.anchors.remove(anchor)
            self._keep(anchor._replace(clean=anchor.inner + bad))
            margin *= 2
        raise ValueError(f"{self.name}: bytes {a}..{b} of it could not be inflated from the middle of its deflate "
                         f"stream in {TRIES} tries (block starts known at inner offsets "
                         f"{[x.inner for x in self.anchors][:OFFER_MAX]})")


class _Zip:
    """One zip: its members, and a member's bytes inflated and checked."""

    def __init__(self, url: str, io: IO):
        self.url, self.zf, self.stream = url, None, None
        outer, sep, member = url.partition("::")
        try:
            try:
                fh: BinaryIO = io.open(url)     # a plain url or a stored member of an outer zip: read by range
            except NeedsFetch:                  # a deflated member of an outer zip, a server without Range
                info = None
                if sep:
                    try:
                        whole = io.open(outer)
                        with ZipFile(whole) as z:
                            info = z.getinfo(member)
                    except NeedsFetch:
                        info = None
                if info is not None and info.compress_type == ZIP_DEFLATED and info.compress_size > SMALL:
                    if info.flag_bits & 1:
                        raise ValueError(f"{url} is encrypted")
                    whole.seek(info.header_offset)
                    head = whole.read(30)
                    if len(head) != 30 or head[:4] != SIG:
                        raise ValueError(f"{url}: no local header where the outer zip's directory says")
                    start = info.header_offset + 30 + sum(struct.unpack("<2H", head[26:30]))
                    self.stream = _Stream(whole, start, info.compress_size, info.file_size, url)
                    self.infos = [i for i in self.stream.directory() if not i.is_dir()]
                    return
                fh = open(io.fetch(url), "rb")
            self.zf = ZipFile(fh)
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}); a url names the zip that holds the images, and "
                             "params.glob the images inside it") from e
        self.infos = [i for i in self.zf.infolist() if not i.is_dir()]

    def read(self, info: ZipInfo) -> bytes:
        if self.zf is not None:
            return self.zf.read(info)       # zipfile inflates the member and checks its CRC
        name = f"{self.url}::{info.filename}"
        if info.flag_bits & 1 or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
            raise ValueError(f"{name} is encrypted or packed by method {info.compress_type}; stored and deflated "
                             "members are read")
        s = self.stream
        at = info.header_offset
        raw = s.read(at, min(s.size, at + 30 + len(info.orig_filename.encode()) + SLACK + info.compress_size))
        if raw[:4] != SIG:
            raise ValueError(f"{name}: no local header at offset {at} of the inner zip")
        first = 30 + sum(struct.unpack("<2H", raw[26:30]))
        if first + info.compress_size > len(raw):       # an extra field longer than SLACK
            raw = s.read(at, at + first + info.compress_size)
        data = raw[first:first + info.compress_size]
        try:
            if info.compress_type == ZIP_DEFLATED:
                data = zlib.decompress(data, -15, max(1, info.file_size))
        except zlib.error as e:
            raise ValueError(f"{name} does not inflate ({e})") from e
        if len(data) != info.file_size or zlib.crc32(data) != info.CRC:
            raise ValueError(f"{name}: {len(data)} bytes that do not have the length ({info.file_size}) or the CRC "
                             "its zip's directory gives")
        return data


class _File:
    """One TIFF: its zip, its member and the name errors call it by."""

    def __init__(self, z: _Zip, info: ZipInfo):
        self.zip, self.info = z, info
        self.name = f"{z.url}::{info.filename}"
        self.size: tuple[int, int] | None = None    # (height, width), once the file was read

    def pixels(self) -> np.ndarray:
        """The file decoded whole, as (pages, height, width); `paged` says whether the file calls them channels."""
        data = self.zip.read(self.info)
        try:
            tif = tifffile.TiffFile(BytesIO(data))
        except (tifffile.TiffFileError, struct.error) as e:
            raise ValueError(f"{self.name} is not a TIFF ({e}; its first bytes are {data[:8]!r}); {READS}") from e
        with tif:
            if not len(tif.pages) or not len(tif.series):
                raise ValueError(f"{self.name} starts like a TIFF but holds no image")
            page, series = tif.pages[0], tif.series[0]
            kept = [(a, n) for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX"]
            axes = "".join(a for a, _ in kept)
            said = PIXELS.search(page.description or "")
            sizes = {k: int(v) for k, v in re.findall(r'\bSize([CZT])\s*=\s*"(\d+)"', said[0])} if said else {}
            channels = len(kept) == 3 and axes[1:] == "YX" and (
                axes[0] == "C" or (sizes.get("C") == kept[0][1] and sizes.get("Z", 1) == sizes.get("T", 1) == 1))
            if len(tif.series) != 1 or not (axes == "YX" or channels) or int(page.samplesperpixel) != 1:
                raise ValueError(f"{self.name}: a TIFF of {len(tif.pages)} pages in {len(tif.series)} series, the "
                                 f"first with axes {series.axes!r} {tuple(series.shape)}, {series.dtype} samples, "
                                 f"{page.samplesperpixel} a pixel, OME-XML Pixels sizes {sizes or 'none'}; {READS}")
            img = np.asarray(tif.asarray(series=0)).reshape([n for _, n in kept])
        self.paged = img.ndim == 3
        img = img if self.paged else img[None]
        self.size = (int(img.shape[1]), int(img.shape[2]))
        return img

    def measure(self) -> tuple[int, int]:
        if self.size is None:
            self.pixels()
        return self.size        # type: ignore[return-value]


def _dtype(found: np.dtype) -> np.dtype:
    """What an array of such files holds: unsigned files of 8 and 16 bits mix, so both are uint16."""
    return np.dtype("uint16") if found.kind == "u" and found.itemsize <= 2 else np.dtype(found.name)


def _run(index: np.ndarray) -> slice | np.ndarray:
    """An index array as a slice when it counts up by one (the usual region), else as it is."""
    if index.size == 1 or (index.size > 1 and index[1] - index[0] == 1):
        return slice(int(index[0]), int(index[-1]) + 1)
    return index


class _Canvas:
    access = "plane"            # one file per z plane: any region of it costs inflating and decoding that file
    voxel_size_nm = None        # the files of one array need not share a pixel size, and a plane has one grid

    def __init__(self, files: list[_File], partners: list[list[_File]], canvas: tuple[int, int], measured: bool,
                 first: tuple[_File, np.ndarray]):
        self._files, self._partners, self._canvas, self._measured = files, partners, canvas, measured
        self._first, img = first[0], first[1]
        self._paged, self._pages = first[0].paged, int(img.shape[0])
        self.dtype = _dtype(img.dtype)
        self.axes = "zcyx" if self._paged else "zyx"
        self.shape = (len(files), self._pages, *canvas) if self._paged else (len(files), *canvas)
        self._last: tuple[_File, np.ndarray] | None = first     # the last file decoded

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # each axis as the indices it takes: an int gives a 0-d array (IndexError when out of range, like numpy)
        index = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        planes, rows, cols = index[0].ravel(), index[-2].ravel(), index[-1].ravel()
        chans = index[1].ravel() if self._paged else np.zeros(1, int)
        out = np.zeros((planes.size, chans.size, rows.size, cols.size), self.dtype)
        for i, k in enumerate(planes.tolist()):
            if not (chans.size and rows.size and cols.size):
                break
            img = self._image(k)            # decoded whatever the region: its size says where the fill is
            (h, w), (H, W) = img.shape[1:], self._canvas
            top, left = (H - h) // 2, (W - w) // 2
            # the rows and columns asked for that lie in the image: one run of the region, as it is a slice
            inside_y = np.flatnonzero((rows >= top) & (rows < top + h))
            inside_x = np.flatnonzero((cols >= left) & (cols < left + w))
            if not (inside_y.size and inside_x.size):
                continue
            block = img[:, _run(rows[inside_y] - top)][:, :, _run(cols[inside_x] - left)]
            ys, xs = slice(inside_y[0], inside_y[-1] + 1), slice(inside_x[0], inside_x[-1] + 1)
            out[i, :, ys, xs] = block[chans]
        return out.reshape(tuple(n for axis in index for n in axis.shape))

    def _image(self, k: int) -> np.ndarray:
        """File k decoded whole and checked against the array and its partners: (pages, h, w)."""
        file = self._files[k]
        if self._last is not None and self._last[0] is file:
            img = self._last[1]
        else:
            self._last = None           # the last file's pixels go before the next one's come
            img = file.pixels()
            self._last = (file, img)
        (h, w), (H, W) = img.shape[1:], self._canvas
        if file.paged != self._paged or img.shape[0] != self._pages or _dtype(img.dtype) != self.dtype:
            raise ValueError(
                f"{file.name} holds {img.shape[0]} {'channel pages' if file.paged else 'page'} of {img.dtype}, and "
                f"the array is {self._pages} {'channel pages' if self._paged else 'page'} of {self.dtype} a file, "
                f"as {self._first.name} is; an array holds files of one kind, so choose them apart with params.glob")
        if h > H or w > W:
            hint = ("the file changed since open" if self._measured else
                    "nothing is cropped, so give a canvas that holds the largest image")
            raise ValueError(f"{file.name}: the image is {h}x{w} (height x width), larger than the canvas {H}x{W}; "
                             f"{hint}")
        for theirs in self._partners:
            other = theirs[k]
            if other.zip.stream is None and other.measure() != (h, w):  # one read from the middle of a stream is
                oh, ow = other.measure()                                # a member: not paid to check a size
                raise ValueError(f"{file.name} is {h}x{w} (height x width) and its partner {other.name} is "
                                 f"{oh}x{ow}: each would sit in the centre of its plane by itself, and the files "
                                 "do not say how one lies on the other")
        return img


def _natural(key: Key) -> list[list[tuple[int, int | str]]]:
    """Sort key under which digit runs compare as numbers (core 90 before core 100), and before any other text."""
    return [[(0, int(t)) if t.isdigit() else (1, t) for t in re.split(r"(\d+)", part) if t] for part in key]


def _some(items: list, limit: int = OFFER_MAX, sep: str = ", ") -> str:
    return sep.join(str(i) for i in items[:limit]) + (f"{sep}... ({len(items)} in all)" if len(items) > limit else "")


def _offer(infos: list[ZipInfo]) -> str:
    """What a zip holds, as file counts by folder and extension: an error's reader chooses a glob from it."""
    counts: dict[str, dict[str, int]] = {}
    for info in infos:
        folder, _, base = info.filename.rpartition("/")
        ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
        by_ext = counts.setdefault(folder + "/" if folder else "(top level)", {})
        by_ext[ext] = by_ext.get(ext, 0) + 1
    lines = [f"{folder!r}: " + ", ".join(f"{n} {ext}" for ext, n in sorted(by_ext.items()))
             for folder, by_ext in sorted(counts.items())]
    return f"it holds {len(infos)} files: " + _some(lines, sep="; ")


def _keyed(zips: list[_Zip], glob: str, rx: re.Pattern | None, param: str) -> dict[Key, _File]:
    """The files a glob chooses in the zips, by key; no match, a name the key does not fit and two files of one
    key raise."""
    by_key: dict[Key, _File] = {}
    for z in zips:
        matched = sorted((i for i in z.infos if fnmatchcase(i.filename, glob)), key=lambda i: i.filename)
        if not matched:
            raise ValueError(f"no member of {z.url} matches {param} {glob!r}; {_offer(z.infos)}")
        for info in matched:
            file = _File(z, info)
            base = info.filename.rpartition("/")[2]
            if rx is None:
                k: Key = (base.rpartition(".")[0] or base,)
            else:
                m = rx.fullmatch(base)
                if m is None:
                    names = [i.filename.rpartition("/")[2] for i in matched]
                    raise ValueError(f"params.key {rx.pattern!r} does not match the base name {base!r} of "
                                     f"{file.name}; it is matched against the whole base name of every file, "
                                     f"extension included. {param} matches: {_some(names, 12)}")
                k = tuple(g or "" for g in m.groups())
            if k in by_key:
                raise ValueError(f"{by_key[k].name} and {file.name} have the same key {k}; "
                                 + ("params.key must tell the files of one array apart" if rx is not None else
                                    "without params.key the key is the base name without its extension"))
            by_key[k] = file
    return by_key


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, key, canvas, pairs, unpaired = (p.get(k) for k in ("glob", "key", "canvas", "pairs", "unpaired"))
    if not src.urls:
        raise ValueError("no urls: each url names a zip that holds the images, and params.glob the images inside it")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if unpaired is not None and (unpaired != "drop" or pairs is None):
        raise ValueError(f"params.unpaired is 'drop' or absent, and goes with params.pairs; got {unpaired!r}. "
                         "Without it files that a paired set lacks raise at open with their names")
    if pairs is not None and not (isinstance(pairs, list) and pairs and all(
            isinstance(s, str) and s.rpartition("::")[0] and s.rpartition("::")[2] for s in pairs)):
        raise ValueError(f"params.pairs must be a list of '<zip url>::<glob>', the other file sets of the same "
                         f"images (a raw's masks, a mask's raw and the other masks), got {pairs!r}")
    rx = None
    if key is not None:
        if not isinstance(key, str) or not key:
            raise ValueError(f"params.key must be a regular expression with a capture group, got {key!r}")
        try:
            rx = re.compile(key)
        except re.error as e:
            raise ValueError(f"params.key {key!r} is not a regular expression: {e}") from None
        if not rx.groups:
            raise ValueError(f"params.key {key!r} has no capture group; a file's key is what its groups capture")
    if len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls name the same zip twice")
    opened: dict[str, _Zip] = {}

    def zipped(url: str) -> _Zip:
        if url not in opened:
            opened[url] = _Zip(url, io)
        return opened[url]

    zips = [zipped(url) for url in src.urls]
    if not isinstance(glob, str) or not glob:
        offer = "; ".join(f"{z.url}: {_offer(z.infos)}" for z in zips)
        raise ValueError(f"params.glob must be a member name pattern such as 'images/*.tif', got {glob!r}. {offer}")
    by_key = _keyed(zips, glob, rx, "params.glob")
    sets = [_keyed([zipped(s.rpartition("::")[0])], s.rpartition("::")[2], rx, f"params.pairs {s!r}")
            for s in pairs or []]
    common = set(by_key).intersection(*sets)
    lone = [(what, sorted((k for k in keys if k not in common), key=_natural), keys)
            for what, keys in [("params.glob", by_key), *((f"params.pairs {s!r}", t) for s, t in zip(pairs or [], sets))]]
    if any(missing for _, missing, _ in lone) and unpaired != "drop":
        raise ValueError(
            f"the file sets do not hold the same images: {len(common)} keys are in all of them; "
            + "; ".join(f"{what} chooses {len(keys)} files, {len(missing)} of them without a partner in every "
                        f"other set" + (f" ({_some([keys[k].info.filename for k in missing], 8)})" if missing else "")
                        for what, missing, keys in lone)
            + ". Every array of a binding takes the same sets (its own glob and params.pairs) and params.key holds "
              "what a file shares with its partners; params.unpaired: drop leaves out the files without partners "
              "in every array alike")
    if not common:
        raise ValueError(f"no key is in every file set: params.glob gives keys such as {_some(sorted(by_key), 3)} "
                         f"and params.pairs {_some([_some(sorted(t), 3) for t in sets], sep=' | ')}; params.key "
                         "must hold what a file shares with its partners")
    order = sorted(common, key=_natural)
    files = [by_key[k] for k in order]
    partners = [[t[k] for k in order] for t in sets]
    streamed = [z.url for z in zips if z.stream is not None]
    if canvas is None and streamed:
        raise ValueError(f"params.canvas is needed: {streamed[0]} is a deflated zip inside a zip, read from the "
                         f"middle of its deflate stream, and measuring the largest of its {len(files)} images would "
                         "inflate all of it. Bind the masks of the same images first, without canvas: y and x of "
                         "the shape harness smoke reports for them is the canvas of every array")
    # what the array is, from the file that lies first in its zip: the nearest to read
    first = min(files, key=lambda f: (src.urls.index(f.zip.url), f.info.header_offset))
    img = first.pixels()
    if canvas is not None:
        size, measured = (canvas[0], canvas[1]), False
    else:
        sizes = [f.measure() for f in files]
        size, measured = (max(s[0] for s in sizes), max(s[1] for s in sizes)), True
    h, w = img.shape[1:]
    if h > size[0] or w > size[1]:
        raise ValueError(f"{first.name}: the image is {h}x{w} (height x width), larger than params.canvas "
                         f"{size[0]}x{size[1]}; nothing is cropped, so give a canvas that holds the largest image")
    return _Canvas(files, partners, size, measured, (first, img))
