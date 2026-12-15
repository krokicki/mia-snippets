"""Colour pictures of differing height and width, each with a single-channel mask file of the same height and
width, chosen by glob from the members of a zip: one picture per z plane, R, G, B as c (zcyx, `read: images`), and
its mask on the same plane (zyx, `read: masks`).

A picture is an 8-bit RGB or RGBA TIFF (one page) or PNG, told apart by its first bytes and not by its name. The
pictures differ in height and width and an array has one shape, so every plane is `params.canvas` (height, width):
a picture's pixels sit unchanged at the top left of its plane (picture pixel (y, x) is plane pixel (y, x)) and the
rest of the plane is 0. Nothing is cropped or resampled.

The sizes come from the masks. A TIFF may keep its image file directory (IFD) after its pixel data, and a deflated
zip member is inflated from its start, so the size of such a picture costs the whole member. Its mask says the same
size in a header at its start and deflates to almost nothing. `open_array` therefore reads the zip's directory and
the header of the mask of every picture the glob chooses, in both forms, and no picture: a missing or too small
canvas raises there with the sizes of the whole array, and the size params divide a set into arrays. `read` stages
the files of the planes it is asked for (`io.fetch` of the member, which checks its CRC), and none for a region
that lies on the fill. A picture whose height and width are not its mask's raises there.
"""
import struct
from collections import Counter
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

HEAD = 1024                 # bytes of a mask inflated for its header; one that has it later is read whole
SPAN = 8192                 # stored bytes of a member that hold its first HEAD bytes, generously
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
GAP = 1 << 20               # members closer together than io's 1 MiB blocks are read in one request ...
RUN = 64 << 20              # ... of at most this many bytes
SQUARES = (256, 512, 1024, 2048, 4096, 8192, 16384, 32768, 65536)
LISTED = 30                 # folders an error lists
SHOWN = 5                   # files an error names
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
PNG = b"\x89PNG\r\n\x1a\n"
PNG_SAMPLES = {0: 1, 2: 3, 4: 2, 6: 4}                  # PNG colour type -> samples per pixel (3 is a palette)
# TIFF tags read from a mask's first IFD: width, height, bits per sample, samples per pixel, sample format
WIDTH, HEIGHT, BITS, SAMPLES, FORMAT = 256, 257, 258, 277, 339
FIELD = {1: "B", 3: "H", 4: "I"}                        # BYTE, SHORT, LONG: the types those tags have
KIND = {1: "uint", 2: "int", 3: "float"}                # SampleFormat

Size = tuple[int, int, int, str]                        # (height, width, samples per pixel, dtype name) of a mask
Plane = tuple[str, str, int, int, str]                  # (image member url, mask member url) and the mask's
#                                                         height, width and dtype


class _Held:
    """A zip's file with one run of its bytes held in memory, for zipfile to read through. `io` serves every read
    from 1 MiB blocks, so the many small reads that the headers of a zip's members take are answered from one read
    of the run they lie in (a few requests for all masks); a read outside the run goes to the file."""

    def __init__(self, f: BinaryIO):
        self._f, self._start, self._run = f, 0, b""

    def hold(self, start: int, end: int) -> None:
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


