"""PNG images of differing height and width, chosen by glob from the members of a zip, one image per z plane.
An array has one shape, so every plane is `params.canvas` (height, width): an image's pixels sit unchanged in
the centre of its plane and the rest of the plane is 0. Nothing is cropped or resampled: an image larger than
the canvas raises, and the error gives the sizes of the array's files, read from their PNG headers.

Each url names one zip; `params.glob` picks the images inside it. Grey files are `zyx`, RGB files `zcyx`.
`open_array` reads each zip's directory and the first image's header; with `larger_than` or `oversize`, which
choose files by their size, it reads the header of every file the glob matches. `read` decodes the images it
needs.
"""
import struct
import zlib
from collections.abc import Callable
from fnmatch import fnmatchcase
from typing import BinaryIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 26               # signature, IHDR length and tag, width, height, bit depth, colour type
SAMPLES = {0: 1, 2: 3}      # the colour types read (grey, RGB) -> samples per pixel
RUN = 32 << 20              # headers are read in runs of at most this many bytes of the zip
GAP = 1 << 20               # ... and a run ends where the next file starts further away than this
SLACK = 1024                # bytes allowed for a local header's extra field beyond the directory's
INFLATE = 4096              # bytes of a deflated member that are inflated for its first PNG_HEAD bytes

Head = tuple[int, int, int, int]                        # height, width, bit depth, colour type
Zip = tuple[BinaryIO, ZipFile, str]                     # the zip's bytes, its directory, its url
File = tuple[Zip, ZipInfo]                              # one image: its zip and its member


def _ihdr(png: bytes, name: str) -> Head:
    """Height, width, bit depth and colour type from the first PNG_HEAD bytes of a file."""
    if len(png) < PNG_HEAD or png[:8] != PNG_MAGIC or png[12:16] != b"IHDR":
        raise ValueError(f"{name} is not a PNG (starts {png[:8]!r})")
    w, h, bits, colour = struct.unpack(">IIBB", png[16:PNG_HEAD])
    if not h or not w:
        raise ValueError(f"{name}: its PNG header gives the size {h}x{w} (height x width)")
    return h, w, bits, colour


def _kind(head: Head, name: str) -> tuple[np.dtype, int]:
    """(dtype, samples per pixel) of a file this snippet reads; any other PNG raises."""
    bits, colour = head[2:]
    if colour not in SAMPLES or bits not in (8, 16):
        raise ValueError(f"{name}: a PNG of bit depth {bits} and colour type {colour} (0 grey, 2 RGB, 3 palette, "
                         "4 grey+alpha, 6 RGBA); this snippet reads 8- and 16-bit grey and RGB only, since "
                         "the decoder would rescale 1/2/4-bit samples and replace palette indices by colours")
    return np.dtype("uint8" if bits == 8 else "uint16"), SAMPLES[colour]


def _say(dtype: np.dtype, samples: int) -> str:
    return f"{'grey' if samples == 1 else 'RGB'} {dtype}"


def _reach(info: ZipInfo) -> int:
    """An offset in the zip by which the member's first PNG_HEAD bytes have been read, in all likelihood."""
    data = PNG_HEAD if info.compress_type == ZIP_STORED else min(info.compress_size, INFLATE)
    return info.header_offset + 30 + len(info.filename.encode()) + len(info.extra) + SLACK + data


def _png_start(buf: bytes, at: int, info: ZipInfo) -> bytes | None:
    """The first PNG_HEAD bytes of a member whose local header is at `buf[at:]`, or None when `buf` does not
    hold them (a longer local header, a deflate stream that needs more input) or the member is not plain."""
    local = buf[at:at + 30]
    if (info.flag_bits & 1 or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED) or len(local) < 30
            or local[:4] != b"PK\x03\x04"):
        return None
    name, extra = struct.unpack("<2H", local[26:30])
    data, want = at + 30 + name + extra, min(PNG_HEAD, info.file_size)
    if info.compress_type == ZIP_STORED:
        png = buf[data:data + want]
    else:
        try:
            png = zlib.decompressobj(-15).decompress(buf[data:data + min(info.compress_size, INFLATE)], want)
        except zlib.error:
            return None
    return png if len(png) == want else None


