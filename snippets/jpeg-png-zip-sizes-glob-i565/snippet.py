"""Colour pictures of differing height and width stored as JPEG or PNG, chosen by glob from the members of a
zip, one picture per z plane with red, green and blue as the c axis (`zcyx`, uint8). A file is a JPEG or a PNG
by its first bytes, never by its name.

An array has one shape and the pictures have several, so the binding says which pictures the array holds:

- `params.size` [height, width]: the pictures of exactly that size, each plane exactly its file. Nothing is
  added. One array per size reads a set that has a few sizes.
- `params.canvas` [height, width]: every picture, each unchanged in the centre of a plane of that size with 0
  around it. This adds pixels the files do not hold, and is for sets where nearly every file has its own size.

Each url names one zip (`<zip url>`, or `<outer zip url>::<inner zip member>` for a zip nested in another);
`params.glob` picks the pictures inside it. The sizes are in the files: with `size`, or with neither param,
`open_array` reads the header of every matched file, and where the sizes differ and the binding has not chosen
it raises with the sizes found, the number of files of each, and the canvas that would hold them all. With
`canvas` it reads the zips' directories only. `read` decodes the pictures it needs.

A grey picture (a one-component JPEG, a grey PNG) is given as R = G = B. A PNG's alpha sample is dropped only
when it is fully opaque everywhere (so nothing is lost), otherwise the file raises.
"""
import re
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
LISTED = 12         # folders, or sizes, an error lists
NUMBER = re.compile(r"\d+")

File = tuple[ZipFile, str, str]     # (open zip, its url, member name): one z plane
Size = tuple[int, int]              # (height, width)


def _name(f: File) -> str:
    return f"{f[1]}::{f[2]}"


