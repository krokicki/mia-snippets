"""PNG images of differing height and width, chosen by glob from the members of a zip, one image per z plane; or,
with `params.masks`, the mask file of each of those images on the same planes.

An array has one shape, so every plane is `params.canvas` (height, width). An image's pixels sit unchanged in the
centre of its plane, at row (height - h) // 2 and column (width - w) // 2, and the rest of the plane is
`params.fill` (0 unless given). Nothing is cropped or resampled.

`open_array` reads each zip's directory and the PNG header (IHDR) of every image the glob chooses, so the heights
and widths are known before any pixel is: images that do not fit the canvas raise there or are left out
(`skip_larger`), images that fit a smaller size can be left to another array (`skip_fitting`), and an error says
what sizes the files have. Raw and label of one binding take the same urls, glob and size params, so both choose
the same images and plane k of both is the k-th of them. `read` inflates and decodes the files of the planes it
is asked for, and none for a region that lies on the fill.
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

PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 29                   # a PNG's signature (8) and its IHDR chunk up to the interlace byte
INFLATE = 4096              # compressed bytes of a deflated member read to inflate its first HEAD bytes
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
GAP = 1 << 20               # headers closer together than io's 1 MiB blocks are read in one request ...
RUN = 64 << 20              # ... of at most this many bytes
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
SQUARES = (64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384)

Found = tuple[ZipFile, str, str, int, int, int, int]    # (zip, its url, member, height, width, bit depth, colour type)


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob: its folders with the number of files directly in each, for an error message."""
    count: dict[str, int] = {}
    for n in z.namelist():
        if not n.endswith("/"):
            folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
            count[folder] = count.get(folder, 0) + 1
    shown = [f"{folder} ({n} files)" for folder, n in sorted(count.items())]
    return ", ".join(shown[:30]) + (f", ... ({len(shown)} folders)" if len(shown) > 30 else "")


def _sizes(found: list[Found]) -> str:
    """What the images offer a canvas: the range of their heights and widths and how many fit each square."""
    hs, ws = [f[3] for f in found], [f[4] for f in found]
    fits = []
    for s in SQUARES:
        n = sum(h <= s and w <= s for h, w in zip(hs, ws))
        if n:
            fits.append(f"{n} fit {s}x{s}")
        if n == len(found):
            break
    return (f"the {len(found)} images are {min(hs)} to {max(hs)} pixels high and {min(ws)} to {max(ws)} wide "
            f"(height x width; {', '.join(fits)})")


def _open_zip(url: str, io: IO) -> tuple[ZipFile, BinaryIO]:
    """The zip at `url` and the file it is read through: by range when it can be (a plain URL, a stored member of
    an outer zip), else staged whole (a deflated member of an outer zip, a server without Range)."""
    try:
        f = io.open(url)
    except NeedsFetch:
        f = open(io.fetch(url), "rb")
    return ZipFile(f), f


def _head(at: Callable[[int, int], bytes], info: ZipInfo, name: str) -> bytes:
    """The first HEAD bytes of a member's data, inflated if need be; `at(pos, n)` gives n bytes of the zip."""
    local = at(info.header_offset, 30)
    if len(local) != 30 or local[:4] != b"PK\x03\x04":
        raise ValueError(f"{name}: the zip has no local file header where its directory says")
    if info.flag_bits & 1:
        raise ValueError(f"{name} is encrypted")
    name_len, extra_len = struct.unpack("<2H", local[26:30])
    data = info.header_offset + 30 + name_len + extra_len
    if info.compress_type == ZIP_STORED:
        return at(data, min(HEAD, info.compress_size))
    if info.compress_type == ZIP_DEFLATED:
        return zlib.decompressobj(-15).decompress(at(data, min(INFLATE, info.compress_size)), HEAD)
    raise ValueError(f"{name}: zip compression method {info.compress_type}; stored and deflated members are read")


def _heads(f: BinaryIO, infos: list[ZipInfo], url: str) -> list[bytes]:
    """The first HEAD bytes of each member's data. Members that lie close together in the zip are read in one piece
    (io reads in 1 MiB blocks whatever is asked, and a request for a long run is cheaper than one per member)."""
    span = {id(i): 30 + 2 * len(i.filename.encode()) + SLACK + (HEAD if i.compress_type == ZIP_STORED else INFLATE)
            for i in infos}
    heads: dict[int, bytes] = {}
    order = sorted(infos, key=lambda i: i.header_offset)
    k = 0
    while k < len(order):
        start = order[k].header_offset
        end, j = start + span[id(order[k])], k + 1
        while j < len(order) and order[j].header_offset - end < GAP and order[j].header_offset - start < RUN:
            end, j = max(end, order[j].header_offset + span[id(order[j])]), j + 1
        f.seek(start)
        run = f.read(end - start)       # short at the end of the zip

        def at(pos: int, n: int, start: int = start, run: bytes = run) -> bytes:
            if start <= pos and pos + n <= start + len(run):
                return run[pos - start:pos - start + n]
            f.seek(pos)                 # an extra field longer than SLACK: read where the header points
            return f.read(n)

        for info in order[k:j]:
            heads[id(info)] = _head(at, info, f"{url}::{info.filename}")
        k = j
    return [heads[id(i)] for i in infos]


