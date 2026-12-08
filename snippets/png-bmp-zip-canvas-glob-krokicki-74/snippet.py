"""RGB images of differing height and width, each an 8-bit RGB PNG or an uncompressed 24-bit BMP, told apart by
the file's first bytes and not by its name, chosen by glob from the members of a zip: one image per z plane,
c = R, G, B (zcyx, uint8), whichever of the two formats holds it.

It is for sets that mix the two formats under one naming scheme (every file called `.bmp`), where no glob can
bind either format alone. An array has one shape, so every plane is `params.canvas` (height, width): an image's
pixels sit unchanged in the centre of its plane, at row (height - h) // 2 and column (width - w) // 2, and the
rest of the plane is 0. Nothing is cropped or resampled: an image larger than the canvas raises.

Each url names one zip; `params.glob` picks the images inside it. `open_array` reads each zip's directory and
decodes the first image; `read` decodes the images of the planes it is asked for. Without `params.canvas`,
`open_array` reads every chosen image's header and raises with the smallest canvas that holds them all.
"""
import struct
from fnmatch import fnmatchcase
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
BMP = b"BM"
HEADER = 54         # the bytes that state either format's kind and size: a PNG's IHDR ends at 33, a BMP's headers at 54

File = tuple[ZipFile, str, str]     # (open zip, its url, member name)


def _name(f: File) -> str:
    return f"{f[1]}::{f[2]}"


def _header(head: bytes, name: str) -> tuple[str, int, int]:
    """(format, height, width) from a file's first HEADER bytes. Raises for a file that is neither format, and for
    a PNG or BMP of a kind this snippet does not read."""
    if head[:8] == PNG:
        if len(head) < 29 or head[12:16] != b"IHDR":
            raise ValueError(f"{name}: a PNG without a complete IHDR chunk in its first {len(head)} bytes")
        width, height, depth, colour = struct.unpack_from(">IIBB", head, 16)
        if depth != 8 or colour != 2:
            raise ValueError(f"{name}: a PNG of colour type {colour}, {depth} bit; this snippet reads 8-bit RGB "
                             "(colour type 2) only (0 is grey, 3 a palette, 4 and 6 carry alpha)")
        return "PNG", height, width
    if head[:2] == BMP:
        if len(head) < HEADER:
            raise ValueError(f"{name}: a BMP of {len(head)} bytes has no complete header")
        size, width, height, planes, bits, compression = struct.unpack_from("<IiiHHI", head, 14)
        if size < 40 or planes != 1 or bits != 24 or compression != 0 or width <= 0 or height == 0:
            raise ValueError(f"{name}: a BMP with header size {size}, {width}x{height} (width x height), {bits} "
                             f"bits per pixel, compression {compression}; this snippet reads uncompressed 24-bit "
                             "BMP (BITMAPINFOHEADER or later, BI_RGB) only")
        return "BMP", abs(height), width
    raise ValueError(f"{name} is neither a PNG nor a BMP (starts {head[:8]!r})")


def _bmp(data: bytes, name: str) -> np.ndarray:
    """An uncompressed 24-bit BMP, its header already checked by `_header`, as (Y, X, 3): samples R, G, B, row 0
    the top of the picture.

    The file stores B, G, R per pixel in rows padded to a multiple of 4 bytes, the bottom row first when the
    header's height is positive. Bytes after the pixel data are ignored."""
    offset = struct.unpack_from("<I", data, 10)[0]
    size, width, height = struct.unpack_from("<Iii", data, 14)
    rows, stride = abs(height), (width * 3 + 3) // 4 * 4
    if offset < 14 + size or offset + rows * stride > len(data):
        raise ValueError(f"{name}: BMP pixel data at byte {offset} ({rows} rows of {stride} bytes) does not fit "
                         f"the file's {len(data)} bytes after its {14 + size}-byte header")
    a = np.frombuffer(data, np.uint8, rows * stride, offset).reshape(rows, stride)[:, :width * 3]
    a = a.reshape(rows, width, 3)[:, :, ::-1]           # B, G, R as stored -> R, G, B
    return a[::-1] if height > 0 else a                 # positive height: the file's first row is the bottom one


def _image(f: File) -> np.ndarray:
    """The image of one member as (Y, X, 3) uint8, R, G, B, by its first bytes (its name is not trusted)."""
    data = f[0].read(f[2])                  # zipfile inflates the member and checks its CRC
    kind, height, width = _header(data[:HEADER], _name(f))
    a = np.asarray(imagecodecs.png_decode(data)) if kind == "PNG" else _bmp(data, _name(f))
    if a.shape != (height, width, 3) or a.dtype != np.uint8:    # e.g. an RGB PNG with a transparent colour (tRNS)
        raise ValueError(f"{_name(f)}: the {kind} decoded as {a.dtype} {a.shape}, not uint8 "
                         f"({height}, {width}, 3) as its header says")
    return a


