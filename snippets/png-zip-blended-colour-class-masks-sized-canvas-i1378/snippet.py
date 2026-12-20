"""Colour-coded class masks whose edges are smoothed, one 8 bit RGB or RGBA PNG per picture, members of a zip: the
class ids of each mask as one z plane (`zyx`, uint8), on the planes on which
`png-tiff-jpeg-zip-mask-sized-canvas-i1181` reads the pictures.

A mask paints each class in one colour (`params.colours`, read as ids 1, 2, ... in the order given) and what
belongs to no class in another (`params.background`, read as 0). Where two classes meet the file holds blends:
colours that are none of the listed ones. A pixel is read as **the listed colour nearest to its own** (Euclidean
distance over R, G, B; of several equally near, the one with the lowest id). That is this snippet's reading, not
something the files state, so it is bounded and counted:

- a pixel farther than `params.far` (240) from every listed colour raises: black, or a pure hue that is not listed;
- a pixel that is not a listed colour and has no pixel of a listed colour within `params.reach` (8) rows and
  columns raises: a region of an unlisted colour is no smoothed edge;
- a mask of which more than `params.max_blended` (0.5) is not a listed colour raises;
- alpha that is not 255 on every pixel raises;
- the array's `blended` holds, for every plane decoded so far, how many of its mask's pixels were not a listed
  colour, how many of them were equally near two, and the largest distance.

The pictures are chosen and placed exactly as i1181 does: `glob` chooses the pictures, `masks: [old, new]` names
each picture's mask, the masks' headers give the sizes at open, `canvas`, `skip_larger`, `skip_fitting`, `unpaired`
and `count` select and check them, the planes follow the pictures' names with digit runs as numbers, and a mask
sits in the centre of its plane, at row (height - h) // 2 and column (width - w) // 2, with 0 around it. A mask is
checked against its picture's PNG header when it is read, and one of another size raises naming both files.
"""
import re
from collections import Counter
from collections.abc import Iterator
from fnmatch import fnmatchcase
from typing import BinaryIO, NamedTuple
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 29               # a PNG's signature (8 bytes) and its IHDR chunk up to the interlace byte
PNG_COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
HEAD = 4096                 # bytes of a member read for its header
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
GAP = 1 << 20               # members closer together than io's 1 MiB blocks are read in one request ...
RUN = 64 << 20              # ... of at most this many bytes
LISTED = 20                 # files an error lists
FOLDERS = 30                # folders an error lists
SHOWN = 8                   # colours an error lists
FULL = 255                  # an opaque alpha
MAX_CLASSES = 255           # ids 1..255 in uint8
FAR = 240                   # params.far when absent: below 255, where a corner of the colour cube lies from the next
REACH = 8                   # params.reach when absent
MAX_BLENDED = 0.5           # params.max_blended when absent
DIAGONAL = 442              # no two colours are farther apart (441.67)
BLOCK = 1 << 14             # distinct colours classified at a time

Size = tuple[int, int]      # (height, width)


class _NotRead(ValueError):
    """A file that is not a mask this snippet reads; the message says what the file is."""


class _Held:
    """A zip's file with one run of its bytes held in memory, for zipfile to read through. `io` serves every read
    of a file it reads by range from 1 MiB blocks, so the many small reads that zipfile makes of a member are
    answered from one read of the run they lie in; a read outside the run goes to the file. A file on disk (a
    zip in the raw cache, one fetched whole) is read as it is and holds nothing."""

    def __init__(self, f: BinaryIO):
        self._f, self._start, self._run = f, 0, b""
        try:
            f.fileno()
            self._on_disk = True
        except OSError:         # io's range file has no descriptor
            self._on_disk = False

    def hold(self, start: int, end: int) -> None:
        if not self._on_disk:
            self._f.seek(start)
            self._start, self._run = start, self._f.read(end - start)      # short at the end of the zip

    def drop(self) -> None:
        self._run = b""

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._f.tell()

    def seek(self, pos: int, whence: int = 0) -> int:
        return self._f.seek(pos, whence)

    def read(self, n: int = -1) -> bytes:
        k = self._f.tell() - self._start
        if 0 <= k and 0 <= n and k + n <= len(self._run):
            self._f.seek(n, 1)
            return self._run[k:k + n]
        return self._f.read(n)


