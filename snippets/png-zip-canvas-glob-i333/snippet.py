"""Grey PNG images of differing height and width, chosen by glob from the members of a zip, one image per z plane.
An array has one shape, so every plane is a canvas (height, width): an image's pixels sit unchanged in the centre
of its plane and the rest of the plane is 0. Nothing is cropped or resampled.

Each url names one zip (`<zip url>`, or `<outer zip url>::<inner zip member>` for a zip nested in another);
`params.glob` picks the images inside it. The canvas is `params.canvas`, or, without it, the largest height and
the largest width among the images, which `open_array` reads from every image's PNG header (IHDR). No pixel is
decoded at open; `read` decodes the images it needs.
"""
import struct
from fnmatch import fnmatchcase
from typing import BinaryIO
from zipfile import ZIP_STORED, BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 29                   # a PNG's signature (8 bytes) and its IHDR chunk up to the interlace byte
DTYPES = {8: np.dtype("uint8"), 16: np.dtype("uint16")}     # by the bit depth of a grey PNG (colour type 0)
COLOUR_TYPES = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
SPAN = 32 << 20             # bytes of the zip held at once while headers are read (four 8 MiB requests)
GAP = 1 << 20               # images further apart in the zip than this are not read in one piece
SLACK = 1024                # bytes allowed for a local header's extra field, which the zip's directory does not give


class _Header:
    """What a PNG's IHDR says: height, width, bit depth and colour type."""

    def __init__(self, name: str, data: bytes):
        if data[:8] != PNG or len(data) < HEAD or data[12:16] != b"IHDR":
            raise ValueError(f"{name} is not a PNG (starts {data[:4]!r})")
        self.name = name
        self.width, self.height, self.bits, self.colour = struct.unpack(">IIBB", data[16:26])

    @property
    def kind(self) -> str:
        return f"{COLOUR_TYPES.get(self.colour, f'colour type {self.colour}')}, {self.bits} bits a sample"

    def dtype(self) -> np.dtype:
        """The dtype of a grey 8- or 16-bit image; any other PNG raises."""
        if self.colour != 0 or self.bits not in DTYPES:
            raise ValueError(f"{self.name} is a PNG of {self.kind}; this snippet reads grey PNGs of 8 or 16 bits "
                             "only (colour type 0, no alpha, no palette)")
        return DTYPES[self.bits]


class _Zip:
    """One zip: its directory through `zipfile`, and the file it is read from (range reads, or a staged file)."""

    def __init__(self, url: str, io: IO):
        self.url = url
        try:
            self._fh: BinaryIO = io.open(url)   # a plain URL or a stored member of an outer zip: read by range
            self.zf = ZipFile(self._fh)
        except NeedsFetch:                      # a deflated member of an outer zip, a server without Range
            self._fh = open(io.fetch(url), "rb")
            self.zf = ZipFile(self._fh)

    def heads(self, infos: list[ZipInfo]) -> list[bytes]:
        """The first HEAD bytes of each member. Stored members are read where they lie, neighbours in the zip in
        one piece of at most SPAN, so that the headers of a whole folder cost a few large reads and not three
        small ones per image; a deflated member is inflated from its start."""
        out = [b""] * len(infos)
        reach = [30 + len(i.filename.encode()) + SLACK + HEAD for i in infos]   # from a member's local header on
        order = sorted(range(len(infos)), key=lambda k: infos[k].header_offset)
        buf, at = b"", 0                        # the piece held: bytes [at, at + len(buf)) of the zip
        for n, k in enumerate(order):
            info, start = infos[k], infos[k].header_offset
            if info.compress_type != ZIP_STORED or info.flag_bits & 1:
                with self.zf.open(info) as member:      # raises for an encrypted member
                    out[k] = member.read(HEAD)
                continue
            if not at <= start <= at + len(buf) - 30:
                end, m = start + reach[k], n + 1        # the piece: this member and those that follow it closely
                while (m < len(order) and infos[order[m]].header_offset - end <= GAP
                       and infos[order[m]].header_offset + reach[order[m]] - start <= SPAN):
                    end, m = max(end, infos[order[m]].header_offset + reach[order[m]]), m + 1
                self._fh.seek(start)
                buf, at = self._fh.read(end - start), start
            local = buf[start - at:start - at + 30]
            if len(local) != 30 or local[:4] != b"PK\x03\x04":
                raise BadZipFile(f"{self.url}: bad local header for {info.filename!r}")
            data = start + 30 + sum(struct.unpack("<2H", local[26:30]))     # past the name and the extra field
            out[k] = buf[data - at:data - at + HEAD]
            if len(out[k]) < min(HEAD, info.file_size):     # an extra field longer than SLACK
                self._fh.seek(data)
                out[k] = self._fh.read(min(HEAD, info.file_size))
        return out


