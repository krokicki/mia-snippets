"""Binary masks kept as grey 8 bit JPEGs of differing height and width, chosen by glob from the members of a zip:
one mask per z plane, 1 where the stored grey is 128 or more and 0 elsewhere, each in the centre of a canvas.

JPEG is lossy, so a mask drawn as 0 and 255 comes back with a handful of greys next to each; read as stored they
are dozens of "classes". This snippet gives the two the mask was drawn with.

An array has one shape, so every plane is `params.canvas` (height, width). A mask sits in the centre of its plane,
at row (height - h) // 2 and column (width - w) // 2, with 0 around it: where `jpeg-zip-grey-canvas-glob-krokicki-91`
puts a picture of the same size on the same canvas. Nothing is cropped or resampled.

The pictures the masks were drawn on are members of a zip too, the masks' own or another one
(`params.images_urls`), chosen by `params.images`. `open_array` reads the directory of both zips and the frame
header (SOF) of every mask and of every picture, nothing decoded, and raises unless mask k and picture k have the
same name between their patterns' fixed start and end, and the same height and width. `read` inflates and decodes
the masks of the planes it is asked for, and none for a region that lies beside the mask.
"""
from fnmatch import fnmatchcase
from typing import BinaryIO
from zipfile import ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

THRESHOLD = 128             # a pixel is 1 where the stored grey is at least this
MID = (64, 192)             # the greys [64, 192) that a 0/255 mask keeps next to none of through JPEG
MAX_MID = 0.05              # a file with a larger share of them is a picture, not a binary mask
SOI = b"\xff\xd8"
# the frame headers SOF0 to SOF15, which hold the size; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC) are other segments
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})    # markers with no length field: TEM, RSTn, SOI
HEAD = 4096                 # bytes of a member read for its frame header; one that has it later is read whole
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
GAP = 1 << 20               # members closer together than io's 1 MiB blocks are read in one request ...
RUN = 64 << 20              # ... of at most this many bytes
SQUARES = (64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768, 65536)
LISTED = 30                 # folders an error lists
SHOWN = 5                   # names an error quotes of each kind

Frame = tuple[int, int, int]                    # (height, width, components) of a JPEG
Plane = tuple[ZipFile, str, str, int, int]      # (the masks' zip, its url, the mask's member name, height, width)


class _Held:
    """A zip's file with one run of its bytes held in memory, for zipfile to read through. `io` serves every read
    from 1 MiB blocks, so the thousands of small reads that the headers of a zip's members take are answered from
    one read of the run they lie in; a read outside the run goes to the file."""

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
    """The zip at `url` and the file it is read through: by range when it can be (a plain URL, a stored member of
    an outer zip), else staged whole (a deflated member of an outer zip, a server without Range)."""
    try:                        # a server that ignores Range says so at the first read, of the zip's directory
        f = _Held(io.open(url))
        return ZipFile(f), f    # zipfile needs seek, tell and read of its file, no more
    except NeedsFetch:
        f = _Held(open(io.fetch(url), "rb"))
        return ZipFile(f), f


def _zips(urls: list[str], io: IO, what: str) -> list[str]:
    """The zips that `urls` name, an outer `<zip>::<glob>` over several inner zips expanded."""
    for url in urls:
        if not isinstance(url, str) or not url:
            raise ValueError(f"{what} must be zip urls, got {url!r}")
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url of {what} names a zip (at most one '::'); the pattern for the files "
                             "inside it is a param (glob for the masks, images for the pictures)")
    found = [u for url in urls for u in io.expand(url)]
    if not found:
        raise ValueError(f"{what} match no zip")
    if len(set(found)) != len(found):
        raise ValueError(f"{what} (after glob expansion) name the same zip twice")
    return found


def _folders(z: ZipFile) -> str:
    """What a zip offers a pattern, for an error message: its folders with the number of files in each and the
    first of them. Where there are more than LISTED, the deepest folders are counted into their parents until the
    list is that short."""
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
    if not shown:
        return "no files"
    return ", ".join(shown[:LISTED]) + (f", ... ({len(shown)} folders)" if len(shown) > LISTED else "")


def _matches(z: ZipFile, glob: str) -> dict[str, ZipInfo]:
    """The members a pattern chooses, by name. A name the directory lists twice is read as zipfile reads it, from
    its last entry."""
    return {i.filename: i for i in z.infolist() if not i.is_dir() and fnmatchcase(i.filename, glob)}