class _Zip:
    """The zip at `url` and the file it is read through: by range when it can be (a plain URL, a stored member of
    an outer zip; `io` reads a zip that is in the raw cache in place) and fetched whole when it cannot (a deflated
    member of an outer zip, a server without Range)."""

    def __init__(self, url: str, io: IO):
        self.url = url
        try:                    # a server that ignores Range says so at the first read, of the zip's directory
            self.file = _Held(io.open(url))
            self.zip = ZipFile(self.file)       # zipfile needs seek, tell and read of its file, no more
        except NeedsFetch:
            self.file = _Held(open(io.fetch(url), "rb"))
            self.zip = ZipFile(self.file)

    def span(self, info: ZipInfo, data: int) -> tuple[int, int]:
        """The bytes of the zip that hold `info`'s local header and the first `data` bytes of its data."""
        return info.header_offset, info.header_offset + 30 + len(info.filename.encode()) + SLACK + data

    def runs(self, infos: list[ZipInfo], data: int) -> Iterator[ZipInfo]:
        """`infos` in the order they lie in the zip, each given while the bytes that hold its local header and the
        first `data` bytes of its data are held. Read by range, members that lie close together are read in one
        piece: a request for a long run is cheaper than one per member, and small members stored one after another
        (the masks of a folder) cost their part of the zip either way."""
        order = sorted(infos, key=lambda i: i.header_offset)
        spans = [self.span(i, min(data, i.compress_size)) for i in order]
        k = 0
        try:
            while k < len(order):
                start, end = spans[k]
                j = k + 1
                while j < len(order) and spans[j][0] - end < GAP and spans[j][1] - start <= RUN:
                    end, j = max(end, spans[j][1]), j + 1
                self.file.hold(start, end)
                yield from order[k:j]
                k = j
        finally:
            self.file.drop()

    def head(self, info: ZipInfo) -> bytes:
        """The first HEAD bytes of a member: zipfile inflates no more than it is asked for."""
        self.file.hold(*self.span(info, min(HEAD, info.compress_size)))
        try:
            with self.zip.open(info) as member:
                return member.read(HEAD)
        finally:
            self.file.drop()

    def read(self, info: ZipInfo) -> bytes:
        """A member whole: its bytes in the zip in one read, inflated, its length and CRC checked by zipfile."""
        self.file.hold(*self.span(info, info.compress_size))
        try:
            return self.zip.read(info)
        finally:
            self.file.drop()


class Plane(NamedTuple):
    """One z plane: a picture, its mask, and the height and width the mask's header states."""
    archive: _Zip
    picture: ZipInfo
    mask: ZipInfo
    h: int
    w: int

    def name(self, of_mask: bool) -> str:
        return f"{self.archive.url}::{(self.mask if of_mask else self.picture).filename}"


def _rgb(colour: np.ndarray | list[int] | tuple[int, ...]) -> str:
    return "[" + ", ".join(str(int(v)) for v in colour) + "]"


def _png_size(head: bytes) -> tuple[int, int, int, int]:
    """(height, width, bits a sample, colour type) from the start of a PNG."""
    if not head.startswith(PNG_MAGIC):
        raise _NotRead(f"is not a PNG: its first bytes are {head[:8]!r}")
    if len(head) < PNG_HEAD or head[12:16] != b"IHDR":
        raise _NotRead("is a PNG without an IHDR chunk")
    return int.from_bytes(head[20:24], "big"), int.from_bytes(head[16:20], "big"), head[24], head[25]


def _mask_header(head: bytes) -> Size:
    """(height, width) of a mask: a PNG of RGB or RGB with alpha, 8 bits a sample."""
    height, width, bits, colour = _png_size(head)
    if colour not in (2, 6) or bits != 8 or not height or not width:
        raise _NotRead(f"is a PNG of {PNG_COLOURS.get(colour, f'colour type {colour}')}, {bits} bits a sample, "
                       f"{height}x{width} (height x width); this snippet reads class masks stored as RGB or RGB "
                       "with alpha, 8 bits a sample: no palette, no grey, no 16 bit")
    return height, width


def _unreadable(info: ZipInfo) -> str | None:
    """Why a member cannot be taken out of its zip, if it cannot."""
    if info.flag_bits & 1:
        return "is encrypted"
    if info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
        return f"is compressed by zip method {info.compress_type}; this snippet reads stored and deflated members"
    return None