def _open_zip(url: str, io: IO) -> tuple[ZipFile, _Held]:
    """The zip at `url` and the file it is read through: by range, or staged whole from a server without Range."""
    try:
        try:                        # a server that ignores Range says so at the first read, of the zip's directory
            f = _Held(io.open(url))
            return ZipFile(f), f    # zipfile needs seek, tell and read of its file, no more
        except NeedsFetch:
            f = _Held(open(io.fetch(url), "rb"))
            return ZipFile(f), f
    except BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e}): a url names the zip that holds the pictures and their masks, "
                         "and the pattern for the pictures inside it goes in params.glob") from None


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob, for an error message: its folders with the number of files in each and the first
    of them. Where there are more than LISTED, the deepest folders are counted into their parents until the list is
    that short."""
    count: dict[tuple[str, ...], tuple[int, str]] = {}      # folder -> (files, the first of them by name)
    for n in sorted(z.namelist()):
        if not n.endswith("/"):
            folder = tuple(n.split("/")[:-1])
            count[folder] = (count[folder][0] + 1, count[folder][1]) if folder in count else (1, n)
    merged: set[tuple[str, ...]] = set()
    while len(count) > LISTED and max(map(len, count)) > 1:
        depth = max(map(len, count))
        for folder in sorted(f for f in count if len(f) == depth):
            n, first = count.pop(folder)
            up = count.get(folder[:-1], (0, first))
            count[folder[:-1]] = (up[0] + n, min(up[1], first))
            merged.add(folder[:-1])
    shown = [f"{'/'.join(f) + '/' if f else '(top level)'} ({n} files{', subfolders included' * (f in merged)}, "
             f"e.g. {first})" for f, (n, first) in sorted(count.items())]
    return ", ".join(shown[:LISTED]) + (f", ... ({len(shown)} folders)" if len(shown) > LISTED else "")


def _stem(name: str) -> str:
    """A member name without the extension of its file, letter case folded: what a picture and its mask are
    compared by."""
    folder, _, base = name.rpartition("/")
    return f"{folder}/{base.rpartition('.')[0] or base}".lower()


def _size_from_head(head: bytes) -> Size | None:
    """A file's size from its first bytes: a PNG's IHDR, or the first IFD of a classic TIFF of one page. None when
    `head` does not hold it (an IFD after the pixel data, BigTIFF, several pages, something else): the file is then
    read whole."""
    if head[:8] == PNG and head[12:16] == b"IHDR" and len(head) >= 26:
        w, h, bits, colour = struct.unpack(">IIBB", head[16:26])
        return (h, w, PNG_SAMPLES[colour], f"uint{bits}") if colour in PNG_SAMPLES and bits in (8, 16) else None
    order = {b"II*\x00": "<", b"MM\x00*": ">"}.get(head[:4])
    if order is None or len(head) < 8:
        return None
    at = struct.unpack(order + "I", head[4:8])[0]
    if at + 2 > len(head):
        return None
    entries = struct.unpack(order + "H", head[at:at + 2])[0]
    end = at + 2 + 12 * entries
    if end + 4 > len(head) or head[end:end + 4] != bytes(4):        # a next IFD: more than one page
        return None
    tags: dict[int, tuple] = {}
    for k in range(entries):
        entry = head[at + 2 + 12 * k:at + 14 + 12 * k]
        tag, kind, n = struct.unpack(order + "HHI", entry[:8])
        if tag not in (WIDTH, HEIGHT, BITS, SAMPLES, FORMAT):
            continue
        if kind not in FIELD:
            return None
        size = n * struct.calcsize(FIELD[kind])
        start = at + 10 + 12 * k if size <= 4 else struct.unpack(order + "I", entry[8:])[0]   # inline, or an offset
        if start + size > len(head):
            return None
        tags[tag] = struct.unpack(f"{order}{n}{FIELD[kind]}", head[start:start + size])
    bits, kinds = set(tags.get(BITS, (1,))), set(tags.get(FORMAT, (1,)))
    if not {WIDTH, HEIGHT} <= set(tags) or len(bits) != 1 or len(kinds) != 1:
        return None
    return tags[HEIGHT][0], tags[WIDTH][0], tags.get(SAMPLES, (1,))[0], f"{KIND.get(kinds.pop())}{bits.pop()}"


def _decode(data: bytes, name: str) -> np.ndarray:
    """A whole file's pixels as it stores them, (height, width) or (height, width, samples): a PNG or a TIFF of one
    page, by its first bytes."""
    try:
        if data[:8] == PNG:
            return np.asarray(imagecodecs.png_decode(data))
        if data[:4] in TIFF:
            with tifffile.TiffFile(BytesIO(data)) as tif:
                pages, axes = len(tif.pages), tif.series[0].axes
                if pages == 1 and axes in ("YX", "YXS"):
                    return np.asarray(tif.pages[0].asarray())
    except Exception as e:      # the codecs raise their own errors, struct.error and others on a damaged file
        raise ValueError(f"{name}: cannot be decoded: {type(e).__name__}: {e}") from None
    if data[:4] in TIFF:
        raise ValueError(f"{name}: a TIFF of {pages} pages, the first series with axes {axes!r}; this snippet reads "
                         "TIFF files of one page, YX (a mask) or YXS (a colour picture)")
    raise ValueError(f"{name} is neither a TIFF nor a PNG file (starts {data[:8]!r}); anchor params.glob at the "
                     "folder of the pictures, so that it matches nothing else (macOS sidecars such as "
                     "__MACOSX/._x.tif)")


def _measure(z: ZipFile, f: _Held, infos: list[ZipInfo], url: str) -> list[Size]:
    """The Size of each mask, from the first HEAD bytes of its data (the whole member where they do not say).
    Members that lie close together in the zip are read in one piece: a request for a long run is cheaper than one
    per member, and small members stored one after another cost their part of the zip either way."""
    span = {id(i): 30 + len(i.filename.encode()) + SLACK + min(SPAN, i.compress_size) for i in infos}
    sizes: dict[int, Size] = {}
    order = sorted(infos, key=lambda i: i.header_offset)
    k = 0
    while k < len(order):
        start = order[k].header_offset
        end, j = start + span[id(order[k])], k + 1
        while j < len(order) and order[j].header_offset - end < GAP and order[j].header_offset - start < RUN:
            end, j = max(end, order[j].header_offset + span[id(order[j])]), j + 1
        f.hold(start, end)
        for info in order[k:j]:
            with z.open(info) as member:        # zipfile reads the local header and inflates a deflated member
                size = _size_from_head(member.read(HEAD))
            if size is None:
                a = _decode(z.read(info), f"{url}::{info.filename}")
                size = (*a.shape[:2], 1 if a.ndim == 2 else a.shape[2], a.dtype.name)
            sizes[id(info)] = size
        k = j
    f.drop()
    return [sizes[id(i)] for i in infos]


def _sizes(planes: list[Plane]) -> str:
    """What the pictures offer a canvas: the range of their heights and widths, how many fit each square, and the
    smallest canvas that holds them all."""
    hs, ws = [p[2] for p in planes], [p[3] for p in planes]
    kh, kw = int(np.argmax(hs)), int(np.argmax(ws))
    fits = []
    for s in SQUARES:
        n = sum(h <= s and w <= s for h, w in zip(hs, ws))
        if n:
            fits.append(f"{n} fit {s}x{s}")
        if n == len(planes):
            break
    return (f"the {len(planes)} pictures are {min(hs)} to {hs[kh]} pixels high and {min(ws)} to {ws[kw]} wide "
            f"(height x width, as their masks state; {', '.join(fits)}); the tallest is {planes[kh][0]} "
            f"({hs[kh]}x{ws[kh]}), the widest {planes[kw][0]} ({hs[kw]}x{ws[kw]}); the smallest canvas that holds "
            f"them all is canvas: [{hs[kh]}, {ws[kw]}]")


class _Canvas:
    """One picture (R, G, B along c) or its mask per z plane, at the top left of a canvas of zeros. A file is staged
    and decoded when a region that meets it is read; the last one is kept, so the channels and patches of one file
    cost one decoding."""
    access = "plane"            # one file per z plane: any region that meets the file costs the whole member
    voxel_size_nm = None        # no pixel size: the files' resolution tags are a print resolution (500 dpi)

    def __init__(self, io: IO, planes: list[Plane], canvas: tuple[int, int], masks: bool):
        self._io, self._planes, self._masks = io, planes, masks
        self.axes = "zyx" if masks else "zcyx"
        self.shape = (len(planes), *canvas) if masks else (len(planes), 3, *canvas)
        self.dtype = np.dtype(planes[0][4] if masks else "uint8")
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = {a: np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)}
        asked.setdefault("c", np.arange(1)[0])                  # a mask is one channel, which the result drops
        planes, chans, rows, cols = (np.atleast_1d(asked[a]) for a in "zcyx")
        out = np.zeros((len(planes), len(chans), len(rows), len(cols)), self.dtype)
        for i, k in enumerate(planes.tolist()):
            h, w = self._planes[k][2:4]
            on_y, on_x = rows < h, cols < w
            if len(chans) and on_y.any() and on_x.any():        # a region on the fill reads no file
                part = self._file(k)[np.ix_(rows[on_y], cols[on_x], chans)]
                out[i][:, np.flatnonzero(on_y)[:, None], np.flatnonzero(on_x)] = part.transpose(2, 0, 1)
        return out[tuple(0 if np.ndim(asked[a]) == 0 else slice(None) for a in "zcyx")]

    def _file(self, k: int) -> np.ndarray:
        """Plane k's file as stored, (h, w, samples): the picture's R, G, B, or the mask's one channel."""
        if self._last is None or self._last[0] != k:
            image, mask, h, w, dtype = self._planes[k]
            name = mask if self._masks else image
            a = _decode(self._io.fetch(name).read_bytes(), name)    # the member whole, its CRC checked
            if self._masks:
                if a.ndim != 2 or a.dtype.name != dtype:
                    raise ValueError(f"{name}: read as {a.dtype} {a.shape}, but its header stated one channel of "
                                     f"{dtype} at open")
                a = a[:, :, None]
            else:
                if a.ndim != 3 or a.shape[2] not in (3, 4) or a.dtype != np.uint8:
                    raise ValueError(f"{name}: read as {a.dtype} {a.shape}; this snippet reads 8-bit pictures of "
                                     "3 (RGB) or 4 (RGB and alpha) samples per pixel")
                if a.shape[2] == 4:
                    clear = int(np.count_nonzero(a[:, :, 3] != 255))
                    if clear:
                        raise ValueError(f"{name}: its fourth sample (alpha) is not 255 in {clear} of {h * w} "
                                         "pixels; this snippet returns R, G, B and drops an alpha only where the "
                                         "whole picture is opaque")
                    a = a[:, :, :3]
            if a.shape[:2] != (h, w):
                raise ValueError(f"{name}: read as {a.shape[0]}x{a.shape[1]} (height x width), but the header of "
                                 f"{mask} stated {h}x{w} at open; a picture and its mask must have one size")
            self._last = (k, a)
        return self._last[1]


