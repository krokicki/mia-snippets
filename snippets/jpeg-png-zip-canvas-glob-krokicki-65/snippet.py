"""Colour pictures of differing height and width stored as JPEG or PNG, chosen by glob from the members of a
zip, one picture per z plane with red, green and blue as the c axis (`zcyx`, uint8). A file is a JPEG or a PNG
by its first bytes, never by its name. An array has one shape, so every plane is `params.canvas` (height,
width): a picture's pixels sit unchanged in the centre of its plane and the rest of the plane is 0. Nothing is
cropped or resampled: a picture larger than the canvas raises.

Each url names one zip (`<zip url>`, or `<outer zip url>::<inner zip member>` for a zip nested in another);
`params.glob` picks the pictures inside it. `open_array` reads the zips' directories and no picture. Without
`params.canvas` it reads the header of every matched file instead and raises with the largest height and the
largest width, which is the canvas to give. `read` decodes the pictures it needs.

A grey picture (a one-component JPEG, a grey PNG) is given as R = G = B. A PNG's alpha sample is dropped only
when it is fully opaque everywhere (so nothing is lost), otherwise the file raises.
"""
import struct
from collections import Counter
from fnmatch import fnmatchcase
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
PNG_KINDS = {0: "grey", 2: "RGB", 4: "grey+alpha", 6: "RGBA"}      # the IHDR colour types read; 3 is a palette
HEAD = 1 << 16      # bytes of a JPEG read first when only its header is wanted
LISTED = 12         # folders an error lists

File = tuple[ZipFile, str, str]     # (open zip, its url, member name): one z plane


def _name(f: File) -> str:
    return f"{f[1]}::{f[2]}"


def _png_header(data: bytes, name: str) -> tuple[int, int]:
    """(height, width) of the PNG whose first bytes are `data`; raises on a PNG this snippet does not read."""
    if len(data) < 29 or data[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG cut short or without an IHDR chunk")
    width, height, depth, kind = struct.unpack(">IIBB", data[16:26])
    if depth != 8 or kind not in PNG_KINDS:
        what = "a palette" if kind == 3 else PNG_KINDS.get(kind, f"colour type {kind}")
        raise ValueError(f"{name}: a {depth}-bit {what} PNG; this snippet reads 8-bit grey, grey+alpha, RGB and "
                         "RGBA PNGs only")
    return height, width


def _jpeg_header(data: bytes) -> tuple[int, int] | None:
    """(height, width) from the frame header (SOFn) of the JPEG whose first bytes are `data`, or None when the
    frame header lies past them."""
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            raise ValueError("no marker where one is due")
        marker = data[i + 1]
        if marker == 0xFF:                                      # a fill byte before a marker
            i += 1
        elif marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:  # markers without a segment
            i += 2
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):   # SOFn: length, precision, Y, X
            if i + 9 > len(data):
                return None
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return height, width
        elif marker in (0xD9, 0xDA):
            raise ValueError("image data before any frame header")
        else:
            i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return None


def _header(f: File) -> tuple[int, int]:
    """(height, width) of file `f` from its header: the first bytes of the member are inflated, not the member."""
    with f[0].open(f[2]) as member:
        data = member.read(32)      # a PNG's signature and IHDR
        if data[:8] == PNG:
            return _png_header(data, _name(f))
        if data[:3] != JPEG:
            raise ValueError(f"{_name(f)} is neither a JPEG nor a PNG (starts {data[:8]!r})")
        data += member.read(HEAD)   # a JPEG's frame header follows its metadata segments
        try:
            size = _jpeg_header(data)
            if size is None:        # metadata (EXIF, a colour profile, a thumbnail) longer than HEAD
                size = _jpeg_header(data + member.read())
        except ValueError as e:
            raise ValueError(f"{_name(f)}: not a readable JPEG header ({e})") from None
    if size is None:
        raise ValueError(f"{_name(f)}: a JPEG without a frame header")
    return size


def _decode(data: bytes, name: str) -> np.ndarray:
    """The picture in `data` as uint8 (Y, X, 3) RGB, told to be a JPEG or a PNG by its first bytes."""
    if data[:8] == PNG:
        _png_header(data, name)
        a = np.asarray(imagecodecs.png_decode(data))
        if a.ndim == 3 and a.shape[2] in (2, 4):    # grey+alpha, RGBA, or a transparent colour (tRNS)
            if int(a[:, :, -1].min()) != 255:
                raise ValueError(f"{name}: the PNG's alpha is not 255 everywhere (its minimum is "
                                 f"{int(a[:, :, -1].min())}), so it says something about the pixels; this snippet "
                                 "drops only an alpha sample that is fully opaque")
            a = a[:, :, 0] if a.shape[2] == 2 else a[:, :, :3]
        what = "PNG"
    elif data[:3] == JPEG:
        a = np.asarray(imagecodecs.jpeg_decode(data))
        what = "JPEG"
    else:
        raise ValueError(f"{name} is neither a JPEG nor a PNG (starts {data[:8]!r})")
    if a.dtype != np.uint8 or a.ndim not in (2, 3) or (a.ndim == 3 and a.shape[2] != 3):
        raise ValueError(f"{name}: the {what} decoded as {a.dtype} {a.shape}; this snippet reads 8-bit grey "
                         "(Y, X) and three-sample (Y, X, 3) pictures only")
    if a.ndim == 2:                                 # grey: the same value in R, G and B
        a = np.repeat(a[:, :, None], 3, axis=2)
    return a