def _frame(head: bytes, name: str) -> Frame | None:
    """(height, width, components) from an 8 bit JPEG's frame header (SOFn), walking the segments before it; None
    when `head`, the start of the file, ends before the header does. Nothing is decoded."""
    if head[:2] != SOI:
        raise ValueError(f"{name} is not a JPEG (starts {head[:4]!r})")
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
            if h == 0 or w == 0:        # height 0 means a DNL segment after the first scan gives it
                raise ValueError(f"{name}: the JPEG's frame header gives {h}x{w} (height x width); a height that "
                                 "is defined after the scan (DNL) is not read")
            if bits != 8:
                raise ValueError(f"{name}: a {bits} bit JPEG; this snippet reads 8 bit JPEGs")
            return h, w, n
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{name}: the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(head[pos + 2:pos + 4], "big")
    return None


def _frames(z: ZipFile, f: _Held, infos: list[ZipInfo], url: str) -> list[Frame]:
    """(height, width, components) of each member, from the first HEAD bytes of its data (the whole member where
    the frame header lies later, behind an EXIF block or a colour profile). Members that lie close together in the
    zip are read in one piece: a request for a long run is cheaper than one per member, and small members stored
    one after another cost their part of the zip either way."""
    span = {id(i): 30 + len(i.filename.encode()) + SLACK + HEAD for i in infos}
    frames: dict[int, Frame] = {}
    order = sorted(infos, key=lambda i: i.header_offset)
    k = 0
    while k < len(order):
        start = order[k].header_offset
        end, j = start + span[id(order[k])], k + 1
        while j < len(order) and order[j].header_offset - end < GAP and order[j].header_offset - start < RUN:
            end, j = max(end, order[j].header_offset + span[id(order[j])]), j + 1
        f.hold(start, end)
        for info in order[k:j]:
            name = f"{url}::{info.filename}"
            with z.open(info) as member:        # zipfile reads the local header and inflates a deflated member
                frame = _frame(member.read(HEAD), name)
            if frame is None and info.file_size > HEAD:
                frame = _frame(z.read(info), name)
            if frame is None:
                raise ValueError(f"{name}: the JPEG ends after {info.file_size} bytes, before a frame header (SOF)")
            frames[id(info)] = frame
        k = j
    f.drop()
    return [frames[id(i)] for i in infos]


def _fixed(glob: str) -> tuple[str, str]:
    """The text of a pattern before its first wildcard and after its last one: what every match starts and ends
    with."""
    first = min((glob.index(ch) for ch in "*?[" if ch in glob), default=len(glob))
    if first == len(glob):
        return glob, ""
    return glob[:first], glob[max(first, *(glob.rfind(ch) for ch in "*?]")) + 1:]


def _keys(names: list[str], glob: str) -> list[str]:
    """What is left of each name between the pattern's fixed start and end: the part that pairs a mask with its
    picture."""
    start, end = _fixed(glob)
    return [n[len(start):len(n) - len(end)] for n in names]