def _measure(z: _Zip, infos: list[ZipInfo]) -> tuple[dict[str, Size], dict[str, str]]:
    """By member name, the (height, width) that each mask's header states; and what each member is that is no
    mask this snippet reads."""
    stated: dict[str, Size] = {}
    refused: dict[str, str] = {}
    readable = []
    for info in infos:
        if why := _unreadable(info):
            refused[info.filename] = why
        else:
            readable.append(info)
    for info in z.runs(readable, HEAD):
        with z.zip.open(info) as member:    # zipfile reads the local header and inflates no more than it is asked
            head = member.read(HEAD)
        try:
            stated[info.filename] = _mask_header(head)
        except _NotRead as e:
            refused[info.filename] = str(e)
    return stated, refused


def _samples(plane: Plane) -> np.ndarray:
    """The plane's mask decoded whole: (height, width, 3) uint8, its R, G and B. Alpha that is not 255 on every
    pixel raises; so does a mask that is not of its picture's height and width, by the picture's PNG header."""
    info, name = plane.mask, plane.name(True)
    if why := _unreadable(info):
        raise ValueError(f"{name} {why}")
    data = plane.archive.read(info)
    try:
        _mask_header(data)
    except _NotRead as e:
        raise ValueError(f"{name} {e}") from e
    try:                        # a PNG that names a transparent colour (tRNS) is decoded with an alpha sample
        img = np.asarray(imagecodecs.png_decode(data))
    except MemoryError:
        raise
    except Exception as e:      # whatever the decoder raises for a file that is cut short or damaged
        raise ValueError(f"{name}: a PNG by its first bytes and its header, but it cannot be decoded: "
                         f"{type(e).__name__}: {e}") from e
    if img.dtype != np.uint8 or img.ndim != 3 or img.shape[2] not in (3, 4):
        raise ValueError(f"{name}: a PNG decoded as {img.dtype} {img.shape}; this snippet reads 8 bit samples, 3 "
                         "or 4 a pixel")
    if img.shape[:2] != (plane.h, plane.w):
        raise ValueError(f"{name}: decoded as {img.shape[0]}x{img.shape[1]} (height x width), but its header gave "
                         f"{plane.h}x{plane.w} at open")
    if why := _unreadable(plane.picture):
        raise ValueError(f"{plane.name(False)} {why}")
    try:
        h, w, _, _ = _png_size(plane.archive.head(plane.picture))
    except _NotRead as e:
        raise ValueError(f"{plane.name(False)} {e}. This snippet checks a mask against the height and width in "
                         "its picture's PNG header; a picture that is no PNG is not one it places a mask on") from e
    if (h, w) != (plane.h, plane.w):
        raise ValueError(f"{name} is {plane.h}x{plane.w} (height x width), but its picture "
                         f"{plane.picture.filename} is {h}x{w}: the two are not on one grid, and no plane of this "
                         "snippet holds such a pair. Leave the picture out with a params.glob that does not "
                         "match it")
    if img.shape[2] == 4:
        alpha = img[:, :, 3]
        clear = alpha != FULL
        if clear.any():
            raise ValueError(f"{name}: {int(clear.sum())} of its {alpha.size} pixels ({clear.mean():.2%}) are not "
                             f"opaque: its alpha is {int(alpha.min())}..{int(alpha.max())} "
                             f"({int((alpha == 0).sum())} pixels are 0). This snippet reads a mask with alpha only "
                             "where it is 255 on every pixel: the file does not say what a transparent pixel is "
                             "(background, or not annotated)")
    return img[:, :, :3]


def _counted(packed: np.ndarray, most: int = SHOWN) -> str:
    """The colours of some pixels (r << 16 | g << 8 | b) with their pixel counts, the most frequent first."""
    keys, counts = np.unique(packed, return_counts=True)
    order = np.lexsort((keys, -counts))
    named = ", ".join(f"{_rgb(((int(keys[k]) >> 16) & 255, (int(keys[k]) >> 8) & 255, int(keys[k]) & 255))} "
                      f"({int(counts[k])} px)" for k in order[:most])
    return named + (f", ... ({len(keys)} colours)" if len(keys) > most else "")


