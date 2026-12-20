"""Colour JPEG pictures of differing sizes in a zip and, in sibling folders of the same zip, one PNG per picture
that marks something on it (a mask, an edge map), paired by file stem and read as a binary label.

`params.array` says which array an entry of the binding is:

- 'pictures': the urls are the pictures, `<zip>::<member or glob>`. One picture per z plane, red, green and blue
  along c (`zcyx`, uint8), in the order the urls give them (a glob's matches sorted by member name).
- 'masks': the urls are the PNGs and `params.pictures` the urls of the pictures they belong to (the raw's urls).
  The PNG of `<folder>/<any name>/<stem>.jpg` is `<folder>/<any other name>/<stem>.png` of the same zip: same
  stem, and the same folder above the one the file lies in. Plane k is the PNG of picture k (`zyx`, uint8), 1
  where its grey is at least `params.threshold` (128 unless given) and 0 elsewhere. A plane without a 1 is a
  plane like any other.

A PNG is read by its own header: palette (the grey of each pixel's palette colour, never the stored index: the
palettes differ from file to file), grey, grey with alpha, RGB or RGB with alpha, 8 bits. The grey of a colour
whose three samples are equal is that sample. A colour whose samples differ raises with a count, unless they
differ by no more than `params.tint`: then its grey is its luma, (19595 R + 38470 G + 7471 B + 32768) >> 16. A
pixel that is not opaque raises with a count and the rows and columns it lies in, unless `params.transparent` is
'background': then its grey is weighted by its alpha, as if the file lay on black, so a transparent pixel is 0.

An array has one shape and the pictures have several, so every plane is `params.canvas` (height, width): a
picture sits unchanged in the centre of its plane, at row (height - h) // 2 and column (width - w) // 2, its PNG
at the same place, and the rest of the plane is 0. A PNG must have its picture's height and width, which is
checked when a plane is read, against the picture's frame header.

`open_array` reads the zip's directory and nothing else once `canvas` is given. Without it open measures: the
header of every PNG (they are small and lie together in the zip), never the pictures, and raises with the sizes
found and the canvas to give.
"""
import struct
import zlib
from collections import Counter
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

ARRAYS = ("pictures", "masks")              # params.array
PNG = b"\x89PNG\r\n\x1a\n"
SOI = b"\xff\xd8"
# the frame headers SOF0 to SOF15, which hold the size; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC) are other segments
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})    # markers without a length field: TEM, RSTn, SOI
HEAD = 4096                 # bytes of a picture read for its frame header; one that has it later is read whole
GREY, RGB, PALETTE, GREY_ALPHA, RGB_ALPHA = 0, 2, 3, 4, 6          # a PNG's colour types
KINDS = {GREY: "grey", RGB: "RGB", PALETTE: "palette", GREY_ALPHA: "grey with alpha", RGB_ALPHA: "RGB with alpha"}
PALETTE_DEPTHS = (1, 2, 4, 8)
IHDR_END = 33               # a PNG's signature and its IHDR chunk
PEEK = 1024                 # bytes of a deflated member that are inflated for those first IHDR_END bytes
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
GAP = 1 << 20               # members closer together than io's 1 MiB blocks are read in one piece ...
RUN = 32 << 20              # ... of at most this many bytes
LISTED = 6                  # names an error lists
FOLDERS = 16                # folders an error lists

Size = tuple[int, int]      # (height, width)


def _some(names: list[str], limit: int = LISTED) -> str:
    return ", ".join(repr(n) for n in names[:limit]) + (f", ... ({len(names)} in all)" if len(names) > limit else "")


def _split(url: str) -> tuple[str, str]:
    """(zip url, member) of `<zip>::<member>`."""
    container, _, member = url.rpartition("::")
    return container, member


def _key(url: str) -> tuple[str, str, str]:
    """What pairs a picture with its PNG: the zip, the folder above the one the file lies in, and the file's
    name without its extension. Brackets and other signs in a stem are plain characters here."""
    container, member = _split(url)
    folder, _, name = member.rpartition("/")
    return container, folder.rpartition("/")[0], name.rpartition(".")[0] if "." in name[1:] else name