def _measured(files: list[File]) -> str:
    """What the chosen files offer a canvas, for an error message: their formats and the range of their heights
    and widths, from each file's header (the start of every member is read)."""
    kinds: dict[str, int] = {}
    sizes: list[tuple[int, int, str]] = []
    for f in files:
        with f[0].open(f[2]) as fh:
            kind, height, width = _header(fh.read(HEADER), _name(f))
        kinds[kind] = kinds.get(kind, 0) + 1
        sizes.append((height, width, f[2]))
    tallest, widest = max(sizes), max(sizes, key=lambda s: (s[1], s[0], s[2]))
    return (f"the images chosen, {len(files)} ({', '.join(f'{n} {k}' for k, n in sorted(kinds.items()))}), are "
            f"{min(s[0] for s in sizes)} to {tallest[0]} pixels high and {min(s[1] for s in sizes)} to {widest[1]} "
            f"wide, so the smallest canvas that holds them all is [{tallest[0]}, {widest[1]}] (the tallest is "
            f"{tallest[2]}, {tallest[0]}x{tallest[1]}; the widest is {widest[2]}, {widest[0]}x{widest[1]}, "
            "height x width)")


class _Canvas:
    """Image k in the centre of plane k, 0 around it: zcyx uint8, c = R, G, B."""
    axes = "zcyx"
    dtype = np.dtype("uint8")
    access = "plane"            # one file per z plane: any region of it costs reading and decoding that file whole
    voxel_size_nm = None        # a BMP's pixels per metre and a PNG's pHYs are print sizes, not pixel sizes

    def __init__(self, files: list[File], canvas: tuple[int, int]):
        self._files, self._canvas = files, canvas
        self.shape = (len(files), 3, *canvas)
        # the last plane built: the patches and the c planes of one image cost one decoding. A first file that
        # is neither format, or larger than the canvas, raises here
        self._last: tuple[int, np.ndarray] = (0, self._build(0))

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "cyx")      # within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        if self._last[0] != k:
            self._last = (k, self._build(k))
        return self._last[1]

    def _build(self, k: int) -> np.ndarray:
        img = _image(self._files[k])
        (h, w), (H, W) = img.shape[:2], self._canvas
        if h > H or w > W:
            raise ValueError(f"{_name(self._files[k])}: the image is {h}x{w} (height x width), larger than "
                             f"params.canvas {H}x{W}; nothing is cropped, so give a canvas that holds the largest "
                             "image of the array (bind without params.canvas and the error names it)")
        y, x = (H - h) // 2, (W - w) // 2
        plane = np.zeros(self.shape[1:], self.dtype)
        plane[:, y:y + h, x:x + w] = np.moveaxis(img, 2, 0)
        return plane


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob: its folders with the number of files directly in each, for an error message."""
    count: dict[str, int] = {}
    for n in z.namelist():
        if not n.endswith("/"):
            folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
            count[folder] = count.get(folder, 0) + 1
    shown = [f"{folder} ({n} files)" for folder, n in sorted(count.items())]
    return ", ".join(shown[:30]) + (f", ... ({len(shown)} folders)" if len(shown) > 30 else "")


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when the server allows it, else staged whole."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    glob, canvas, count = src.params.get("glob"), src.params.get("canvas"), src.params.get("count")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'images/Normal/*.bmp', got {glob!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if not src.urls:
        raise ValueError("no urls: each url names one zip that holds the images")
    if len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls name the same zip twice")
    for url in src.urls:
        member = url.find("::", max(url.find("/", url.find("://") + 3), 0))
        if member >= 0:
            raise ValueError(f"{url}: a url names the zip that holds the images and nothing inside it; give the "
                             f"url {url[:member]!r} and the pattern for the images in params.glob "
                             f"({url[member + 2:]!r})")
    files: list[File] = []
    for url in src.urls:
        z = _open_zip(url, io)
        if glob is None:
            raise ValueError("params.glob is required: the member name pattern of the images, such as "
                             f"'images/Normal/*.bmp'; {url} has {_folders(z)}")
        names = sorted(n for n in z.namelist() if not n.endswith("/") and fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; the zip has {_folders(z)}")
        files += [(z, url, n) for n in names]
    if count is not None and count != len(files):
        raise ValueError(f"params.count is {count}, but the urls and params.glob choose {len(files)} images")
    if canvas is None:
        raise ValueError("params.canvas is required: [height, width] of every plane, at least the largest height "
                         f"and the largest width among the images; {_measured(files)}")
    return _Canvas(files, (canvas[0], canvas[1]))