def _png_header(data: bytes, name: str) -> Size:
    """(height, width) of the PNG whose first bytes are `data`; raises on a PNG this snippet does not read."""
    if len(data) < 29 or data[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG cut short or without an IHDR chunk")
    width, height, depth, kind = struct.unpack(">IIBB", data[16:26])
    if depth != 8 or kind not in PNG_KINDS:
        what = "a palette" if kind == 3 else PNG_KINDS.get(kind, f"colour type {kind}")
        raise ValueError(f"{name}: a {depth}-bit {what} PNG; this snippet reads 8-bit grey, grey+alpha, RGB and "
                         "RGBA PNGs only")
    return height, width


def _jpeg_header(data: bytes) -> Size | None:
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


def _header(f: File) -> Size:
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


class _Pictures:
    access = "plane"            # one file per z plane: any y/x region costs decoding that whole picture
    voxel_size_nm = None        # a JPEG's JFIF density and a PNG's pHYs are print sizes, not pixel sizes
    axes = "zcyx"
    dtype = np.dtype(np.uint8)

    def __init__(self, files: list[File], plane: Size, padded: bool):
        self._files = files
        self._plane_size = plane
        self._padded = padded       # True: a canvas, pictures centred in 0. False: every picture is the plane
        self._plane_shape = (3, *plane)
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
        """Plane k as (3, Y, X): picture k itself, or with a canvas picture k in the centre of zeros."""
        if self._last is None or self._last[0] != k:
            f = self._files[k]
            img = _decode(f[0].read(f[2]), _name(f))    # zipfile inflates the member and checks its CRC
            (h, w), (H, W) = img.shape[:2], self._plane_size
            if not self._padded:
                if (h, w) != (H, W):
                    raise ValueError(f"{_name(f)}: the picture decodes as {h}x{w} (height x width) where its "
                                     f"header states {H}x{W}")
                plane = np.ascontiguousarray(np.moveaxis(img, 2, 0))
            else:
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


def _open_zip(url: str, io: IO, staged: bool) -> ZipFile:
    """The zip at `url`: staged whole when the binding asks for it, else read by range when it can be (a plain
    URL, a stored member of an outer zip) and staged whole when it cannot (a deflated member of an outer zip, a
    server without Range)."""
    if staged:
        return ZipFile(io.fetch(url))
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob: its folders with the number of files of each extension, largest first. Folders
    that differ only in their numbers are one line, each number written `#` (`images/#day/mice#/`)."""
    found: dict[str, Counter] = {}
    folders: dict[str, set[str]] = {}
    for n in z.namelist():
        if not n.endswith("/"):
            folder, _, file = n.rpartition("/")
            line = NUMBER.sub("#", folder) + "/" if folder else "(top level)"
            folders.setdefault(line, set()).add(folder)
            found.setdefault(line, Counter())[
                "." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"] += 1
    # macOS sidecar folders last: their files have the pictures' names and are not pictures
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), -sum(found[d].values()), d))
    lines = [f"{d} ({', '.join(f'{c} {e}' for e, c in found[d].most_common(4))}"
             + (f" in {len(folders[d])} folders)" if len(folders[d]) > 1 else ")") for d in order[:LISTED]]
    return "; ".join(lines) + (f"; and {len(order) - LISTED} more folders" if len(order) > LISTED else "")


def _offered(files: list[File], sizes: list[Size]) -> str:
    """What the files offer `size` and `canvas`: each size with its number of files, the most frequent first, and
    the canvas that holds them all with the share of it that would be fill."""
    count = Counter(sizes)
    first: dict[Size, str] = {}
    for f, s in zip(files, sizes):
        first.setdefault(s, f[2])
    order = sorted(count, key=lambda s: (-count[s], s))
    listed = "; ".join(f"[{s[0]}, {s[1]}] has {count[s]} (the first is {first[s]})" for s in order[:LISTED])
    if len(order) > LISTED:
        listed += f"; and {len(order) - LISTED} more sizes"
    H, W = max(s[0] for s in sizes), max(s[1] for s in sizes)
    fill = 1 - sum(h * w for h, w in sizes) / (len(sizes) * H * W)
    return (f"the {len(files)} files matched have {len(order)} different sizes [height, width]: {listed}. The "
            f"canvas that holds them all is [{H}, {W}], of which {fill:.0%} would be fill")


def _pair(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def open_array(src: Source, io: IO) -> Array:
    glob, size, canvas = src.params.get("glob"), src.params.get("size"), src.params.get("canvas")
    staged = src.params.get("staged", False)
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'set/images/*', got {glob!r}")
    for key, value in (("size", size), ("canvas", canvas)):
        if value is not None and not _pair(value):
            raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    if size is not None and canvas is not None:
        raise ValueError(f"params.size {size} and params.canvas {canvas} are both given: an array is the pictures "
                         "of one size as they are (size), or every picture on a canvas (canvas), not both")
    if not isinstance(staged, bool):
        raise ValueError(f"params.staged must be true or false, got {staged!r}")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the pictures (at most one '::'); the pattern "
                             "for the pictures inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    files: list[File] = []
    for url in urls:
        z = _open_zip(url, io, staged)
        names = sorted(n for n in z.namelist() if not n.endswith("/") and fnmatchcase(n, glob or ""))
        if not names:
            what = f"no member of {url} matches {glob!r}" if glob else "params.glob is missing"
            raise ValueError(f"{what}; give params.glob a pattern over the member names, anchored at the folder "
                             f"of the pictures, such as '<folder>/*'. {url} holds: {_folders(z)}")
        files += [(z, url, n) for n in names]
    if canvas is not None:
        return _Pictures(files, (canvas[0], canvas[1]), padded=True)
    sizes = [_header(f) for f in files]
    if size is None and len(set(sizes)) == 1:       # one size: the array is every file as it is
        return _Pictures(files, sizes[0], padded=False)
    if size is None:
        raise ValueError(f"the pictures differ in size and an array has one shape: {_offered(files, sizes)}. Bind "
                         "one array per size with params.size, which adds nothing to a picture; or, where there "
                         "are too many sizes for that, give that canvas as params.canvas, which puts 0 around "
                         "every smaller picture")
    kept = [f for f, s in zip(files, sizes) if s == (size[0], size[1])]
    if not kept:
        raise ValueError(f"no matched picture has params.size {size}: {_offered(files, sizes)}")
    return _Pictures(kept, (size[0], size[1]), padded=False)