def _folders(io: IO, urls: list[str]) -> str:
    """What the zips of `urls` offer: their folders, each with its number of files by extension and a first file."""
    lines = []
    for container in dict.fromkeys(_split(u)[0] for u in urls if "::" in u):
        found: dict[str, tuple[Counter, list[str]]] = {}
        for n in sorted(io.list(container)):
            if not n.endswith("/"):
                folder, _, file = n.rpartition("/")
                counts, files = found.setdefault(folder + "/" if folder else "(top level)", (Counter(), []))
                counts["." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"] += 1
                files.append(file)
        order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), d))    # macOS sidecar folders last
        lines.append(f"{container} holds " + "; ".join(
            f"{d} ({', '.join(f'{c} {e}' for e, c in found[d][0].most_common(3))}, e.g. {found[d][1][0]!r})"
            for d in order[:FOLDERS]) + (f"; and {len(order) - FOLDERS} more folders" if len(order) > FOLDERS else ""))
    return ". ".join(lines)


def _expand(io: IO, urls: list[str], what: str) -> list[str]:
    """The files `urls` stand for, each `<zip>::<member>`: a glob's matches sorted by member name, the urls in the
    order given. A file named twice raises."""
    plain = [u for u in urls if "::" not in u]
    if plain or not urls:
        raise ValueError(f"{what} must name the files inside a zip, each '<zip url>::<member name or glob>' such "
                         f"as '<zip url>::<folder>/*.jpg'; got {urls!r}")
    out: list[str] = []
    for url in urls:
        try:
            out += io.expand(url)
        except ValueError as e:         # a glob without a match
            raise ValueError(f"{what}: {e}. {_folders(io, [url])}") from e
    twice = [u for u, n in Counter(out).items() if n > 1]
    if twice:
        raise ValueError(f"{what} name the same file twice: {_some(twice)}")
    return out


def _paired(io: IO, pngs: list[str], pictures: list[str]) -> list[str]:
    """The PNG of each picture, in the pictures' order: the one with the picture's key. Open raises unless every
    picture has exactly one PNG and every PNG a picture."""
    mine: dict[tuple[str, str, str], str] = {}
    theirs: dict[tuple[str, str, str], str] = {}
    for found, urls, what in ((mine, pngs, "the urls"), (theirs, pictures, "params.pictures")):
        for url in urls:
            other = found.setdefault(_key(url), url)
            if other != url:
                raise ValueError(f"{what} name two files with one stem in the folders of one folder, {other} and "
                                 f"{url}; stems then do not pair a picture with its PNG")
    bare = [u for k, u in theirs.items() if k not in mine]
    spare = [u for k, u in mine.items() if k not in theirs]
    if bare or spare:
        raise ValueError(f"the urls and params.pictures do not pair one to one: {len(bare)} of {len(theirs)} "
                         f"pictures have no PNG among the urls{' (' + _some(bare, 3) + ')' if bare else ''} and "
                         f"{len(spare)} of {len(mine)} PNGs belong to no picture"
                         f"{' (' + _some(spare, 3) + ')' if spare else ''}. The PNG of "
                         "<folder>/<any name>/<stem>.jpg is <folder>/<another name>/<stem>.png of the same zip. "
                         f"{_folders(io, pngs + pictures)}")
    return [mine[k] for k in theirs]


def _bytes(io: IO, url: str) -> bytes:
    """A member whole: a stored one by range, a deflated one staged (inflated and CRC-checked by io)."""
    try:
        with io.open(url) as f:
            return f.read()
    except NeedsFetch:
        return io.fetch(url).read_bytes()