def _scan(z: Zip, infos: list[ZipInfo]) -> list[Head]:
    """The PNG header of each member, in the order given. Members that lie close together in the zip are read in
    one run of at most RUN bytes, so a folder of small files costs the bytes it occupies in a few long reads,
    not three short reads per file; a member whose header a run does not hold is read through zipfile."""
    f, zf, url = z
    heads: dict[int, Head] = {}
    order = sorted(range(len(infos)), key=lambda k: infos[k].header_offset)
    i = 0
    while i < len(order):
        start = infos[order[i]].header_offset
        end, j = _reach(infos[order[i]]), i + 1
        while (j < len(order) and infos[order[j]].header_offset - end <= GAP
               and _reach(infos[order[j]]) - start <= RUN):
            end, j = max(end, _reach(infos[order[j]])), j + 1
        f.seek(start)
        buf = f.read(end - start)
        for k in order[i:j]:
            png = _png_start(buf, infos[k].header_offset - start, infos[k])
            if png is None:
                with zf.open(infos[k]) as member:
                    png = member.read(PNG_HEAD)
            heads[k] = _ihdr(png, f"{url}::{infos[k].filename}")
        i = j
    return [heads[k] for k in range(len(infos))]


def _sizes(heads: list[Head], chosen: str) -> str:
    """What a canvas is chosen from: the canvas that holds all the files, how many there are, and the spread of
    their heights and widths."""
    def spread(values: list[int]) -> str:
        v = sorted(values)
        at = [v[max(0, -(-len(v) * q // 100) - 1)] for q in (50, 90, 99)]
        return f"{v[0]} to {v[-1]}: half up to {at[0]}, 90% up to {at[1]}, 99% up to {at[2]}"
    hs, ws = [h[0] for h in heads], [h[1] for h in heads]
    return (f"canvas [{max(hs)}, {max(ws)}] is the smallest that holds the {len(heads)} file"
            f"{'s' if len(heads) > 1 else ''} {chosen} (heights {spread(hs)}; widths {spread(ws)})")


def _name(file: File) -> str:
    return f"{file[0][2]}::{file[1].filename}"


def _measure(files: list[File]) -> list[Head]:
    """The PNG header of every file, in the order given (the files of one zip follow each other)."""
    heads: list[Head] = []
    k = 0
    while k < len(files):
        n = k
        while n < len(files) and files[n][0] is files[k][0]:
            n += 1
        heads += _scan(files[k][0], [info for _, info in files[k:n]])
        k = n
    return heads


def _too_large(file: File, head: Head, canvas: tuple[int, int], chosen: str,
               measure: Callable[[], list[Head]]) -> str:
    """The error for a file that does not fit the canvas: the canvas that would hold all the array's files, then
    the file (the answer first: `harness describe` cuts an error short)."""
    try:
        sizes = _sizes(measure(), chosen)
    except ValueError as e:     # a file among them that is no PNG: say so, the canvas error stands
        sizes = f"the sizes of the files {chosen} could not be read ({e})"
    return (f"params.canvas {canvas[0]}x{canvas[1]} is too small: {sizes}; {_name(file)} is {head[0]}x{head[1]} "
            "(height x width) and nothing is cropped")


class _Canvas:
    access = "plane"            # one file per z plane: any y/x region costs decoding that whole image
    voxel_size_nm = None        # a PNG's pHYs chunk is not read

    def __init__(self, files: list[File], canvas: tuple[int, int], first: Head, chosen: str):
        self._files = files                             # one per z plane
        self._canvas, self._chosen = canvas, chosen     # chosen: how the files were picked, for an error
        self.dtype, self._samples = _kind(first, _name(files[0]))       # every file must match both
        self.axes = "zyx" if self._samples == 1 else "zcyx"
        self._plane_shape = (() if self._samples == 1 else (self._samples,)) + canvas
        self.shape = (len(files), *self._plane_shape)
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built (the c planes of a file share it)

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
        """Plane k: image k in the centre of a canvas of zeros, (Y, X) or (3, Y, X)."""
        if self._last is None or self._last[0] != k:
            file, name = self._files[k], _name(self._files[k])
            data = file[0][1].read(file[1])             # zipfile inflates the member and checks its CRC
            head = _ihdr(data[:PNG_HEAD], name)
            kind, (h, w), (H, W) = _kind(head, name), head[:2], self._canvas
            if kind != (self.dtype, self._samples):
                raise ValueError(f"{name}: a {_say(*kind)} PNG, but the first file is "
                                 f"{_say(self.dtype, self._samples)}; all files of one array must agree")
            if h > H or w > W:
                raise ValueError(_too_large(file, head, self._canvas, self._chosen, lambda: _measure(self._files)))
            img = np.asarray(imagecodecs.png_decode(data))
            if img.shape != (h, w) + (() if self._samples == 1 else (self._samples,)) or img.dtype != self.dtype:
                raise ValueError(f"{name}: decoded as {img.dtype} {img.shape}, not the {_say(*kind)} {h}x{w} of "
                                 "its header (a tRNS chunk adds an alpha sample); not read")
            y, x = (H - h) // 2, (W - w) // 2
            plane = np.zeros(self._plane_shape, self.dtype)
            plane[..., y:y + h, x:x + w] = img if self._samples == 1 else np.moveaxis(img, 2, 0)
            self._last = (k, plane)
        return self._last[1]


def _open_zip(url: str, io: IO) -> Zip:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip, a server without Range)."""
    try:
        f = io.open(url)
        return f, ZipFile(f), url
    except NeedsFetch:
        f = open(io.fetch(url), "rb")
        return f, ZipFile(f), url


def _box(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, canvas, larger, oversize, count = (p.get(k) for k in ("glob", "canvas", "larger_than", "oversize", "count"))
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be a member name pattern such as 'images/*/*.png', got {glob!r}")
    if canvas is not None and not _box(canvas):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if larger is not None and not _box(larger):
        raise ValueError(f"params.larger_than must be [height, width], two positive whole numbers, got {larger!r}")
    if oversize not in (None, "skip"):
        raise ValueError(f"params.oversize must be 'skip' or left out, got {oversize!r}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number of planes, got {count!r}")
    if len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls name the same zip twice")
    files: list[File] = []
    for url in src.urls:
        if any(ch in url.partition("::")[2] for ch in "*?["):
            raise ValueError(f"{url}: a url names the zip that holds the images; the pattern for the images "
                             "inside it goes in params.glob")
        z = _open_zip(url, io)
        infos = [i for i in z[1].infolist() if not i.is_dir()]
        found = sorted((i for i in infos if fnmatchcase(i.filename, glob)), key=lambda i: i.filename)
        if not found:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; it holds {len(infos)} files, the "
                             f"first of them {[i.filename for i in infos[:5]]}")
        files += [(z, i) for i in found]
    chosen = f"that params.glob {glob!r} matches"
    if canvas is None:
        raise ValueError(f"params.canvas is missing ([height, width] of every plane): "
                         f"{_sizes(_measure(files), chosen)}")
    by_size = larger is not None or oversize is not None    # files are chosen by size: every header is read
    heads = _measure(files if by_size else files[:1])
    if larger is not None:
        keep = [k for k, head in enumerate(heads) if head[0] > larger[0] or head[1] > larger[1]]
        if not keep:
            raise ValueError(f"every file fits params.larger_than {larger[0]}x{larger[1]}, so the array is empty: "
                             f"{_sizes(heads, chosen)}")
        files, heads = [files[k] for k in keep], [heads[k] for k in keep]
        chosen += f" and that do not fit params.larger_than {larger[0]}x{larger[1]}"
    over = [k for k, head in enumerate(heads) if head[0] > canvas[0] or head[1] > canvas[1]]
    if over and oversize is None:
        every = (lambda: heads) if by_size else (lambda: _measure(files))
        raise ValueError(_too_large(files[over[0]], heads[over[0]], (canvas[0], canvas[1]), chosen, every))
    if over:
        if len(over) == len(heads):
            raise ValueError(f"no file fits params.canvas {canvas[0]}x{canvas[1]}, so params.oversize skips them "
                             f"all: {_sizes(heads, chosen)}")
        fits = sorted(set(range(len(heads))) - set(over))
        files, heads = [files[k] for k in fits], [heads[k] for k in fits]
        chosen += f" and that fit params.canvas {canvas[0]}x{canvas[1]}"
    if count is not None and count != len(files):
        raise ValueError(f"params.count is {count}, but {len(files)} files are the ones {chosen}")
    return _Canvas(files, (canvas[0], canvas[1]), heads[0], chosen)