def _pack(rgb: np.ndarray) -> np.ndarray:
    """(h, w, 3) uint8 samples as one 24-bit number per pixel."""
    packed = rgb[..., 0].astype(np.uint32) << 16
    packed |= rgb[..., 1].astype(np.uint32) << 8
    packed |= rgb[..., 2]
    return packed


def _within(pure: np.ndarray, reach: int) -> np.ndarray:
    """Where a pixel of `pure` lies within `reach` rows and columns: the number of them in the square of side
    2 * reach + 1 about each pixel, cut at the mask's edge, is not 0."""
    h, w = pure.shape
    total = np.zeros((h + 1, w + 1), np.int64)
    total[1:, 1:] = pure.cumsum(axis=0).cumsum(axis=1)
    top, bottom = np.clip(np.arange(h) - reach, 0, h), np.clip(np.arange(h) + reach + 1, 0, h)
    left, right = np.clip(np.arange(w) - reach, 0, w), np.clip(np.arange(w) + reach + 1, 0, w)
    return (total[np.ix_(bottom, right)] - total[np.ix_(top, right)]
            - total[np.ix_(bottom, left)] + total[np.ix_(top, left)]) > 0


def _where(found: np.ndarray) -> str:
    """The rows and columns in which the pixels of a mask lie, for an error."""
    ys, xs = np.nonzero(found)
    return f"rows {int(ys.min())}..{int(ys.max())}, columns {int(xs.min())}..{int(xs.max())} of the mask"


