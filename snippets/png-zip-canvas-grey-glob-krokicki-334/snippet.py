"""PNG images of differing height and width, chosen by glob from the members of a zip, one file per z plane on a
canvas the binding gives; with `params.samples` grey, one grey plane per file whatever PNG colour type it has.

An array has one shape, so every plane is `params.canvas` (height, width). A file's pixels sit unchanged in the
centre of its plane, at row (height - h) // 2 and column (width - w) // 2, and the rest of the plane is
`params.fill` (0 unless given). Nothing is cropped or resampled.

One folder can hold the same kind of grey picture (a mask) in several colour types, because its files went
through different programs. With `samples: grey` each file is one plane (`zyx`):

- grey (colour type 0): the stored values;
- RGB (2): the one value the three samples share; a file where they differ raises;
- grey with alpha (4), RGB with alpha (6): the same, the alpha sample left out. It must be opaque on every pixel.

Without it the files must be all grey (`zyx`) or all RGB (`zcyx`, R, G, B as c).

`open_array` reads each zip's directory and the PNG header (IHDR) of every file the glob chooses, so heights,
widths, bit depths and colour types are known before any pixel is, and an error says what the files are. `read`
inflates and decodes the files of the planes it is asked for, and none for a region that lies on the fill.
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
COLOURS = {0: 1, 4: 1, 2: 3, 6: 3}      # the colour samples of the types this snippet reads; alpha is not one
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


def _offers(found: list[Found]) -> str:
    """What the files offer the params: their heights and widths, the smallest canvas that holds them all, how
    many fit each square, and how many there are of each bit depth and colour type."""
    hs, ws = [f[3] for f in found], [f[4] for f in found]
    fits = []
    for s in SQUARES:
        n = sum(h <= s and w <= s for h, w in zip(hs, ws))
        if n:
            fits.append(f"{n} fit {s}x{s}")
        if n == len(found):
            break
    first: dict[tuple[int, int], str] = {}
    count: dict[tuple[int, int], int] = {}
    for _, _, member, _, _, depth, kind in found:
        first.setdefault((depth, kind), member)
        count[depth, kind] = count.get((depth, kind), 0) + 1
    types = [f"{n} {depth} bit {KINDS[kind]} (the first is {first[depth, kind]})"
             for (depth, kind), n in sorted(count.items())]
    return (f"the {len(found)} files are {min(hs)} to {max(hs)} pixels high and {min(ws)} to {max(ws)} wide (height "
            f"x width; the smallest canvas that holds them all is [{max(hs)}, {max(ws)}]; {', '.join(fits)}); "
            f"by PNG type they are {', '.join(types)}")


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
    """(height, width, bit depth, colour type) from the start of a PNG that this snippet reads."""
    if head[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (starts {head[:8]!r}); params.glob chooses the files of the array, "
                         "so narrow it to the PNGs")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind == 3:
        raise ValueError(f"{name}: a palette PNG ({depth} bit). Its pixels are indices into a colour table, and "
                         "whether the index or the colour is the value is not something the file says; this "
                         "snippet reads grey and RGB PNGs, with or without alpha")
    if kind not in COLOURS or depth not in (8, 16):
        raise ValueError(f"{name}: a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG; this snippet reads 8 "
                         "and 16 bit files (the decoder rescales 1, 2 and 4 bit values to 0..255, so the stored "
                         "values would be lost)")
    return height, width, depth, kind


class _Canvas:
    """One file per z plane, each in the centre of a canvas of `fill`. A file is decoded when a region that meets
    it is read; the last one decoded is kept, so the patches and c planes of one file cost one decoding."""
    access = "plane"            # one file per z plane: a y/x region that meets the file costs decoding it whole
    voxel_size_nm = None        # nothing in the files is read as a pixel size (a PNG's pHYs is a print size)

    def __init__(self, planes: list[Found], canvas: tuple[int, int], grey: bool, fill: int):
        self._planes, self._canvas, self._grey, self._fill = planes, canvas, grey, fill
        self._nc = 1 if grey else COLOURS[planes[0][6]]
        self.axes = "zcyx" if self._nc > 1 else "zyx"
        self.shape = (len(planes), *((self._nc,) if self._nc > 1 else ()), *canvas)
        self.dtype = np.dtype("uint8" if planes[0][5] == 8 else "uint16")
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
        (H, W), (h, w) = self._canvas, self._planes[k][3:5]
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

    def _image(self, k: int) -> np.ndarray:
        """File k decoded, as (C, h, w): C is 1 for a grey file and for any file read with samples grey."""
        if self._last is None or self._last[0] != k:
            self._last = (k, self._decode(k))
        return self._last[1]

    def _decode(self, k: int) -> np.ndarray:
        z, url, member, h, w, depth, kind = self._planes[k]
        name = f"{url}::{member}"
        data = z.read(member)               # zipfile inflates the member and checks its CRC
        try:
            a = np.asarray(imagecodecs.png_decode(data))
        except imagecodecs.PngError as e:
            raise ValueError(f"{name}: the PNG does not decode: {e}") from e
        colours = COLOURS[kind]
        samples = a.shape[2] if a.ndim == 3 else 1
        # an alpha sample follows the colours when the file stores one (colour types 4 and 6), and when it names a
        # transparent colour in a tRNS chunk: the decoder then makes the sample, 0 on the pixels of that colour
        if a.ndim not in (2, 3) or a.shape[:2] != (h, w) or a.dtype != self.dtype \
                or samples not in (colours, colours + 1):
            raise ValueError(f"{name}: a {depth} bit {KINDS[kind]} PNG of {h}x{w} decoded to {a.dtype} {a.shape}, "
                             "which is not what its header says")
        a = a.reshape(h, w, samples)
        if samples > colours:
            clear = a[..., -1] != np.iinfo(self.dtype).max
            if clear.any():
                alphas = a[..., -1][clear]
                raise ValueError(
                    f"{name}: {int(clear.sum())} of the {h * w} pixels are not opaque (alpha {int(alphas.min())}.."
                    f"{int(alphas.max())}), so the picture is not its colour samples alone. This snippet leaves "
                    "out an alpha sample only when it is opaque on every pixel; narrow params.glob to leave the "
                    "file out (and the glob of the array it pairs with), or read the files with a snippet that "
                    "has a param for alpha")
        if colours == 3 and self._grey:
            differ = (a[..., 0] != a[..., 1]) | (a[..., 0] != a[..., 2])
            if differ.any():
                y, x = (int(v[0]) for v in np.nonzero(differ))
                raise ValueError(
                    f"{name}: params.samples is 'grey', but R, G and B differ on {int(differ.sum())} of the "
                    f"{h * w} pixels (first at y {y}, x {x}: {', '.join(str(int(v)) for v in a[y, x, :3])}), so "
                    "this is not a grey picture saved as RGB. Without params.samples RGB files are read with "
                    "their samples as the c axis; or narrow params.glob to leave the file out")
            colours = 1
        return np.ascontiguousarray(np.moveaxis(a[..., :colours], 2, 0))


def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, canvas, samples, fill, count = p.get("glob"), p.get("canvas"), p.get("samples"), p.get("fill", 0), \
        p.get("count")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'train/masks/*.png', got {glob!r}")
    if canvas is not None and not _size(canvas):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if samples not in (None, "grey"):
        raise ValueError("params.samples must be 'grey' (every file is one grey plane whatever its PNG colour "
                         f"type) or absent (the files are all grey, or all RGB with c as an axis), got {samples!r}")
    if not isinstance(fill, int) or isinstance(fill, bool) or fill < 0:
        raise ValueError(f"params.fill must be a whole number from 0 to the dtype's largest value, got {fill!r}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the files (at most one '::'); the pattern "
                             "for the files inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls:
        raise ValueError("the urls match no zip")
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")

    found: list[Found] = []
    for url in urls:
        z, f = _open_zip(url, io)
        if glob is None:
            raise ValueError("params.glob is required: the member name pattern of the array's files, such as "
                             f"'train/masks/*.png'; {url} has {_folders(z)}")
        names = sorted(n for n in z.namelist() if not n.endswith("/") and fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; the zip has {_folders(z)}")
        heads = _heads(f, [z.getinfo(n) for n in names], url)
        found += [(z, url, n, *_ihdr(head, f"{url}::{n}")) for n, head in zip(names, heads)]

    if len({f[5] for f in found}) > 1:
        raise ValueError(f"the files that params.glob {glob!r} chooses have two bit depths, and an array has one "
                         f"dtype: {_offers(found)}. 8 and 16 bit files are two arrays: narrow params.glob")
    grey = samples == "grey"
    if not grey and len({COLOURS[f[6]] for f in found}) > 1:
        raise ValueError(f"the files that params.glob {glob!r} chooses are not of one PNG colour type: "
                         f"{_offers(found)}. params.samples 'grey' reads each of them as one grey plane (zyx), an "
                         "RGB file as the one value its three samples share, and raises at read on a file where "
                         "they differ; without it the files must be all grey (zyx) or all RGB (zcyx)")
    if canvas is None:
        raise ValueError(f"params.canvas is required: [height, width] of every plane; {_offers(found)}")
    H, W = canvas
    larger = [f for f in found if f[3] > H or f[4] > W]
    if larger:
        raise ValueError(f"{len(larger)} of the files are larger than params.canvas {H}x{W}, e.g. {larger[0][1]}::"
                         f"{larger[0][2]} ({larger[0][3]}x{larger[0][4]}); {_offers(found)}. Nothing is cropped: "
                         "give a canvas that holds them, or narrow params.glob")
    if count is not None and count != len(found):
        raise ValueError(f"params.count is {count}, but the urls and params.glob choose {len(found)} files (the "
                         f"first is {found[0][2]}, the last {found[-1][2]})")
    if fill >= 1 << found[0][5]:
        raise ValueError(f"params.fill is {fill}, but the files are {found[0][5]} bit: at most "
                         f"{(1 << found[0][5]) - 1}")
    return _Canvas(found, (H, W), grey, fill)