def _quote(names: list[str]) -> str:
    return ", ".join(repr(n) for n in names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


def _check_pairs(url: str, glob: str, masks: list[str], picture_url: str, images: str, pictures: list[str]) -> None:
    """Raise unless mask k and picture k, each list sorted by member name, are the same name between their
    pattern's fixed start and end."""
    if url == picture_url and set(masks) & set(pictures):
        raise ValueError(f"{url}: params.glob {glob!r} and params.images {images!r} match the same members "
                         f"({_quote(sorted(set(masks) & set(pictures)))}); images names the pictures the masks "
                         "were drawn on, glob the masks")
    mask_keys, picture_keys = _keys(masks, glob), _keys(pictures, images)
    if mask_keys == picture_keys:
        return
    how = (f"the {len(masks)} masks of params.glob {glob!r} in {url} and the {len(pictures)} pictures of "
           f"params.images {images!r} in {picture_url} do not pair. A mask belongs to the picture whose name is the "
           f"same between its pattern's fixed start and end ({_fixed(glob)[0]!r} ... {_fixed(glob)[1]!r} for the "
           f"masks, {_fixed(images)[0]!r} ... {_fixed(images)[1]!r} for the pictures)")
    lone_masks = [n for n, k in zip(masks, mask_keys) if k not in set(picture_keys)]
    lone_pictures = [n for n, k in zip(pictures, picture_keys) if k not in set(mask_keys)]
    if lone_masks or lone_pictures:
        raise ValueError(f"{how}: {len(lone_masks)} masks have no picture"
                         + (f" ({_quote(lone_masks)})" if lone_masks else "")
                         + f" and {len(lone_pictures)} pictures no mask"
                         + (f" ({_quote(lone_pictures)})" if lone_pictures else "")
                         + ". Choose with params.images the pictures that have a mask, as the raw array's glob "
                         "does")
    k = next(i for i, (a, b) in enumerate(zip(mask_keys, picture_keys)) if a != b)      # the names of a list differ
    raise ValueError(f"{how}; every mask has its picture, but sorted by member name they come in another order: "
                     f"plane {k} is the mask {masks[k]!r} and the picture {pictures[k]!r}")


def _sizes(planes: list[Plane]) -> str:
    """What the masks offer a canvas: the range of their heights and widths, how many fit each square, and the
    smallest canvas that holds them all."""
    hs, ws = [p[3] for p in planes], [p[4] for p in planes]
    kh, kw = int(np.argmax(hs)), int(np.argmax(ws))
    fits = []
    for s in SQUARES:
        n = sum(h <= s and w <= s for h, w in zip(hs, ws))
        if n:
            fits.append(f"{n} fit {s}x{s}")
        if n == len(planes):
            break
    return (f"the {len(planes)} masks are {min(hs)} to {hs[kh]} pixels high and {min(ws)} to {ws[kw]} wide (height "
            f"x width; {', '.join(fits)}); the tallest is {planes[kh][2]} ({hs[kh]}x{ws[kh]}), the widest "
            f"{planes[kw][2]} ({hs[kw]}x{ws[kw]}); the smallest canvas that holds them all is canvas: "
            f"[{hs[kh]}, {ws[kw]}]")


class _Masks:
    """One mask per z plane, each as 0/1 in the centre of a canvas of 0. A file is decoded when a region that
    meets it is read; the last one decoded is kept, so the patches of one mask cost one decoding."""
    axes = "zyx"
    dtype = np.dtype("uint8")
    access = "plane"            # one file per z plane: a y/x region that meets the mask costs decoding it whole
    voxel_size_nm = None        # a JPEG's JFIF density is a print size, not a pixel size

    def __init__(self, planes: list[Plane], canvas: tuple[int, int]):
        self._planes, self._canvas = planes, canvas
        self.shape = (len(planes), *canvas)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._planes))[z], y, x)   # IndexError when out of range, like numpy
        planes = [self._plane(k, y, x) for k in range(len(self._planes))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.uint8(0), self._canvas)[y, x].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """The region (y, x) of plane k: mask k where the region meets it, 0 elsewhere."""
        (H, W), (h, w) = self._canvas, self._planes[k][3:5]
        top, left = (H - h) // 2, (W - w) // 2
        ys, xs = np.arange(H)[y], np.arange(W)[x]                   # the canvas rows and columns asked for
        rows, cols = np.atleast_1d(ys), np.atleast_1d(xs)
        on_y, on_x = (rows >= top) & (rows < top + h), (cols >= left) & (cols < left + w)
        out = np.zeros((len(rows), len(cols)), self.dtype)
        if on_y.any() and on_x.any():
            out[np.ix_(on_y, on_x)] = self._mask(k)[np.ix_(rows[on_y] - top, cols[on_x] - left)]
        return out[0 if np.ndim(ys) == 0 else slice(None), 0 if np.ndim(xs) == 0 else slice(None)]

    def _mask(self, k: int) -> np.ndarray:
        """File k as 0/1, (h, w)."""
        if self._last is None or self._last[0] != k:
            z, url, member, h, w = self._planes[k]
            name = f"{url}::{member}"
            data = z.read(member)               # zipfile inflates the member and checks its CRC
            if data[:2] != SOI:
                raise ValueError(f"{name} is not a JPEG (starts {data[:4]!r})")
            grey = np.asarray(imagecodecs.jpeg_decode(data))
            if grey.dtype != self.dtype or grey.shape != (h, w):
                raise ValueError(f"{name}: decoded as {grey.dtype} {grey.shape}, but its frame header gives {h}x{w} "
                                 "(height x width) with one component of 8 bits")
            mid = int(np.count_nonzero((grey >= MID[0]) & (grey < MID[1])))
            if mid > MAX_MID * grey.size:
                raise ValueError(f"{name}: {mid / grey.size:.1%} of its pixels are greys from {MID[0]} to "
                                 f"{MID[1] - 1} (stored values {int(grey.min())} to {int(grey.max())}); a binary "
                                 f"mask saved as JPEG has next to none (at most {MAX_MID:.0%} are taken), so this "
                                 "is a picture or a mask of several classes, which this snippet does not "
                                 "threshold. Does params.glob name the masks?")
            self._last = (k, (grey >= THRESHOLD).astype(self.dtype))
        return self._last[1]


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, images, images_urls, canvas = p.get("glob"), p.get("images"), p.get("images_urls"), p.get("canvas")
    for key, value in (("glob", glob), ("images", images)):
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"params.{key} must be a member name pattern such as 'Cells/*.jpg', got {value!r}")
    if images_urls is not None and (not isinstance(images_urls, list) or not images_urls):
        raise ValueError("params.images_urls must be a list of zip urls, the zip of the pictures of each url of "
                         f"the array in the urls' order, got {images_urls!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(
            isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    urls = _zips(list(src.urls), io, "the urls")
    picture_urls = urls if images_urls is None else _zips(images_urls, io, "params.images_urls")
    if len(picture_urls) != len(urls):
        raise ValueError(f"params.images_urls names {len(picture_urls)} zips of pictures ({_quote(picture_urls)}) "
                         f"and the urls {len(urls)} zips of masks ({_quote(urls)}); each zip of masks takes the "
                         "zip of its pictures, in the urls' order")

    planes: list[Plane] = []
    checks: list[tuple[ZipFile, _Held, str, list[ZipInfo]]] = []    # the pictures of each zip of masks
    for url, picture_url in zip(urls, picture_urls):
        z, f = _open_zip(url, io)
        if glob is None:
            raise ValueError("params.glob is required: the member name pattern of the masks (fnmatch; `*` also "
                             f"crosses `/`), such as 'Cells/*.jpg'; {url} has {_folders(z)}")
        infos = _matches(z, glob)
        if not infos:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; the zip has {_folders(z)}")
        pz, pf = (z, f) if picture_url == url else _open_zip(picture_url, io)
        where = ("the masks' own zip; params.images_urls names another" if images_urls is None
                 else "the zip params.images_urls names")
        if images is None:
            raise ValueError("params.images is required: the member name pattern of the pictures the masks were "
                             "drawn on, which is the glob the raw array is bound with, such as '[0-9]*.jpg'; "
                             f"{picture_url} ({where}) has {_folders(pz)}")
        pinfos = _matches(pz, images)
        if not pinfos:
            raise ValueError(f"no member of {picture_url} ({where}) matches params.images {images!r}; the zip has "
                             f"{_folders(pz)}")
        names, pictures = sorted(infos), sorted(pinfos)
        _check_pairs(url, glob, names, picture_url, images, pictures)
        frames = _frames(z, f, [infos[n] for n in names], url)
        colour = [(n, fr) for n, fr in zip(names, frames) if fr[2] != 1]
        if colour:
            raise ValueError(f"{len(colour)} of the {len(names)} files of params.glob {glob!r} in {url} are JPEGs "
                             f"with {colour[0][1][2]} components, e.g. {colour[0][0]} ({colour[0][1][0]}x"
                             f"{colour[0][1][1]}); this snippet reads grey masks (one component) only. Does "
                             "params.glob name the masks, not the pictures?")
        planes += [(z, url, n, fr[0], fr[1]) for n, fr in zip(names, frames)]
        checks.append((pz, pf, picture_url, [pinfos[n] for n in pictures]))

    if canvas is None:
        raise ValueError(f"params.canvas is required: [height, width] of every plane, the raw array's canvas; "
                         f"{_sizes(planes)}")
    H, W = canvas
    larger = [q for q in planes if q[3] > H or q[4] > W]
    if larger:
        raise ValueError(f"{len(larger)} of the masks are larger than params.canvas {H}x{W}, e.g. {larger[0][1]}::"
                         f"{larger[0][2]} ({larger[0][3]}x{larger[0][4]}); {_sizes(planes)}. Nothing is cropped: "
                         "give the canvas that holds them, the same as the raw array's")

    # each mask against its picture: the same height and width, so that the two lie on the same pixels of a plane
    at, differ = 0, []
    for pz, pf, picture_url, pinfos in checks:
        for info, frame in zip(pinfos, _frames(pz, pf, pinfos, picture_url)):
            _, url, name, h, w = planes[at]
            if (h, w) != frame[:2]:
                differ.append(f"plane {at}: {url}::{name} is {h}x{w} and {picture_url}::{info.filename} "
                              f"{frame[0]}x{frame[1]}")
            at += 1
    if differ:
        raise ValueError(f"{len(differ)} of the {len(planes)} masks are not of their picture's height and width "
                         f"(height x width): {'; '.join(differ[:SHOWN])}{'; ...' * (len(differ) > SHOWN)}. A mask "
                         "is put in the centre of its plane as its picture is, so the two must have one size; "
                         "masks stored at another scale are not read by this snippet")
    return _Masks(planes, (H, W))