class _Canvas:
    axes = "zyx"                # z is there for one image too
    access = "plane"            # one file per z plane: any y/x region costs decoding that whole image
    voxel_size_nm = None        # not read from the files (a pHYs chunk, where there is one, is a print density)

    def __init__(self, files: list[tuple[_Zip, ZipInfo]], canvas: tuple[int, int], dtype: np.dtype, measured: bool):
        self._files = files                             # one per z plane
        self._canvas, self._measured = canvas, measured
        self.shape = (len(files), *canvas)
        self.dtype = dtype
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self._canvas, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k: image k, decoded whole, in the centre of a canvas of zeros."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        z, info = self._files[k]
        name = _name(z, info)
        data = z.zf.read(info)              # zipfile inflates the member and checks its CRC
        header = _Header(name, data)
        if header.dtype() != self.dtype:
            raise ValueError(f"{name} is a PNG of {header.kind}, but the array is {self.dtype} as its first file "
                             "is; all files of one array must agree")
        img = np.asarray(imagecodecs.png_decode(data))
        if img.shape != (header.height, header.width) or img.dtype != self.dtype:   # e.g. a transparent grey (tRNS)
            raise ValueError(f"{name}: a PNG of {header.kind}, {header.height}x{header.width}, decoded as "
                             f"{img.dtype} {img.shape}; this snippet reads grey PNGs without transparency only")
        (h, w), (H, W) = img.shape, self._canvas
        if h > H or w > W:
            hint = ("the file changed since open" if self._measured else
                    "nothing is cropped, so give a canvas that holds the largest image, or leave params.canvas out "
                    "and the snippet measures the largest height and width itself")
            raise ValueError(f"{name}: the image is {h}x{w} (height x width), larger than the canvas {H}x{W}; {hint}")
        y, x = (H - h) // 2, (W - w) // 2
        plane = np.zeros(self._canvas, self.dtype)
        plane[y:y + h, x:x + w] = img
        self._last = (k, plane)
        return plane


def _name(z: _Zip, info: ZipInfo) -> str:
    return f"{z.url}::{info.filename}"


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    glob, canvas = src.params.get("glob"), src.params.get("canvas")
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be a member name pattern such as 'images/*.png', got {glob!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "without it the snippet measures the largest height and width itself")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the images (at most one '::'); the pattern "
                             "for the images inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    files: list[tuple[_Zip, ZipInfo]] = []
    heads: list[bytes] = []
    for url in urls:
        try:
            z = _Zip(url, io)
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}); a url names the zip that holds the images, and "
                             "params.glob the images inside it") from e
        infos = sorted((i for i in z.zf.infolist() if not i.is_dir() and fnmatchcase(i.filename, glob)),
                       key=lambda i: i.filename)
        if not infos:
            folders = sorted({i.filename.rpartition("/")[0] + "/" for i in z.zf.infolist() if not i.is_dir()})
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; its {len(z.zf.infolist())} members "
                             f"lie in: {', '.join(folders[:60])}{', ...' if len(folders) > 60 else ''}")
        files += [(z, i) for i in infos]
        if canvas is None:
            heads += z.heads(infos)         # every image's header, to measure the canvas
        elif not heads:
            heads += z.heads(infos[:1])     # the first image's only: the others are checked when they are read
    headers = [_Header(_name(*f), head) for f, head in zip(files, heads)]
    dtype = headers[0].dtype()
    for h in headers:
        if h.dtype() != dtype:
            raise ValueError(f"{h.name} is a PNG of {h.kind}, but the first file, {headers[0].name}, is "
                             f"{headers[0].kind}; all files of one array must agree")
    largest = max(h.height for h in headers), max(h.width for h in headers)
    if canvas is not None and (largest[0] > canvas[0] or largest[1] > canvas[1]):
        raise ValueError(f"{headers[0].name}: the image is {largest[0]}x{largest[1]} (height x width), larger than "
                         f"params.canvas {canvas[0]}x{canvas[1]}; nothing is cropped, so give a canvas that holds "
                         "the largest image, or leave params.canvas out and the snippet measures the largest "
                         "height and width itself")
    return _Canvas(files, (canvas[0], canvas[1]) if canvas is not None else largest, dtype, canvas is None)
