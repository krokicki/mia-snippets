"""Grey pictures of differing height and width, chosen by glob from the members of a zip, one picture per z plane
(zyx, uint8), where the PNG files that hold them are of three kinds: 8 bit grey (colour type 0), 8 bit RGB (colour
type 2) and palette (colour type 3). Every file is read as one grey plane: a grey sample as stored, an RGB pixel as
the value its three samples share, a palette index as the grey of its palette entry. A pixel whose R, G and B
differ is a colour, which this snippet does not turn into a grey: the file raises.

An array has one shape, so every plane is a canvas (height, width): a picture's pixels sit unchanged in the centre
of its plane and the rest of the plane is 0. Nothing is cropped or resampled.

Each url names one zip; `params.glob` picks the pictures inside it. The canvas is `params.canvas`, or, without it,
the largest height and the largest width among the pictures, which `open_array` reads from every picture's PNG
header (IHDR). No pixel is decoded at open; `read` decodes the pictures it needs.
"""
import struct
import zlib
from fnmatch import fnmatchcase
from typing import BinaryIO, NamedTuple
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 26               # signature, IHDR length and tag, width, height, bit depth, colour type
COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
READ = {0: (8,), 2: (8,), 3: (1, 2, 4, 8)}     # colour type -> the bit depths this snippet reads
READS = ("this snippet reads grey pictures of 8 bits: grey PNGs (colour type 0), RGB PNGs whose three samples "
         "are equal (colour type 2) and palette PNGs whose colours are greys (colour type 3), without transparency")
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
INFLATE = 1024              # bytes of a deflated member that are inflated for its first PNG_HEAD bytes
GAP = 1 << 20               # headers closer together in the zip than io's 1 MiB blocks are read in one request ...
RUN = 32 << 20              # ... of at most this many bytes
LISTED = 20                 # folders an error lists

Size = tuple[int, int]      # height, width


class Head(NamedTuple):
    height: int
    width: int
    bits: int
    colour: int

    @property
    def kind(self) -> str:
        return COLOURS.get(self.colour, f"colour type {self.colour}") + f" of {self.bits} bits"

    @property
    def read(self) -> bool:
        return self.bits in READ.get(self.colour, ())


class _Zip:
    """One zip: read by range where `io.open` can (a plain URL, a stored member of an outer zip), else staged whole
    (a deflated member of an outer zip, a server without Range). A zip in the raw cache is a local file either way."""

    def __init__(self, url: str, io: IO):
        self.url = url
        try:
            try:                # a server that ignores Range says so at the first read, not at open
                self.f: BinaryIO = io.open(url)
                infos = ZipFile(self.f).infolist()
            except NeedsFetch:
                self.f = open(io.fetch(url), "rb")
                infos = ZipFile(self.f).infolist()
            self.infos = [i for i in infos if not i.is_dir()]
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}); a url names the zip that holds the pictures, and "
                             "params.glob the pictures inside it") from None
        self.length = self.f.seek(0, 2)
        try:                    # a local file is read a header at a time; by range any read costs its 1 MiB blocks
            self.f.fileno()
            self.gap = 0
        except OSError:
            self.gap = GAP

    def name(self, info: ZipInfo) -> str:
        return f"{self.url}::{info.filename}"

    def _bytes(self, start: int, end: int) -> bytes:
        self.f.seek(start)
        return self.f.read(end - start)

    def _span(self, info: ZipInfo, data: int) -> tuple[int, int]:
        """The bytes of the zip that hold the member's local header and the first `data` bytes after it, in all
        likelihood: the local header's extra field may be longer than the directory's."""
        start = info.header_offset
        return start, min(self.length, start + 30 + len(info.filename.encode()) + len(info.extra) + SLACK + data)

    def _data(self, info: ZipInfo, buf: bytes, at: int) -> int:
        """Where in `buf` the member's data starts, from its local header at `buf[at:]`."""
        local = buf[at:at + 30]
        if info.flag_bits & 1:
            raise ValueError(f"{self.name(info)} is encrypted")
        if info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
            raise ValueError(f"{self.name(info)}: zip compression method {info.compress_type}; this snippet reads "
                             "stored and deflated members")
        if len(local) < 30 or local[:4] != b"PK\x03\x04":
            raise ValueError(f"{self.name(info)}: no local header at offset {info.header_offset} of the zip")
        name, extra = struct.unpack("<2H", local[26:30])
        return at + 30 + name + extra

    def member(self, info: ZipInfo) -> bytes:
        """The member's bytes, inflated, its length and CRC checked. Header and data are one read of the zip, so
        by range a member is one request (or a few side by side), not one per block."""
        start, end = self._span(info, info.compress_size)
        buf = self._bytes(start, end)
        at = self._data(info, buf, 0)
        if at + info.compress_size > len(buf):          # a local header longer than allowed for
            buf, at = self._bytes(start + at, start + at + info.compress_size), 0
        raw = buf[at:at + info.compress_size]
        try:
            data = raw if info.compress_type == ZIP_STORED else zlib.decompressobj(-15).decompress(
                raw, info.file_size + 1)
        except zlib.error as e:
            raise ValueError(f"{self.name(info)}: its deflate stream is broken ({e})") from None
        if len(raw) != info.compress_size or len(data) != info.file_size or zlib.crc32(data) != info.CRC:
            raise ValueError(f"{self.name(info)}: {len(data)} bytes that do not match the length ({info.file_size}) "
                             "and CRC the zip's directory gives")
        return data

    def heads(self, infos: list[ZipInfo]) -> list[Head]:
        """The PNG header of each member, in the order given, nothing decoded. By range, members that lie within
        1 MiB of each other in the zip are read in one run of at most RUN bytes: io fetches whole 1 MiB blocks
        anyway, and a run is a few requests where a read per header is one each."""
        order = sorted(range(len(infos)), key=lambda k: infos[k].header_offset)
        heads: dict[int, Head] = {}
        i = 0
        while i < len(order):
            start, end = self._span(infos[order[i]], INFLATE)
            j = i + 1
            while j < len(order):
                s, e = self._span(infos[order[j]], INFLATE)
                if s - end > self.gap or e - start > RUN:
                    break
                end, j = max(end, e), j + 1
            buf = self._bytes(start, end)
            for k in order[i:j]:
                heads[k] = self._head(infos[k], buf, infos[k].header_offset - start)
            i = j
        return [heads[k] for k in range(len(infos))]

    def _head(self, info: ZipInfo, buf: bytes, at: int) -> Head:
        data, want = self._data(info, buf, at), min(PNG_HEAD, info.file_size)
        raw = buf[data:data + min(info.compress_size, INFLATE)]
        if info.compress_type == ZIP_STORED:
            png = raw[:want]
        else:
            try:
                png = zlib.decompressobj(-15).decompress(raw, want)
            except zlib.error:
                png = b""
        if len(png) < want:     # a longer local header, or a deflate stream that needs more input: the member whole
            png = self.member(info)[:want]
        return _ihdr(png, self.name(info))


