"""Colour PNG pictures of differing height and width, chosen by glob from the members of a zip, one picture per z
plane with R, G, B as the c axis (zcyx, uint8). One array may mix 8 bit RGB, 8 bit RGB with alpha (PNG colour types
2 and 6) and palette PNGs of 1, 2, 4 or 8 bits (colour type 3, each index read as its palette colour), with a tRNS
chunk or without. Alpha is never a channel: `params.transparent` says what a pixel of alpha 0 reads as.

An array has one shape, so every plane is `params.canvas` (height, width): a picture's pixels sit unchanged in the
centre of its plane and the rest of the plane is `params.fill`. Nothing is cropped or resampled.

`open_array` reads the zip's directory and no picture. The files of one glob are divided into arrays by what the
directory says of them: their names (`glob`) and their length in bytes (`min_bytes`, `max_bytes`), never by a
height or width, which only a file's own bytes hold. The sizes are measured, from the PNG headers of the array's
files, only by a binding without `canvas`, whose error states them.
"""
import struct
import zlib
from fnmatch import fnmatchcase
from typing import BinaryIO, NamedTuple
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 26               # signature, IHDR length and tag, width, height, bit depth, colour type
COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
READ = {2: (8,), 6: (8,), 3: (1, 2, 4, 8)}     # colour type -> the bit depths this snippet reads
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
INFLATE = 1024              # bytes of a deflated member that are inflated for its first PNG_HEAD bytes
GAP = 1 << 20               # headers closer together in the zip than io's 1 MiB blocks are read in one request ...
RUN = 32 << 20              # ... of at most this many bytes
LADDER = 100_000            # the lengths an error divides the files at are this, doubled and halved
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


class _Zip:
    """One zip: read by range where `io.open` can (a plain URL, a stored member of an outer zip), else staged whole
    (a deflated member of an outer zip, a server without Range). A zip in the raw cache is a local file either way."""

    def __init__(self, url: str, io: IO):
        try:
            self.f: BinaryIO = io.open(url)
        except NeedsFetch:
            self.f = open(io.fetch(url), "rb")
        self.url = url
        self.infos = [i for i in ZipFile(self.f).infolist() if not i.is_dir()]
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


def _colours(rgb: np.ndarray) -> str:
    """The colours of the pixels given, (n, 3), the most frequent first."""
    values, counts = np.unique(rgb, axis=0, return_counts=True)
    top = np.argsort(-counts, kind="stable")[:3]
    said = ", ".join(f"({', '.join(str(int(v)) for v in values[k])}) on {int(counts[k])}" for k in top)
    return said + (f" and {len(values) - len(top)} other colours" if len(values) > len(top) else "")


def _pixels(data: bytes, name: str, transparent: str | None) -> np.ndarray:
    """The picture as (3, height, width) uint8: R, G, B as the file stores them, a palette index as its colour."""
    head = _ihdr(data[:PNG_HEAD], name)
    if head.bits not in READ.get(head.colour, ()):
        raise ValueError(f"{name} is a PNG of {head.kind} a sample; this snippet reads colour pictures as R, G, B: "
                         "RGB of 8 bits with alpha or without (colour types 6 and 2) and palette PNGs of 1, 2, 4 or "
                         "8 bits (colour type 3)")
    img = np.asarray(imagecodecs.png_decode(data))
    if img.dtype != np.uint8 or img.ndim != 3 or img.shape[:2] != head[:2] or img.shape[2] not in (3, 4):
        raise ValueError(f"{name}: decoded as {img.dtype} {img.shape}, not the 8 bit colour picture of "
                         f"{head.height}x{head.width} that its header ({head.kind}) says; not read")
    rgb = img[..., :3]
    if img.shape[2] == 4:       # alpha: the fourth sample of colour type 6, or what a tRNS chunk gives each pixel
        alpha = img[..., 3]
        clear = alpha == 0
        if transparent is None and not (alpha == 255).all():
            soft = int(((alpha > 0) & (alpha < 255)).sum())
            where = "its fourth sample" if head.colour == 6 else "its tRNS chunk"
            under = f"; under alpha 0 the file stores the colours {_colours(rgb[clear])}" if clear.any() else ""
            raise ValueError(
                f"{name} has transparent pixels ({where}): of {head.height}x{head.width} pixels {int(clear.sum())} "
                f"have alpha 0 and {soft} an alpha of 1 to 254{under}. params.transparent says what the array "
                "holds: 'zero' reads R, G, B as 0 where alpha is 0, 'keep' reads the colour the file stores there; "
                "a pixel of alpha 1 to 254 keeps its stored colour either way")
        if transparent == "zero" and clear.any():
            rgb = np.where(clear[..., None], np.uint8(0), rgb)
    return np.moveaxis(rgb, 2, 0)