def _ihdr(head: bytes, name: str) -> tuple[int, int, int, int]:
    """(height, width, bit depth, colour type) from the start of a PNG; this snippet reads 8 and 16 bit grey and
    RGB images."""
    if head[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (starts {head[:8]!r})")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind not in (0, 2) or depth not in (8, 16):
        raise ValueError(f"{name}: a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG; this snippet reads 8 "
                         "and 16 bit grey and RGB PNGs")
    return height, width, depth, kind


class _Canvas:
    """One file per z plane, each in the centre of a canvas of `fill`. A file is decoded when a region that meets
    it is read; the last one decoded is kept, so the patches and c planes of one image cost one decoding."""
    access = "plane"            # one file per z plane: a y/x region that meets the image costs decoding it whole
    voxel_size_nm = None        # nothing in the files is read as a pixel size (a PNG's pHYs is a print size)

    def __init__(self, planes: list[tuple[ZipFile, str, str, int, int]], canvas: tuple[int, int], depth: int,
                 kind: int, grey: bool, fill: int, what: str):
        self._planes = planes   # (zip, its url, the member to decode, the height and width it must have)
        self._canvas, self._kind, self._grey, self._fill, self._what = canvas, kind, grey, fill, what
        self._nc = 3 if kind == 2 and not grey else 1
        self.axes = "zcyx" if self._nc > 1 else "zyx"
        self.shape = (len(planes), *((self._nc,) if self._nc > 1 else ()), *canvas)
        self.dtype = np.dtype("uint8" if depth == 8 else "uint16")
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._planes))[z], idx)    # IndexError when out of range, like numpy
        planes = [self._plane(k, idx) for k in range(len(self._planes))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, idx: tuple[int | slice, ...]) -> np.ndarray:
        """The region `idx` (([c,] y, x)) of plane k: file k's pixels where the region meets them, fill elsewhere."""
        (H, W), (h, w) = self._canvas, self._planes[k][3:]
        top, left = (H - h) // 2, (W - w) // 2
        ys, xs = np.arange(H)[idx[-2]], np.arange(W)[idx[-1]]       # the canvas rows and columns asked for
        rows, cols = np.atleast_1d(ys), np.atleast_1d(xs)
        on_y, on_x = (rows >= top) & (rows < top + h), (cols >= left) & (cols < left + w)
        out = np.full((self._nc, len(rows), len(cols)), self._fill, self.dtype)
        if on_y.any() and on_x.any():
            img = self._image(k)
            out[:, np.flatnonzero(on_y)[:, None], np.flatnonzero(on_x)[None, :]] = \
                img[:, (rows[on_y] - top)[:, None], (cols[on_x] - left)[None, :]]
        out = out[:, 0 if np.ndim(ys) == 0 else slice(None), 0 if np.ndim(xs) == 0 else slice(None)]
        return out[idx[0]] if self._nc > 1 else out[0]

    def _name(self, k: int) -> str:
        return f"{self._planes[k][1]}::{self._planes[k][2]}"

    def _image(self, k: int) -> np.ndarray:
        """File k decoded, as (C, h, w): C is 1 for a grey file and for an RGB one read with samples grey."""
        if self._last is None or self._last[0] != k:
            z, _, member, h, w = self._planes[k]
            data = z.read(member)               # zipfile inflates the member and checks its CRC
            if data[:8] != PNG:
                raise ValueError(f"{self._name(k)} is not a PNG (starts {data[:8]!r})")
            a = np.asarray(imagecodecs.png_decode(data))
            kind = {2: "grey", 3: "RGB" if a.shape[-1] == 3 else f"{a.shape[-1]}-sample"}.get(a.ndim, "unreadable")
            if kind != KINDS[self._kind] or a.dtype != self.dtype:
                raise ValueError(f"{self._name(k)}: a {a.dtype} {kind} PNG, but the first {self._what} of the array "
                                 f"is {self.dtype} {KINDS[self._kind]}; all files of one array must agree (a PNG "
                                 "with a transparent colour decodes with an alpha sample)")
            if a.shape[:2] != (h, w):
                raise ValueError(f"{self._name(k)}: the {self._what} is {a.shape[0]}x{a.shape[1]} (height x width), "
                                 f"but the image of its plane is {h}x{w}; a file is placed by its image's size, so "
                                 "the two must be equal")
            if a.ndim == 2:
                a = a[None]
            elif self._grey:
                if not ((a[..., 0] == a[..., 1]).all() and (a[..., 0] == a[..., 2]).all()):
                    raise ValueError(f"{self._name(k)}: params.samples is 'grey', but the R, G and B samples "
                                     "differ; without it the samples are the c axis")
                a = a[None, ..., 0]
            else:
                a = np.moveaxis(a, 2, 0)
            self._last = (k, a)
        return self._last[1]