def _frame(head: bytes, name: str) -> tuple[int, int, int] | None:
    """(height, width, components) from a JPEG's frame header (SOFn), walking the segments before it; None when
    `head`, the start of the file, ends before the header does. Nothing is decoded."""
    if head[:2] != SOI:
        raise ValueError(f"{name} is not a JPEG (starts {head[:4]!r}); the pictures are JPEGs")
    pos = 2
    while pos + 4 <= len(head):
        if head[pos] != 0xFF:
            raise ValueError(f"{name}: no JPEG marker at byte {pos} (found {head[pos:pos + 2]!r})")
        marker = head[pos + 1]
        if marker == 0xFF:              # a fill byte before a marker
            pos += 1
        elif marker in BARE:
            pos += 2
        elif marker in SOF:             # FF Cn, length (2), precision (1), height (2), width (2), components (1)
            if pos + 10 > len(head):
                return None
            bits, n = head[pos + 4], head[pos + 9]
            h, w = int.from_bytes(head[pos + 5:pos + 7], "big"), int.from_bytes(head[pos + 7:pos + 9], "big")
            if h == 0 or w == 0 or bits != 8 or n not in (1, 3):
                raise ValueError(f"{name}: a JPEG of {h}x{w} (height x width), {bits} bits, {n} components; the "
                                 "pictures read are 8 bit JPEGs with three components (colour) or one (grey, "
                                 "given as R = G = B)")
            return h, w, n
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{name}: the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(head[pos + 2:pos + 4], "big")
    return None


def _picture_size(io: IO, url: str) -> Size:
    """A picture's (height, width) from its frame header: the start of a stored member by range, a deflated one
    staged whole (a later read of the picture then costs nothing)."""
    try:
        with io.open(url) as f:
            head = f.read(HEAD)
            frame = _frame(head, url) or _frame(head + f.read(), url)
    except NeedsFetch:
        frame = _frame(io.fetch(url).read_bytes(), url)
    if frame is None:
        raise ValueError(f"{url}: the JPEG ends before a frame header (SOF)")
    return frame[:2]