class _Classes:
    """One mask per z plane as class ids, each in the centre of a canvas of 0. A mask is decoded when a region
    that meets it is read; the last one decoded is kept, so the patches of one plane cost one decoding."""
    axes = "zyx"
    dtype = np.dtype("uint8")
    access = "plane"            # one file per z plane: a y/x region that meets the file costs decoding it whole
    voxel_size_nm = None        # the files of one array need not share a pixel size

    def __init__(self, planes: list[Plane], canvas: Size, table: list[list[int]], ids: list[int], far: float,
                 reach: int, max_blended: float):
        self._planes, self._canvas = planes, canvas
        self._table, self._ids = np.array(table, np.int64), np.array(ids, np.uint8)     # in id order: ties go low
        self._far, self._reach, self._max_blended = far, reach, max_blended
        self.shape = (len(planes), *canvas)
        self._last: tuple[int, np.ndarray] | None = None
        # by z, for every plane decoded so far: what of its mask was not a listed colour (plain data)
        self.blended: dict[int, dict[str, object]] = {}

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise KeyError(f"the region names {sorted(set(region) - set(self.axes))}; the axes are {self.axes}")
        z, y, x = (region.get(axis, slice(None)) for axis in self.axes)
        if not isinstance(z, slice):
            return self._plane(range(len(self._planes))[z], y, x)       # IndexError when out of range, like numpy
        planes = [self._plane(k, y, x) for k in range(len(self._planes))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.uint8(0), self.shape[1:])[y, x].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """The region (y, x) of plane k: mask k's class ids where the region meets them, 0 elsewhere."""
        (H, W), plane = self._canvas, self._planes[k]
        top, left = (H - plane.h) // 2, (W - plane.w) // 2
        ys, xs = np.arange(H)[y], np.arange(W)[x]       # the rows and columns asked for
        rows, cols = np.atleast_1d(ys), np.atleast_1d(xs)
        on_y, on_x = (rows >= top) & (rows < top + plane.h), (cols >= left) & (cols < left + plane.w)
        out = np.zeros((len(rows), len(cols)), self.dtype)
        if on_y.any() and on_x.any():
            out[np.ix_(on_y, on_x)] = self._file(k)[np.ix_(rows[on_y] - top, cols[on_x] - left)]
        return out[tuple(0 if np.ndim(asked) == 0 else slice(None) for asked in (ys, xs))]

    def _file(self, k: int) -> np.ndarray:
        """Mask k as class ids, (h, w)."""
        if self._last is None or self._last[0] != k:
            self._last = None                   # the mask kept is let go before the next is decoded
            self._last = (k, self._classes(k))
        return self._last[1]

    def _classes(self, k: int) -> np.ndarray:
        """The class ids of mask k: each pixel the id of the listed colour nearest to its own, the lowest id of
        several equally near. Raises where that would be a guess: a colour far from every listed one, a pixel of
        an unlisted colour away from every pixel of a listed one, a mask that is mostly unlisted colours."""
        plane = self._planes[k]
        name = plane.name(True)
        packed = _pack(_samples(plane))
        shape = packed.shape
        keys, inverse = np.unique(packed.ravel(), return_inverse=True)
        inverse = inverse.reshape(-1)
        nearest = np.empty(len(keys), np.intp)          # per distinct colour: the row of the table nearest to it,
        gap = np.empty(len(keys), np.int64)             # the square of its distance from it,
        tied = np.empty(len(keys), bool)                # and whether another row is as near
        for start in range(0, len(keys), BLOCK):
            part = keys[start:start + BLOCK].astype(np.int64)
            rgb = np.stack([(part >> 16) & 255, (part >> 8) & 255, part & 255], axis=1)
            d2 = ((rgb[:, None, :] - self._table[None, :, :]) ** 2).sum(axis=2)
            nearest[start:start + BLOCK] = d2.argmin(axis=1)       # the first of equals: the lowest id
            gap[start:start + BLOCK] = d2.min(axis=1)
            tied[start:start + BLOCK] = (d2 == d2.min(axis=1, keepdims=True)).sum(axis=1) > 1
        listed = ", ".join(f"{_rgb(c)} = {int(i)}" for c, i in zip(self._table, self._ids))
        blend = (gap > 0)[inverse].reshape(shape)       # the pixels that are not a listed colour
        n, total = int(blend.sum()), blend.size
        farthest = float(np.sqrt(gap.max()))
        if farthest > self._far:
            far = (gap > self._far ** 2)[inverse].reshape(shape)
            raise ValueError(f"{name}: {int(far.sum())} of its {total} pixels are farther than params.far "
                             f"{self._far:g} from every listed colour ({listed}), up to {farthest:.1f}: "
                             f"{_counted(packed[far])}; in {_where(far)}. This snippet reads a pixel that is not a "
                             "listed colour as the nearest listed one, which reads the smoothed edge between two "
                             "classes; a colour that far from all of them is not such an edge. A colour that is a "
                             "class is appended to params.colours (its id is its position, from 1), the colour "
                             "of pixels that belong to no class is params.background")
        if n:
            alone = blend & ~_within(~blend, self._reach)
            if alone.any():
                raise ValueError(f"{name}: {int(alone.sum())} of its {total} pixels are not a listed colour "
                                 f"({listed}) and have no pixel of a listed colour within params.reach "
                                 f"{self._reach} rows and columns: {_counted(packed[alone])}; in {_where(alone)}. "
                                 "The smoothed edge between two classes lies beside pixels of their colours; a "
                                 "region of another colour is not such an edge, and reading it as the nearest "
                                 "listed colour would be a guess. A colour that is a class is appended to "
                                 "params.colours, the colour of pixels that belong to no class is "
                                 "params.background")
        if n > self._max_blended * total:
            raise ValueError(f"{name}: {n} of its {total} pixels ({n / total:.1%}) are not a listed colour "
                             f"({listed}), more than params.max_blended {self._max_blended:g} of the mask: "
                             f"{_counted(packed[blend])}. This does not look like a mask that paints each class "
                             "in one colour and is smoothed at the edges only")
        self.blended[k] = {"member": plane.mask.filename, "pixels": total, "blended": n,
                           "tied": int((tied & (gap > 0))[inverse].sum()), "farthest": round(farthest, 1)}
        return self._ids[nearest][inverse].reshape(shape)


def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _colour(value: object) -> bool:
    return isinstance(value, list) and len(value) == 3 and all(type(v) is int and 0 <= v <= FULL for v in value)