def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, canvas, masks, samples = p.get("glob"), p.get("canvas"), p.get("masks"), p.get("samples")
    fill, count, skip_larger, skip_fitting = p.get("fill", 0), p.get("count"), p.get("skip_larger", False), \
        p.get("skip_fitting")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'train/images/img_*.png', got {glob!r}")
    for key, value in (("canvas", canvas), ("skip_fitting", skip_fitting)):
        if value is not None and not _size(value):
            raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    if masks is not None and not (isinstance(masks, list) and len(masks) == 2 and masks[0] != masks[1]
                                  and all(isinstance(m, str) and m for m in masks)):
        raise ValueError("params.masks must be [old, new], two different pieces of text: an image's member name with "
                         "`old` replaced by `new` is its mask's, e.g. ['/images/img_', '/masks/msk_']; got "
                         f"{masks!r}")
    if samples not in (None, "grey"):
        raise ValueError(f"params.samples must be 'grey' (or absent), got {samples!r}")
    if not isinstance(fill, int) or isinstance(fill, bool) or fill < 0:
        raise ValueError(f"params.fill must be a whole number from 0 to the dtype's largest value, got {fill!r}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if not isinstance(skip_larger, bool):
        raise ValueError(f"params.skip_larger must be true or false, got {skip_larger!r}")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the images (at most one '::'); the pattern "
                             "for the images inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls:
        raise ValueError("the urls match no zip")
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")

    found: list[Found] = []
    files: dict[str, BinaryIO] = {}
    for url in urls:
        z, files[url] = _open_zip(url, io)
        if glob is None:
            raise ValueError("params.glob is required: the member name pattern of the images, such as "
                             f"'train/images/img_*.png'; {url} has {_folders(z)}")
        names = sorted(n for n in z.namelist() if not n.endswith("/") and fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; the zip has {_folders(z)}")
        heads = _heads(files[url], [z.getinfo(n) for n in names], url)
        found += [(z, url, n, *_ihdr(head, f"{url}::{n}")) for n, head in zip(names, heads)]
    depth, kind = found[0][5:]
    for z, url, n, _, _, d, c in found:
        if (d, c) != (depth, kind):
            raise ValueError(f"{url}::{n} is a {d} bit {KINDS[c]} PNG, but the first image, {found[0][1]}::"
                             f"{found[0][2]}, is {depth} bit {KINDS[kind]}; all images of one array must agree")
    if canvas is None:
        raise ValueError("params.canvas is required: [height, width] of every plane; "
                         f"{_sizes(found)}. Images larger than it raise, or are left out with skip_larger: true")
    H, W = canvas
    larger = [f for f in found if f[3] > H or f[4] > W]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of the images are larger than params.canvas {H}x{W}, e.g. {larger[0][1]}::"
                         f"{larger[0][2]} ({larger[0][3]}x{larger[0][4]}); {_sizes(found)}. Nothing is cropped: "
                         "give a canvas that holds them, or skip_larger: true to leave them out of the array")
    chosen = [f for f in found if f[3] <= H and f[4] <= W
              and not (skip_fitting and f[3] <= skip_fitting[0] and f[4] <= skip_fitting[1])]
    if not chosen:
        raise ValueError(f"no image is left: {len(larger)} are larger than params.canvas {H}x{W} and the others fit "
                         f"params.skip_fitting {skip_fitting}; {_sizes(found)}")
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but the urls, params.glob and the size params choose "
                         f"{len(chosen)} images (of {len(found)} the glob matches)")

    what = "image"
    planes = [(z, url, n, h, w) for z, url, n, h, w, _, _ in chosen]
    if masks is not None:       # the label form: the same planes, each read from its image's mask file
        what, old, new = "mask", *masks
        members: dict[str, set[str]] = {}
        for k, (z, url, n, h, w) in enumerate(planes):
            if n.count(old) != 1:
                raise ValueError(f"{url}::{n} holds params.masks' first text {old!r} {n.count(old)} times; it must "
                                 "occur once in every image's member name to be replaced")
            member = n.replace(old, new)
            if url not in members:
                members[url] = set(z.namelist())
            if member not in members[url]:
                raise ValueError(f"{url}::{n} has no mask: params.masks {masks} names {member}, which is not in "
                                 f"the zip; it has {_folders(z)}")
            planes[k] = (z, url, member, h, w)
        z, url, member = planes[0][:3]
        _, _, depth, kind = _ihdr(_heads(files[url], [z.getinfo(member)], url)[0], f"{url}::{member}")
    if samples is not None and kind != 2:
        raise ValueError(f"params.samples is 'grey', but the {what}s are {KINDS[kind]} PNGs with one sample; drop it")
    if fill >= 1 << depth:
        raise ValueError(f"params.fill is {fill}, but the files are {depth} bit: at most {(1 << depth) - 1}")
    return _Canvas(planes, (H, W), depth, kind, samples == "grey", fill, what)