def _ihdr(head: bytes, name: str) -> tuple[int, int, int, int]:
    """(height, width, bit depth, colour type) of the PNG that starts with `head`, one of the layouts read."""
    if head[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (starts {head[:8]!r}); the masks are PNGs")
    if len(head) < IHDR_END or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG cut short or without an IHDR chunk first")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind not in KINDS or depth not in (PALETTE_DEPTHS if kind == PALETTE else (8,)):
        raise ValueError(f"{name} is a PNG of {depth} bits, {KINDS.get(kind, f'colour type {kind}')}; the files "
                         "read are palette PNGs of 1 to 8 bits and 8 bit PNGs that are grey, grey with alpha, RGB "
                         "or RGB with alpha")
    return height, width, depth, kind


def _chunks(data: bytes, name: str) -> list[tuple[bytes, bytes, bytes]]:
    """A PNG's chunks up to IEND as (type, body, the whole chunk with length and CRC). What follows IEND is not
    part of the picture and is not read."""
    out, pos = [], len(PNG)
    while pos + 12 <= len(data):
        n, kind = struct.unpack(">I4s", data[pos:pos + 8])
        end = pos + 12 + n
        if end > len(data):
            break
        out.append((kind, data[pos + 8:pos + 8 + n], data[pos:end]))
        if kind == b"IEND":
            return out
        pos = end
    raise ValueError(f"{name}: a PNG cut short (no IEND chunk)")


def _luma(rgb: np.ndarray) -> np.ndarray:
    """The grey of (..., 3) uint8 colours: ITU-R 601 luma in whole numbers, which is the sample itself where the
    three are equal (the weights add up to 65536)."""
    c = rgb.astype(np.uint32)
    return ((19595 * c[..., 0] + 38470 * c[..., 1] + 7471 * c[..., 2] + 32768) >> 16).astype(np.uint8)


def _grey(data: bytes, name: str, tint: int, threshold: int, transparent: str | None) -> np.ndarray:
    """The PNG in `data` as (h, w) uint8, the grey of each pixel: of its palette colour in a palette file, its
    sample in a grey one, the three samples of an RGB one. Colours and alpha that are not plain raise unless the
    binding has said how they are read."""
    h, w, depth, kind = _ihdr(data[:IHDR_END], name)
    chunks = _chunks(data, name)
    alpha: np.ndarray | None = None
    if kind == PALETTE:
        # The same IDAT stream under a greyscale header: libpng undoes the filters and the interlacing and gives
        # the samples, which are the stored indices, whatever the palette says.
        ihdr = b"IHDR" + chunks[0][1][:9] + bytes([GREY]) + chunks[0][1][10:]
        idx = np.asarray(imagecodecs.png_decode(b"".join(
            [PNG, struct.pack(">I", 13), ihdr, struct.pack(">I", zlib.crc32(ihdr)),
             *(whole for what, _, whole in chunks if what in (b"IDAT", b"IEND"))])))
        if idx.shape != (h, w) or idx.dtype != np.uint8:
            raise ValueError(f"{name}: its indices decoded as {idx.dtype} {idx.shape}, the header says {h}x{w}")
        step = 255 // ((1 << depth) - 1)        # libpng spreads 1, 2 and 4 bit grey over 0..255
        if step > 1:
            idx = idx // step
        plte = b"".join(body for what, body, _ in chunks if what == b"PLTE")
        if not plte or len(plte) % 3:
            raise ValueError(f"{name}: a palette PNG without a valid PLTE chunk")
        colours = np.zeros((256, 3), np.uint8)
        colours[:len(plte) // 3] = np.frombuffer(plte, np.uint8).reshape(-1, 3)
        used = np.flatnonzero(np.bincount(idx.ravel(), minlength=256))
        if used[-1] >= len(plte) // 3:
            raise ValueError(f"{name}: pixel index {int(used[-1])} is outside its palette of {len(plte) // 3}")
        opaque = np.full(256, 255, np.uint8)
        trns = b"".join(body for what, body, _ in chunks if what == b"tRNS")[:256]
        opaque[:len(trns)] = np.frombuffer(trns, np.uint8)
        plain = colours[used]       # only the colours the file uses count: an unused entry says nothing
        if (plain[:, 0] == plain[:, 1]).all() and (plain[:, 1] == plain[:, 2]).all() and (opaque[used] == 255).all():
            return colours[:, 0][idx]
        rgb = colours[idx]
        if (opaque[used] != 255).any():
            alpha = opaque[idx]
    else:
        a = np.asarray(imagecodecs.png_decode(data))
        if a.dtype != np.uint8 or a.shape[:2] != (h, w) or a.ndim not in (2, 3):
            raise ValueError(f"{name}: its header says {h}x{w} of 8 bits and it decoded as {a.dtype} {a.shape}")
        a = a.reshape(h, w, -1)
        n = a.shape[2]              # 2 or 4 with alpha, also where a tRNS chunk names a transparent colour
        if n in (2, 4):
            alpha, a = a[:, :, -1], a[:, :, :-1]
        rgb = a if n >= 3 else np.broadcast_to(a, (h, w, 3))
    low, high = rgb.min(axis=2), rgb.max(axis=2)
    spread = high - low
    if int(spread.max()) > tint:
        over = spread > tint
        packed = rgb[over].astype(np.uint32)        # one number per colour: counting rows is slow
        colour, count = np.unique(packed[:, 0] << 16 | packed[:, 1] << 8 | packed[:, 2], return_counts=True)
        most = [int(colour[count.argmax()]) >> shift & 255 for shift in (16, 8, 0)]
        raise ValueError(f"{name} ({KINDS[kind]} PNG): {int(over.sum())} of its {over.size} pixels have a colour "
                         f"whose R, G and B differ by more than params.tint {tint}: {len(colour)} such colours, "
                         f"differing by up to {int(spread.max())}, most often {most} ({int(count.max())} pixels); "
                         f"{int(((low < threshold) & (high >= threshold)).sum())} pixels have samples on both "
                         f"sides of params.threshold {threshold}, all others are on one side whatever grey is "
                         "made of them. A mask's value is a grey. Where the colours are greys with a tint (the "
                         f"soft edge of a mask drawn over its picture), give params.tint {int(spread.max())} or "
                         "more: a colour whose samples differ by no more than that is read as its luma, (19595 R "
                         "+ 38470 G + 7471 B + 32768) >> 16. A file whose colours differ widely is a picture or "
                         "a mask of several classes, which this snippet does not read")
    grey = rgb[:, :, 0] if not spread.any() else _luma(rgb)
    if alpha is not None and (alpha != 255).any():
        if transparent != "background":
            clear = alpha != 255
            ys, xs = np.nonzero(clear)
            there = np.unique(grey[clear])
            raise ValueError(f"{name} ({KINDS[kind]} PNG): {int(clear.sum())} of its {clear.size} pixels are not "
                             f"opaque (alpha {int(alpha[clear].min())} to {int(alpha[clear].max())}), within rows "
                             f"{int(ys.min())} to {int(ys.max())} and columns {int(xs.min())} to {int(xs.max())}; "
                             f"their grey is {int(there.min())} to {int(there.max())}, and "
                             f"{int((grey[clear] >= threshold).sum())} of them are at least params.threshold "
                             f"{threshold}. What a pixel that is not there marks is not in the file: give "
                             "params.transparent 'background' to read the file as it shows on black, each grey "
                             "weighted by its alpha (grey x alpha / 255, rounded), so that a transparent pixel "
                             "is 0")
        grey = ((grey.astype(np.uint16) * alpha + 127) // 255).astype(np.uint8)
    return np.ascontiguousarray(grey)


def _png_sizes(io: IO, urls: list[str]) -> list[Size]:
    """(height, width) of each PNG of `urls`, from the first bytes of each member. Members that lie close
    together in the zip are read in one piece: PNG masks are small and stored one after another, so their part
    of the zip is a few requests, where a request per member would be thousands."""
    sizes: dict[str, Size] = {}
    for container in dict.fromkeys(_split(u)[0] for u in urls):
        try:
            f = io.open(container)
        except NeedsFetch:              # a server without Range
            f = open(io.fetch(container), "rb")
        with f:
            members = {i.filename: i for i in ZipFile(f).infolist()}
            infos = sorted((members[_split(u)[1]] for u in urls if _split(u)[0] == container),
                           key=lambda i: i.header_offset)
            span = {i.filename: i.header_offset + 30 + len(i.filename.encode()) + SLACK + min(i.compress_size, PEEK)
                    for i in infos}
            k = 0
            while k < len(infos):
                start, end, j = infos[k].header_offset, span[infos[k].filename], k + 1
                while j < len(infos) and infos[j].header_offset - end < GAP and span[infos[j].filename] - start < RUN:
                    end, j = max(end, span[infos[j].filename]), j + 1
                f.seek(start)
                run = f.read(end - start)
                for info in infos[k:j]:
                    name = f"{container}::{info.filename}"
                    at = info.header_offset - start
                    if run[at:at + 4] != b"PK\x03\x04" or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
                        raise ValueError(f"{name}: no local header of a stored or deflated member where the "
                                         "zip's directory says it is")
                    at += 30 + sum(struct.unpack("<2H", run[at + 26:at + 30]))
                    head = run[at:at + min(info.compress_size, PEEK)]
                    if info.compress_type == ZIP_DEFLATED:
                        head = zlib.decompressobj(-15).decompress(head, IHDR_END)
                    sizes[name] = _ihdr(head[:IHDR_END], name)[:2]
                k = j
    return [sizes[u] for u in urls]


def _measured(io: IO, pngs: list[str]) -> str:
    """What the PNGs offer `canvas`: their sizes, counted, and the smallest canvas that holds them all."""
    sizes = _png_sizes(io, pngs)
    H, W = max(s[0] for s in sizes), max(s[1] for s in sizes)
    counted = Counter(sizes).most_common()
    first = {s: next(_split(u)[1] for u, size in zip(pngs, sizes) if size == s) for s, _ in counted}
    fill = 1 - sum(h * w for h, w in sizes) / (len(sizes) * H * W)
    return (f"the {len(pngs)} PNGs, each of which must have its picture's size, are of {len(counted)} sizes "
            f"(height x width): {'; '.join(f'{n} of {h}x{w} (the first {first[(h, w)]!r})' for (h, w), n in counted[:12])}"
            f"{'; ...' if len(counted) > 12 else ''}. The smallest canvas that holds them all is params.canvas "
            f"[{H}, {W}], of which {fill:.0%} would be fill; give it to the raw and to each of its labels")


class _Planes:
    """One file per z plane on a canvas. Subclasses build a plane; the last one built is kept, so the channels
    and the patches of one picture cost one decoding."""
    access = "plane"            # one file per z plane: any y/x region costs fetching and decoding that file whole
    voxel_size_nm = None        # JFIF density and pHYs are print resolutions, not the specimen's pixel size
    dtype = np.dtype(np.uint8)
    axes: str
    shape: tuple[int, ...]

    def __init__(self, io: IO, pictures: list[str], canvas: Size):
        self._io, self._pictures, self._canvas = io, pictures, canvas
        self.shape = (len(pictures), *((3,) if "c" in self.axes else ()), *canvas)
        self._last: tuple[int, np.ndarray] | None = None

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _put(self, k: int, image: np.ndarray) -> np.ndarray:
        """Plane k: `image`, (..., h, w), in the centre of the canvas and 0 around it."""
        (H, W), (h, w) = self._canvas, image.shape[-2:]
        if h > H or w > W:
            raise ValueError(f"{self._pictures[k]} is {h}x{w} (height x width), larger than params.canvas "
                             f"{H}x{W}; nothing is cropped, so give a canvas that holds the largest picture of "
                             "the array, on the raw and on its labels (leave params.canvas out of an array of "
                             "masks and open measures them and names it)")
        y, x = (H - h) // 2, (W - w) // 2
        plane = np.zeros((*image.shape[:-2], H, W), self.dtype)
        plane[..., y:y + h, x:x + w] = image
        return plane

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = None           # the plane kept is let go before the next is built
            self._last = (k, self._build(k))
        return self._last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise KeyError(f"the region names {sorted(set(region) - set(self.axes))}; the axes are {self.axes}")
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[z])[idx].copy()    # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(self.shape[0])[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.uint8(0), self.shape[1:])[idx].shape), self.dtype)
        return np.stack(planes)


class _Pictures(_Planes):
    """zcyx: picture k, red, green and blue, in the centre of plane k."""
    axes = "zcyx"

    def _build(self, k: int) -> np.ndarray:
        url = self._pictures[k]
        data = _bytes(self._io, url)
        frame = _frame(data, url)
        if frame is None:
            raise ValueError(f"{url}: the JPEG ends before a frame header (SOF)")
        h, w, n = frame
        a = np.asarray(imagecodecs.jpeg_decode(data))
        if a.dtype != self.dtype or a.shape != ((h, w) if n == 1 else (h, w, 3)):
            raise ValueError(f"{url}: decoded as {a.dtype} {a.shape}, but its frame header gives {h}x{w} (height "
                             f"x width) with {n} components of 8 bits")
        return self._put(k, np.broadcast_to(a, (3, h, w)) if n == 1 else np.moveaxis(a, 2, 0))


class _Masks(_Planes):
    """zyx: the PNG of picture k where the picture is on plane k, 1 where its grey is at least `threshold`."""
    axes = "zyx"

    def __init__(self, io: IO, pictures: list[str], pngs: list[str], canvas: Size, threshold: int, tint: int,
                 transparent: str | None):
        super().__init__(io, pictures, canvas)
        self._pngs, self._threshold, self._tint, self._transparent = pngs, threshold, tint, transparent

    def _build(self, k: int) -> np.ndarray:
        url = self._pngs[k]
        grey = _grey(_bytes(self._io, url), url, self._tint, self._threshold, self._transparent)
        h, w = _picture_size(self._io, self._pictures[k])
        if grey.shape != (h, w):
            raise ValueError(f"{url} is {grey.shape[0]}x{grey.shape[1]} (height x width) and its picture "
                             f"{self._pictures[k]} is {h}x{w}; a PNG is put where its picture is, pixel for "
                             "pixel, so it must have the picture's size")
        return self._put(k, grey >= self._threshold)


def _whole(value: object, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _urls(value: object) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(u, str) for u in value)


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    array, pictures, masks, canvas = p.get("array"), p.get("pictures"), p.get("masks"), p.get("canvas")
    threshold, tint, transparent = p.get("threshold", 128), p.get("tint", 0), p.get("transparent")
    if array not in ARRAYS:
        raise ValueError("params.array says which array this is: 'pictures' (the raw: the urls are the JPEG "
                         "pictures, zcyx) or 'masks' (a label: the urls are the PNGs, one per picture, and "
                         f"params.pictures the raw's urls; zyx, 1 and 0); got {array!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2
                                   and all(_whole(v, 1, 1 << 16) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if not _whole(threshold, 1, 255):
        raise ValueError("params.threshold is the grey, 1 to 255, from which a pixel of a mask is 1 (128 unless "
                         f"given); got {threshold!r}")
    if not _whole(tint, 0, 255):
        raise ValueError("params.tint is the largest difference, 0 to 255, between the R, G and B of a colour "
                         f"that is still read as a grey (0 unless given); got {tint!r}")
    if transparent not in (None, "background"):
        raise ValueError("params.transparent is 'background' (a pixel that is not opaque is read as it shows on "
                         f"black) or left out (such a pixel raises); got {transparent!r}")
    for key, value in (("pictures", pictures), ("masks", masks)):
        if value is not None and not _urls(value):
            raise ValueError(f"params.{key} is a list of urls, each '<zip url>::<member name or glob>'; got "
                             f"{value!r}")
    urls = _expand(io, list(src.urls), "the urls")
    if array == "pictures":
        if pictures is not None:
            raise ValueError("params.pictures is given on an array of 'pictures', whose urls are the pictures; "
                             "it belongs to the 'masks' arrays")
        if canvas is None:
            if masks is None:
                raise ValueError("params.canvas is missing: [height, width] of every plane, at least the largest "
                                 f"height and the largest width among the {len(urls)} pictures. Their sizes are "
                                 "in their frame headers, which this snippet does not read at open (a picture "
                                 "is its own part of the zip, so that is a request and up to 1 MiB for each). "
                                 "If the pictures have masks, give their urls as params.masks: open then "
                                 "measures the masks' PNG headers, a few requests, and names the canvas. "
                                 "Otherwise give a canvas; a picture larger than it raises when it is read, "
                                 f"with its size. {_folders(io, urls)}")
            pngs = _paired(io, _expand(io, masks, "params.masks"), urls)
            raise ValueError(f"params.canvas is missing: {_measured(io, pngs)}")
        return _Pictures(io, urls, (canvas[0], canvas[1]))
    if masks is not None:
        raise ValueError("params.masks is given on an array of 'masks', whose urls are the masks; it belongs to "
                         "the 'pictures' array, where it serves to measure the canvas")
    if pictures is None:
        raise ValueError("params.pictures is missing: the urls of the pictures the PNGs belong to, as the raw "
                         "has them, such as ['<zip url>::<folder>/images/*.jpg']; plane k is then the PNG of "
                         f"picture k, found by its stem. {_folders(io, urls)}")
    of = _expand(io, pictures, "params.pictures")
    pngs = _paired(io, urls, of)
    if canvas is None:
        raise ValueError(f"params.canvas is missing: {_measured(io, pngs)}")
    return _Masks(io, of, pngs, (canvas[0], canvas[1]), threshold, tint, transparent)