class Picture(NamedTuple):
    zip: _Zip
    info: ZipInfo

    @property
    def name(self) -> str:
        return self.zip.name(self.info)


def _ihdr(png: bytes, name: str) -> Head:
    """Height, width, bit depth and colour type from the first PNG_HEAD bytes of a file."""
    if len(png) < PNG_HEAD or png[:8] != PNG_MAGIC or png[12:16] != b"IHDR":
        raise ValueError(f"{name} is not a PNG (it starts {png[:8]!r})")
    w, h, bits, colour = struct.unpack(">IIBB", png[16:PNG_HEAD])
    if not h or not w:
        raise ValueError(f"{name}: its PNG header gives the size {h}x{w} (height x width)")
    return Head(h, w, bits, colour)


def _grey(data: bytes, head: Head, name: str) -> np.ndarray:
    """The picture as (height, width) uint8: a grey sample as stored, an RGB pixel or a palette index as the value
    that R, G and B share. A pixel whose three samples differ raises: no channel is chosen and no mean is taken."""
    if not head.read:
        raise ValueError(f"{name} is a PNG of {head.kind} a sample; {READS}")
    img = np.asarray(imagecodecs.png_decode(data))      # libpng: a palette index comes back as its R, G, B
    shape = (head.height, head.width) if head.colour == 0 else (head.height, head.width, 3)
    if img.dtype != np.uint8 or img.shape != shape:     # an alpha sample that a tRNS chunk adds: the header has none
        raise ValueError(f"{name}: a PNG of {head.kind}, {head.height}x{head.width}, decoded as {img.dtype} "
                         f"{img.shape}, not {shape}: it has transparency (a tRNS chunk); {READS}")
    if head.colour == 0:
        return img
    r, g, b = img[..., 0], img[..., 1], img[..., 2]
    differ = (r != g) | (g != b)
    if differ.any():
        y, x = (int(v) for v in np.argwhere(differ)[0])
        raise ValueError(f"{name} ({head.kind}) is a colour picture, not a grey one: {int(differ.sum())} of its "
                         f"{head.height}x{head.width} pixels have R, G, B that differ, the first ({int(r[y, x])}, "
                         f"{int(g[y, x])}, {int(b[y, x])}) at row {y}, column {x}. No channel is chosen and no mean "
                         f"taken; {READS}")
    return r