class _Canvas:
    access = "plane"            # one file per z plane: any y/x region costs decoding that whole picture
    voxel_size_nm = None        # a JPEG's JFIF density and a PNG's pHYs are print sizes, not pixel sizes
    axes = "zcyx"
    dtype = np.dtype(np.uint8)

    def __init__(self, files: list[File], canvas: tuple[int, int]):
        self._files = files
        self._canvas = canvas
        self._plane_shape = (3, *canvas)
        self.shape = (len(files), *self._plane_shape)
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: its c planes share it

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "cyx")      # within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self._plane_shape, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k as (3, Y, X): picture k in the centre of a canvas of zeros."""
        if self._last is None or self._last[0] != k:
            f = self._files[k]
            img = _decode(f[0].read(f[2]), _name(f))    # zipfile inflates the member and checks its CRC
            (h, w), (H, W) = img.shape[:2], self._canvas
            if h > H or w > W:
                raise ValueError(f"{_name(f)}: the picture is {h}x{w} (height x width), larger than "
                                 f"params.canvas {H}x{W}; nothing is cropped, so give a canvas that holds the "
                                 "largest picture of the array (leave params.canvas out and open reads every "
                                 "file's header and names it)")
            y, x = (H - h) // 2, (W - w) // 2
            plane = np.zeros(self._plane_shape, self.dtype)
            plane[:, y:y + h, x:x + w] = np.moveaxis(img, 2, 0)
            self._last = (k, plane)
        return self._last[1]


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip, a server without Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob: its folders with the number of files of each extension, largest first."""
    found: dict[str, Counter] = {}
    for n in z.namelist():
        if not n.endswith("/"):
            folder, _, file = n.rpartition("/")
            found.setdefault(folder + "/" if folder else "(top level)", Counter())[
                "." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"] += 1
    # macOS sidecar folders last: their files have the pictures' names and are not pictures
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), -sum(found[d].values()), d))
    lines = [f"{d} ({', '.join(f'{c} {e}' for e, c in found[d].most_common(4))})" for d in order[:LISTED]]
    return "; ".join(lines) + (f"; and {len(order) - LISTED} more folders" if len(order) > LISTED else "")


def _measured(files: list[File]) -> str:
    """What the files offer `canvas`: the largest height and the largest width among their headers."""
    sizes = [_header(f) for f in files]
    tall, wide = max(range(len(files)), key=lambda k: sizes[k][0]), max(range(len(files)), key=lambda k: sizes[k][1])
    low, narrow = min(s[0] for s in sizes), min(s[1] for s in sizes)
    return (f"the {len(files)} files matched are {low} to {sizes[tall][0]} high and {narrow} to {sizes[wide][1]} "
            f"wide ({len(set(sizes))} different sizes; the highest is {files[tall][2]}, "
            f"{sizes[tall][0]}x{sizes[tall][1]}, the widest {files[wide][2]}, {sizes[wide][0]}x{sizes[wide][1]}), "
            f"so the canvas that holds them all is [{sizes[tall][0]}, {sizes[wide][1]}]")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    glob, canvas = src.params.get("glob"), src.params.get("canvas")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'set/images/*', got {glob!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the pictures (at most one '::'); the pattern "
                             "for the pictures inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    files: list[File] = []
    for url in urls:
        z = _open_zip(url, io)
        names = sorted(n for n in z.namelist() if not n.endswith("/") and fnmatchcase(n, glob or ""))
        if not names:
            what = f"no member of {url} matches {glob!r}" if glob else "params.glob is missing"
            raise ValueError(f"{what}; give params.glob a pattern over the member names, anchored at the folder "
                             f"of the pictures, such as '<folder>/*'. {url} holds: {_folders(z)}")
        files += [(z, url, n) for n in names]
    if canvas is None:
        raise ValueError(f"params.canvas is missing: {_measured(files)}. Give that as params.canvas; open then "
                         "reads no picture")
    return _Canvas(files, (canvas[0], canvas[1]))