def _natural(name: str) -> tuple[list[list[tuple[int, int, str]]], str]:
    """Sort key of a member name: folder by folder, digit runs comparing as numbers (9.png before 10.png) and
    before any other text; names that differ only in how a number is written keep the order of their strings."""
    return [[(0, int(t), "") if "0" <= t[0] <= "9" else (1, 0, t) for t in re.split(r"([0-9]+)", part) if t]
            for part in name.split("/")], name


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob, for an error message: its folders with the number of files of each extension (as
    written: a pattern is matched with the case of its letters) and a first file. Where there are more than
    FOLDERS folders, their names are written `*` from the deepest level up until the list is that short; the last
    level of the deepest folders keeps its name, as it is what tells pictures from masks."""
    names = sorted(n for n in z.namelist() if not n.endswith("/"))
    depth = max((n.count("/") for n in names), default=0)
    found: dict[tuple[str, ...], tuple[Counter, set[str], str]] = {}
    for wild in range(depth, -1, -1):       # the folder levels from `wild` on are written *
        found = {}
        for n in names:
            *folder, file = n.split("/")
            key = tuple(part if level < wild or level == depth - 1 else "*" for level, part in enumerate(folder))
            exts, folders, _ = found.setdefault(key, (Counter(), set(), n))
            exts["." + file.rpartition(".")[2] if "." in file.strip(".") else "(no extension)"] += 1
            folders.add("/".join(folder))
        if len(found) <= FOLDERS:
            break
    lines = []
    # macOS sidecar folders last: their files have the pictures' names and are not pictures
    for key, (exts, folders, first) in sorted(found.items(), key=lambda kv: (kv[0][:1] == ("__MACOSX",), kv[0])):
        files = ", ".join(f"{n} {ext}" for ext, n in exts.most_common(8))
        lines.append(f"{'/'.join(key) + '/' if key else '(top level)'} ({files}"
                     f"{f' in {len(folders)} folders' * (len(folders) > 1)}; e.g. {first})")
    return "; ".join(lines[:FOLDERS]) + (f"; ... ({len(lines)} folders)" if len(lines) > FOLDERS else "")


def _fill_share(planes: list[Plane], canvas: Size) -> str:
    """The share of an array's pixels that would be fill, were `planes` its planes on `canvas`."""
    return f"{1 - sum(p.h * p.w for p in planes) / (len(planes) * canvas[0] * canvas[1]):.0%}"


def _sizes(planes: list[Plane]) -> str:
    """What the pairs offer a canvas: their sizes with the number of pairs of each and a first picture, and the
    smallest canvas that holds them all with its share of fill."""
    sizes = Counter((p.h, p.w) for p in planes)
    first = {}
    for p in planes:
        first.setdefault((p.h, p.w), p.picture.filename)
    listed = ", ".join(f"[{h}, {w}] {n} (e.g. {first[h, w]})" for (h, w), n in sorted(sizes.items())[:LISTED])
    H, W = max(p.h for p in planes), max(p.w for p in planes)
    return (f"the {len(planes)} pictures with a mask have, by their masks' headers, {len(sizes)} [height, width]: "
            f"{listed}" + (", ..." if len(sizes) > LISTED else "")
            + f"; heights {min(p.h for p in planes)}..{H}, widths {min(p.w for p in planes)}..{W}. The smallest "
            f"canvas that holds them all is canvas: [{H}, {W}], of which {_fill_share(planes, (H, W))} would be "
            "fill")


CLASSES = ("An array whose planes are mostly fill gives crops without a picture: where the share of fill is high, "
           "bind one array per size, or group of sizes, instead: canvas: [H, W], skip_larger: true for the pictures "
           "that fit [H, W]; canvas: [H2, W2], skip_fitting: [H, W] for the larger ones, with skip_larger: true "
           "too where a still larger class follows. Each picture is then in exactly one array. Give the label the "
           "canvas, skip_larger, skip_fitting and count of its raw")