class _Planes:
    axes = "zcyx"
    dtype = np.dtype("uint8")
    access = "plane"            # one file per z plane: any y/x region costs decoding that whole picture
    voxel_size_nm = None        # a PNG's pHYs chunk is not read

    def __init__(self, pictures: list[Picture], canvas: Size, fill: int, transparent: str | None):
        self._pictures, self._canvas, self._fill, self._transparent = pictures, canvas, fill, transparent
        self.shape = (len(pictures), 3, *canvas)
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built (the c planes of a file share it)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "cyx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._pictures))[z])[idx]      # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._pictures))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k: picture k in the centre of a canvas of fill, (3, Y, X)."""
        if self._last is None or self._last[0] != k:
            picture, (H, W) = self._pictures[k], self._canvas
            data = picture.zip.member(picture.info)
            h, w = _ihdr(data[:PNG_HEAD], picture.name)[:2]
            if h > H or w > W:      # before decoding: a picture too large costs its bytes only
                raise ValueError(f"{picture.name} is {h}x{w} (height x width) and does not fit params.canvas "
                                 f"{H}x{W}; nothing is cropped. Bind the array without canvas once: the error "
                                 "states the sizes of its files and the canvas that holds them")
            y, x = (H - h) // 2, (W - w) // 2
            plane = np.full((3, H, W), self._fill, np.uint8)
            plane[:, y:y + h, x:x + w] = _pixels(data, picture.name, self._transparent)
            self._last = (k, plane)
        return self._last[1]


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


def _files(n: int) -> str:
    return f"{n} file{'s'[:n != 1]}"