def _pair(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, masks, read, canvas, count = p.get("glob"), p.get("masks"), p.get("read"), p.get("canvas"), p.get("count")
    skip_larger, skip_fitting = p.get("skip_larger", False), p.get("skip_fitting")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'set/images/*', got {glob!r}")
    if masks is not None and not (isinstance(masks, list) and len(masks) == 2 and masks[0] != masks[1]
                                  and all(isinstance(v, str) and v for v in masks)):
        raise ValueError("params.masks must be [old, new], two different pieces of text such as "
                         f"['_images/_case', '_masks/Mask_case'], got {masks!r}")
    if read not in ("images", "masks"):
        raise ValueError("params.read is required: 'images' for the pictures (the raw: R, G, B as c, zcyx uint8) "
                         f"or 'masks' for the mask of each of those pictures (the label, zyx); got {read!r}")
    for key, value in (("canvas", canvas), ("skip_fitting", skip_fitting)):
        if value is not None and not _pair(value):
            raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if not isinstance(skip_larger, bool):
        raise ValueError(f"params.skip_larger must be true or false, got {skip_larger!r}")
    if not src.urls:
        raise ValueError("the urls name no zip")
    if len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls name the same zip twice")

    found: list[Plane] = []
    for url in src.urls:
        if "::" in url:
            raise ValueError(f"{url} names a member: a url is the zip itself, and the pattern for the pictures "
                             "inside it goes in params.glob")
        z, f = _open_zip(url, io)
        if glob is None:
            raise ValueError("params.glob is required: the member name pattern of the pictures (not of their "
                             f"masks), such as 'set/images/*'; {url} has {_folders(z)}")
        # a name the directory lists twice is read as zipfile reads it, from its last entry
        infos = {i.filename: i for i in z.infolist() if not i.is_dir()}
        images = sorted(n for n in infos if fnmatchcase(n, glob))
        if not images:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; the zip has {_folders(z)}")
        if masks is None:
            raise ValueError("params.masks is required: [old, new], the piece of a picture's member name and what "
                             f"stands in its place in the name of its mask; the glob matches {len(images)} "
                             f"pictures, the first {images[0]}; {url} has {_folders(z)}")
        old, new = masks[0].lower(), masks[1].lower()
        stems: dict[str, list[str]] = {}
        for n in infos:
            stems.setdefault(_stem(n), []).append(n)
        pairs: list[tuple[str, str]] = []
        lost: list[str] = []
        for n in images:
            stem = _stem(n)
            if stem.count(old) != 1:
                raise ValueError(f"params.masks[0] {masks[0]!r} must occur exactly once in the name of every "
                                 f"picture (extension left out, letter case ignored), but occurs "
                                 f"{stem.count(old)} times in {n}")
            want = stem.replace(old, new)
            got = [m for m in stems.get(want, []) if m != n]
            if len(got) == 1:
                pairs.append((n, got[0]))
            else:
                lost.append(f"{n} ({'no member' if not got else ' and '.join(got)} named {want}.*)")
        if lost:
            raise ValueError(f"{len(lost)} of the {len(images)} pictures that params.glob matches in {url} do not "
                             f"have exactly one mask by params.masks {masks!r} (the picture's name with "
                             f"{masks[0]!r} replaced by {masks[1]!r}, any extension, letter case ignored): "
                             + ", ".join(lost[:SHOWN]) + (", ..." * (len(lost) > SHOWN))
                             + f"; the zip has {_folders(z)}")
        sizes = _measure(z, f, [infos[m] for _, m in pairs], url)
        z.close()
        for (n, m), (h, w, samples, dtype) in zip(pairs, sizes):
            if samples != 1:
                raise ValueError(f"{url}::{m} has {samples} samples per pixel ({h}x{w} {dtype}): a mask is a file "
                                 "of one channel. If it is a picture, params.masks names the wrong files")
            found.append((f"{url}::{n}", f"{url}::{m}", h, w, dtype))
    dtypes = Counter(pl[4] for pl in found)
    if len(dtypes) > 1:
        first = {d: next(pl[1] for pl in found if pl[4] == d) for d in dtypes}
        raise ValueError("the masks of one array must have one dtype, but " + ", ".join(
            f"{n} are {d} (e.g. {first[d]})" for d, n in dtypes.most_common()) + "; give params.glob a pattern "
            "that chooses the pictures of one kind")

    rest = found
    left = ""               # what skip_fitting left out, for the errors below
    if skip_fitting is not None:
        rest = [pl for pl in found if pl[2] > skip_fitting[0] or pl[3] > skip_fitting[1]]
        left = (f"; of the {len(found)} pictures the glob matches, {len(found) - len(rest)} fit "
                f"params.skip_fitting {skip_fitting[0]}x{skip_fitting[1]} and are left out")
        if not rest:
            raise ValueError(f"no picture is left: all fit params.skip_fitting {skip_fitting[0]}x"
                             f"{skip_fitting[1]}; {_sizes(found)}")
    if canvas is None:
        raise ValueError(f"params.canvas is required: [height, width] of every plane; {_sizes(rest)}{left}; the "
                         f"masks are {found[0][4]}. Pictures larger than the canvas raise, or are left out with "
                         "skip_larger: true")
    H, W = canvas
    larger = [pl for pl in rest if pl[2] > H or pl[3] > W]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of the pictures are larger than params.canvas {H}x{W}, e.g. "
                         f"{larger[0][0]} ({larger[0][2]}x{larger[0][3]}); {_sizes(rest)}{left}. Nothing is "
                         "cropped: give a canvas that holds them, or skip_larger: true to leave them out of the "
                         "array")
    chosen = [pl for pl in rest if pl[2] <= H and pl[3] <= W]
    if not chosen:
        raise ValueError(f"no picture is left: all {len(larger)} are larger than params.canvas {H}x{W}; "
                         f"{_sizes(rest)}{left}")
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but the urls, params.glob and the size params choose "
                         f"{len(chosen)} pictures (of {len(found)} the glob matches)")
    return _Canvas(io, chosen, (H, W), read == "masks")