def _offer(plane: Plane) -> str:
    """What a binding without params.colours is told: the colours of the first mask, which is decoded for it."""
    packed = _pack(_samples(plane))
    return (f"The mask of the first picture, {plane.name(True)}, holds {len(np.unique(packed))} colours, the most "
            f"frequent: {_counted(packed)}. The colours that fill regions are the classes and the background; the "
            "many colours of a few pixels each are the smoothed edges between them, which are read as the nearest "
            "listed colour and are not listed")


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, masks, canvas = p.get("glob"), p.get("masks"), p.get("canvas")
    count, unpaired = p.get("count"), p.get("unpaired")
    skip_larger, skip_fitting = p.get("skip_larger", False), p.get("skip_fitting")
    colours, background = p.get("colours"), p.get("background")
    far, reach, max_blended = p.get("far", FAR), p.get("reach", REACH), p.get("max_blended", MAX_BLENDED)
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'set/image/*.png', got {glob!r}")
    if masks is not None and not (isinstance(masks, list) and len(masks) == 2
                                  and all(isinstance(m, str) for m in masks) and masks[0] and masks[0] != masks[1]):
        raise ValueError("params.masks must be [old, new], two different pieces of text, the first not empty: a "
                         "picture's mask is the member whose name is the picture's with `old` replaced by `new`, "
                         f"e.g. ['/Images/', '/Labels/']; got {masks!r}")
    if canvas is not None and not _size(canvas):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if _size(skip_fitting):
        skip_fitting = [skip_fitting]
    if skip_fitting is not None and not (isinstance(skip_fitting, list) and skip_fitting
                                         and all(_size(s) for s in skip_fitting)):
        raise ValueError("params.skip_fitting must be [height, width], two positive whole numbers, or a list of "
                         f"such sizes [[height, width], ...], got {p.get('skip_fitting')!r}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if not isinstance(skip_larger, bool):
        raise ValueError(f"params.skip_larger must be true or false, got {skip_larger!r}")
    if unpaired is not None and unpaired != "skip":
        raise ValueError(f"params.unpaired is 'skip' or absent, got {unpaired!r}: without it a picture that has "
                         "no mask makes open fail, with 'skip' it is left out of the array")
    if colours is not None and not (isinstance(colours, list) and 1 <= len(colours) <= MAX_CLASSES
                                    and all(_colour(c) for c in colours)):
        raise ValueError(f"params.colours must be a list of 1 to {MAX_CLASSES} colours [r, g, b] (whole numbers 0 "
                         f"to 255), the colour of class id 1 first, got {colours!r}")
    if background is not None and not _colour(background):
        raise ValueError(f"params.background must be one colour [r, g, b] (whole numbers 0 to 255), got "
                         f"{background!r}")
    table = ([] if background is None else [background]) + (colours or [])
    twice = [c for c, n in Counter(tuple(c) for c in table).items() if n > 1]
    if twice:
        raise ValueError(f"params.colours and params.background name {', '.join(_rgb(c) for c in twice)} more than "
                         "once: a colour is one class, or the background")
    if not _number(far) or not 0 <= far <= DIAGONAL:
        raise ValueError(f"params.far must be a number from 0 to {DIAGONAL}: the distance over R, G, B beyond "
                         f"which a pixel is not read as its nearest listed colour and raises ({FAR} when absent; 0 "
                         f"lets only the listed colours pass); got {far!r}")
    if not isinstance(reach, int) or isinstance(reach, bool) or reach < 1:
        raise ValueError(f"params.reach must be a positive whole number of pixels ({REACH} when absent): a pixel "
                         "that is not a listed colour must have one of a listed colour within that many rows and "
                         f"columns; got {reach!r}")
    if not _number(max_blended) or not 0 <= max_blended <= 1:
        raise ValueError(f"params.max_blended must be a share from 0 to 1 ({MAX_BLENDED:g} when absent): the "
                         f"part of one mask's pixels that may be other than a listed colour; got {max_blended!r}")
    if not src.urls:
        raise ValueError("no urls: each url names a zip that holds the pictures and their masks, and params.glob "
                         "the pictures inside it")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the pictures (at most one '::'); the pattern "
                             "for the pictures inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")

    found: list[Plane] = []
    matched, alone = 0, []      # the pictures the glob chooses, and those of them without a mask
    for url in urls:
        z = _Zip(url, io)
        if glob is None:
            raise ValueError("params.glob is required: the member name pattern of the PICTURES (not of the masks), "
                             "the glob of the raw this label pairs with, such as 'set/Images/[0-9]*.png' (the "
                             "letters of a pattern match in their own case only; `*` also crosses `/`); "
                             f"{url} has {_folders(z.zip)}")
        # a name the directory lists twice is read as zipfile reads it, from its last entry
        members = {i.filename: i for i in z.zip.infolist() if not i.is_dir()}
        pictures = sorted((n for n in members if fnmatchcase(n, glob)), key=_natural)
        if not pictures:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; the zip has {_folders(z.zip)}")
        if masks is None:
            raise ValueError("params.masks is required: [old, new], two pieces of text. A picture's mask is the "
                             "member whose name is the picture's with `old` replaced by `new`, e.g. ['/Images/', "
                             f"'/Labels/']. params.glob chooses {len(pictures)} files of {url}, the first "
                             f"{pictures[0]}; the zip has {_folders(z.zip)}")
        old, new = masks
        odd = [n for n in pictures if n.count(old) != 1]
        if odd:
            raise ValueError(f"params.masks {masks!r}: {old!r} must occur exactly once in a picture's member name, "
                             f"and occurs {odd[0].count(old)} times in {odd[0]}"
                             + (f" (and not once in {len(odd) - 1} more)" if len(odd) > 1 else ""))
        pairs = [(n, n.replace(old, new)) for n in pictures]
        matched += len(pairs)
        alone += [f"{n} (no member {m})" for n, m in pairs if m not in members]
        pairs = [(n, m) for n, m in pairs if m in members]
        stated, refused = _measure(z, [members[m] for _, m in pairs])
        if refused:
            listed = "; ".join(f"{n} {why}" for n, why in list(refused.items())[:LISTED])
            raise ValueError(f"of the {len(pairs)} masks of {url} that params.glob and params.masks choose, "
                             f"{len(refused)} are not masks this snippet reads: {listed}"
                             + (f"; ... ({len(refused)} in all)" if len(refused) > LISTED else "")
                             + ". Choose a params.glob that does not match their pictures (a macOS sidecar "
                             "._<name> is avoided by a pattern for the first character, Images/[0-9]*.png)")
        found += [Plane(z, members[n], members[m], *stated[m]) for n, m in pairs]

    if not found:
        raise ValueError(f"none of the {matched} files that params.glob chooses has a mask by params.masks "
                         f"{masks!r}: {'; '.join(alone[:LISTED])}" + ("; ..." if len(alone) > LISTED else ""))
    if alone and unpaired != "skip":
        raise ValueError(f"{len(alone)} of the {matched} files that params.glob chooses have no mask by "
                         f"params.masks {masks!r}: {'; '.join(alone[:LISTED])}"
                         + ("; ..." if len(alone) > LISTED else "")
                         + ". Choose a params.glob that does not match them, or give unpaired: skip, which leaves "
                         "a picture without a mask out of the array (as it does in the raw's)")
    rest = found
    left = f"; {len(alone)} of the {matched} files have no mask and are left out (unpaired: skip)" if alone else ""
    if skip_fitting is not None:
        rest = [i for i in found if not any(i.h <= s[0] and i.w <= s[1] for s in skip_fitting)]
        fitting = " or ".join(f"{s[0]}x{s[1]}" for s in skip_fitting)
        left += f"; {len(found) - len(rest)} of the {len(found)} fit params.skip_fitting {fitting} and are left out"
        if not rest:
            raise ValueError(f"no picture is left: all fit params.skip_fitting {fitting}; {_sizes(found)}")
    if canvas is None:
        raise ValueError(f"params.canvas is required: [height, width] of every plane, the canvas of the raw this "
                         f"label pairs with; {_sizes(rest)}{left}. Pictures larger than the canvas raise, or are "
                         f"left out with skip_larger: true. {CLASSES}")
    H, W = canvas
    larger = [i for i in rest if i.h > H or i.w > W]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of the pictures are larger than params.canvas {H}x{W}, e.g. "
                         f"{larger[0].name(False)} ({larger[0].h}x{larger[0].w}); {_sizes(rest)}{left}. Nothing is "
                         "cropped: give a canvas that holds them, or skip_larger: true to leave them out of the "
                         f"array. {CLASSES}")
    chosen = [i for i in rest if i.h <= H and i.w <= W]
    if not chosen:
        raise ValueError(f"no picture is left: all {len(larger)} are larger than params.canvas {H}x{W}; "
                         f"{_sizes(rest)}{left}")
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but the urls, params.glob, params.masks and the size params "
                         f"choose {len(chosen)} pictures (of {matched} the glob matches{left}; on canvas {H}x{W} "
                         f"{_fill_share(chosen, (H, W))} of the array is fill)")
    if colours is None:
        raise ValueError("params.colours is required: the colours of the classes, a list of [r, g, b] of which the "
                         "first is read as class id 1, the next as 2, and so on; and params.background, the colour "
                         "of the pixels that belong to no class, read as 0 like the plane around a mask (leave it "
                         f"out where every colour is a class). {_offer(chosen[0])}")
    ids = ([] if background is None else [0]) + list(range(1, len(colours) + 1))
    return _Classes(chosen, (H, W), table, ids, float(far), reach, float(max_blended))