class _Planes:
    axes = "zyx"                # z is there for one picture too
    dtype = np.dtype("uint8")
    access = "plane"            # one file per z plane: any y/x region costs decoding that whole picture
    voxel_size_nm = None        # a PNG's pHYs chunk, a print density where there is one, is not read

    def __init__(self, pictures: list[Picture], canvas: Size, measured: bool):
        self._pictures, self._canvas, self._measured = pictures, canvas, measured
        self.shape = (len(pictures), *canvas)
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._pictures))[z])[idx]      # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._pictures))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self._canvas, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k: picture k, decoded whole, in the centre of a canvas of zeros."""
        if self._last is None or self._last[0] != k:
            picture, (H, W) = self._pictures[k], self._canvas
            data = picture.zip.member(picture.info)
            head = _ihdr(data[:PNG_HEAD], picture.name)
            h, w = head.height, head.width
            if h > H or w > W:      # before decoding: a picture too large costs its bytes only
                hint = ("the file changed since open" if self._measured else
                        "nothing is cropped, so give a canvas that holds the largest picture, or leave "
                        "params.canvas out: the snippet then measures the largest height and width itself and "
                        "y and x of the array's shape are the canvas")
                raise ValueError(f"{picture.name} is {h}x{w} (height x width) and does not fit the canvas "
                                 f"{H}x{W}; {hint}")
            y, x = (H - h) // 2, (W - w) // 2
            plane = np.zeros((H, W), np.uint8)
            plane[y:y + h, x:x + w] = _grey(data, head, picture.name)
            self._last = (k, plane)
        return self._last[1]


def _files(n: int) -> str:
    return f"{n} file{'s'[:n != 1]}"


def _folders(z: _Zip) -> str:
    """What a glob is written from: the zip's folders, with the number of files of each extension and a first file."""
    folders: dict[str, tuple[dict[str, int], str]] = {}
    for info in z.infos:
        folder, _, base = info.filename.rpartition("/")
        ext = base.rpartition(".")[2].lower() if "." in base else "(no extension)"
        counts, _ = folders.setdefault(folder, ({}, info.filename))
        counts[ext] = counts.get(ext, 0) + 1
    said = [f"{folder + '/' if folder else '(top level)'}: "
            + ", ".join(f"{n} .{e}" for e, n in sorted(counts.items())) + f", e.g. {first!r}"
            for folder, (counts, first) in sorted(folders.items())[:LISTED]]
    more = f" and {len(folders) - LISTED} more folders" if len(folders) > LISTED else ""
    return (f"{z.url} holds {_files(len(z.infos))} in {len(folders)} folder{'s'[:len(folders) != 1]}: "
            f"{'; '.join(said)}{more}")


def _measure(pictures: list[Picture]) -> Size:
    """The largest height and the largest width among the pictures, from the PNG header of every one. A file of a
    kind that is not read raises here, with how many there are of each kind."""
    heads: list[Head] = []
    k = 0
    while k < len(pictures):    # the files of one zip follow each other
        n = k
        while n < len(pictures) and pictures[n].zip is pictures[k].zip:
            n += 1
        heads += pictures[k].zip.heads([p.info for p in pictures[k:n]])
        k = n
    kinds: dict[str, int] = {}
    for head in heads:
        kinds[head.kind] = kinds.get(head.kind, 0) + 1
    unread = [k for k, head in enumerate(heads) if not head.read]
    if unread:
        said = ", ".join(f"{n} {kind}" for kind, n in sorted(kinds.items(), key=lambda kv: -kv[1]))
        raise ValueError(f"{pictures[unread[0]].name} is a PNG of {heads[unread[0]].kind} a sample, the first of "
                         f"{_files(len(unread))} of a kind that is not read; the {_files(len(heads))} that "
                         f"params.glob matches are: {said}. {READS[0].upper()}{READS[1:]}")
    return max(head.height for head in heads), max(head.width for head in heads)


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    glob, canvas = src.params.get("glob"), src.params.get("canvas")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "without it the snippet measures the largest height and width itself")
    if not src.urls or len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls must name each zip once")
    pictures: list[Picture] = []
    for url in src.urls:
        if any(ch in url.partition("::")[2] for ch in "*?["):
            raise ValueError(f"{url}: a url names the zip that holds the pictures; the pattern for the pictures "
                             "inside it goes in params.glob")
        z = _Zip(url, io)
        if not isinstance(glob, str) or not glob:
            raise ValueError(f"params.glob is needed, a pattern over member names such as 'images/*/*.png' (`*` "
                             f"also crosses `/`), got {glob!r}. {_folders(z)}")
        found = sorted((i for i in z.infos if fnmatchcase(i.filename, glob)), key=lambda i: i.filename)
        if not found:
            raise ValueError(f"no member matches params.glob {glob!r}. {_folders(z)}")
        pictures += [Picture(z, i) for i in found]
    if canvas is None:
        return _Planes(pictures, _measure(pictures), True)
    return _Planes(pictures, (canvas[0], canvas[1]), False)