def _spread(values: list[int]) -> str:
    v = sorted(values)
    at = [v[max(0, -(-len(v) * q // 100) - 1)] for q in (50, 90, 99)]
    return f"{v[0]} to {v[-1]} (half up to {at[0]}, 90% up to {at[1]}, 99% up to {at[2]})"


def _fill_share(heads: list[Head], canvas: Size) -> int:
    return round(100 * (1 - sum(h.height * h.width for h in heads) / (canvas[0] * canvas[1] * len(heads))))


def _sizes(pictures: list[Picture], chosen: str) -> str:
    """What a canvas is chosen from, the answer first: the canvas that holds every file and its share of fill, the
    spread of the heights and widths, the kinds of PNG, and the same canvas for the files of each length class."""
    heads: list[Head] = []
    k = 0
    while k < len(pictures):    # the files of one zip follow each other
        n = k
        while n < len(pictures) and pictures[n].zip is pictures[k].zip:
            n += 1
        heads += pictures[k].zip.heads([p.info for p in pictures[k:n]])
        k = n
    canvas = (max(h.height for h in heads), max(h.width for h in heads))
    kinds: dict[str, int] = {}
    for h in heads:
        kinds[h.kind] = kinds.get(h.kind, 0) + 1
    tall = max(range(len(heads)), key=lambda k: heads[k].height)
    wide = max(range(len(heads)), key=lambda k: heads[k].width)
    lengths = [p.info.file_size for p in pictures]
    edge = LADDER
    while edge > max(1, min(lengths)):
        edge //= 2
    classes = []
    while edge <= max(lengths):
        inside = [h for h, n in zip(heads, lengths) if edge <= n < 2 * edge]
        if inside:
            box = (max(h.height for h in inside), max(h.width for h in inside))
            classes.append(f"{edge} to under {2 * edge} bytes: {_files(len(inside))}, canvas [{box[0]}, {box[1]}], "
                           f"{_fill_share(inside, box)}% fill")
        edge *= 2
    return (f"canvas: [{canvas[0]}, {canvas[1]}] is the smallest that holds the {_files(len(heads))} {chosen}, and "
            f"{_fill_share(heads, canvas)}% of such an array would be "
            f"fill; heights {_spread([h.height for h in heads])}, widths {_spread([h.width for h in heads])}; "
            + ", ".join(f"{n} {kind}" for kind, n in sorted(kinds.items(), key=lambda kv: -kv[1]))
            + f"; the tallest is {pictures[tall].info.filename} ({heads[tall].height}x{heads[tall].width}), the "
            f"widest {pictures[wide].info.filename} ({heads[wide].height}x{heads[wide].width}). An array whose "
            "planes are mostly fill gives crops without a picture; to divide the files into arrays with tighter "
            "canvases, bind several with params.min_bytes and params.max_bytes, the length of a file in bytes, "
            "which the zip's directory gives without reading a file. By length: " + "; ".join(classes))


def _whole(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, canvas, low, high = (p.get(k) for k in ("glob", "canvas", "min_bytes", "max_bytes"))
    count, transparent, fill = p.get("count"), p.get("transparent"), p.get("fill", 0)
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v, 1) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    for key, value in (("min_bytes", low), ("max_bytes", high)):
        if value is not None and not _whole(value, 0):
            raise ValueError(f"params.{key} must be a whole number of bytes, got {value!r}")
    if low is not None and high is not None and low >= high:
        raise ValueError(f"params.min_bytes {low} must be under params.max_bytes {high}: a file is in the array when "
                         "min_bytes <= its length < max_bytes")
    if count is not None and not _whole(count, 1):
        raise ValueError(f"params.count must be a positive whole number of planes, got {count!r}")
    if transparent not in (None, "zero", "keep"):
        raise ValueError(f"params.transparent must be 'zero' (R, G, B read as 0 where alpha is 0) or 'keep' (the "
                         f"stored colour is read), got {transparent!r}")
    if not _whole(fill, 0) or fill > 255:
        raise ValueError(f"params.fill must be a whole number from 0 to 255, got {fill!r}")
    if not src.urls or len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls must name each zip once")
    pictures: list[Picture] = []
    for url in src.urls:
        if any(ch in url.partition("::")[2] for ch in "*?["):
            raise ValueError(f"{url}: a url names the zip that holds the pictures; the pattern for the pictures "
                             "inside it goes in params.glob")
        z = _Zip(url, io)
        if not isinstance(glob, str) or not glob:
            raise ValueError(f"params.glob is needed, a pattern over member names such as 'images/*.png' (`*` also "
                             f"crosses `/`), got {glob!r}. {_folders(z)}")
        found = sorted((i for i in z.infos if fnmatchcase(i.filename, glob)), key=lambda i: i.filename)
        if not found:
            raise ValueError(f"no member matches params.glob {glob!r}. {_folders(z)}")
        pictures += [Picture(z, i) for i in found]
    chosen = f"that params.glob {glob!r} matches"
    if low is not None or high is not None:
        lengths = [picture.info.file_size for picture in pictures]
        pictures = [picture for picture, n in zip(pictures, lengths)
                    if (low is None or n >= low) and (high is None or n < high)]
        within = (f"of {low or 0} bytes or more" if high is None else f"of {low or 0} to under {high} bytes")
        if not pictures:
            raise ValueError(f"no file {chosen} is {within}: the {_files(len(lengths))} are of {_spread(lengths)} "
                             "bytes")
        chosen += f" and that are {within}"
    if count is not None and count != len(pictures):
        raise ValueError(f"params.count is {count}, but the array has {_files(len(pictures))}: the ones {chosen}")
    if canvas is None:
        raise ValueError(f"params.canvas is missing ([height, width] of every plane). {_sizes(pictures, chosen)}")
    return _Planes(pictures, (canvas[0], canvas[1]), fill, transparent)
