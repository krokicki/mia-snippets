"""Binary masks kept as grey 8-bit JPEGs of differing height and width, chosen by glob from the members of a zip:
one mask per z plane, 1 where the stored grey is 128 or more and 0 elsewhere, on a canvas the binding gives.

JPEG is lossy, so a mask drawn as 0 and 255 comes back with many greys along its edges (80 levels in the first
file this was written for). Read as stored those are dozens of "ids"; this snippet gives the two values the mask
was drawn with.

An array has one shape, so every plane is `params.canvas` (height, width). A mask sits in the centre of its plane,
at row (height - h) // 2 and column (width - w) // 2, and the rest of the plane is 0: the rule by which
`jpeg-zip-canvas-glob` places the pictures, so a mask of its picture's size lies on its picture on the same canvas.
Nothing is cropped or resampled.

`open_array` reads each zip's directory and the frame header (SOF) of every mask, so the sizes are known before
any pixel is decoded: a missing or too small canvas raises there with the sizes and the smallest canvas that holds
them. `params.images` names the pictures' pattern: open then checks that mask k belongs to picture k by name and,
from the pictures' frame headers, that it has its picture's size. `read` inflates and decodes the masks of the
planes it is asked for, and none for a region that lies beside the mask.
"""
from fnmatch import fnmatchcase
from typing import BinaryIO
from zipfile import ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

THRESHOLD = 128             # a pixel is 1 where the stored grey is at least this
MID = (64, 192)             # the greys [64, 192), of which a 0/255 mask keeps few through JPEG
MAX_MID = 0.05              # a file with a larger share of them is a picture, not a binary mask
SOI = b"\xff\xd8"
# the frame headers SOF0 to SOF15, which hold the size; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC) are other segments
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})    # markers with no length field: TEM, RSTn, SOI
HEAD = 4096                 # bytes of a member read for its frame header; one that has it later is read whole
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
GAP = 1 << 20               # members closer together than io's 1 MiB blocks are read in one request ...
RUN = 64 << 20              # ... of at most this many bytes
SHOWN = 5                   # names or sizes an error quotes of each kind
FOLDERS = 30                # folders an error lists

Frame = tuple[int, int, int, int]               # (height, width, components, bits) of a JPEG's frame header
Plane = tuple[ZipFile, str, str, int, int]      # (zip, its url, member, height, width) of one mask


class _Held:
    """A zip's file with one run of its bytes held in memory, for zipfile to read through. `io` serves every read
    from 1 MiB blocks, so the many small reads that the headers of a zip's members take are answered from one read
    of the run they lie in; a read outside the run goes to the file."""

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


def _frame(head: bytes, name: str) -> Frame | None:
    """(height, width, components, bits) from a JPEG's frame header (SOFn), walking the segments before it; None
    when `head`, the start of the file, ends before the header does. Nothing is decoded."""
    if head[:2] != SOI:
        raise ValueError(f"{name} is not a JPEG (starts {head[:8]!r})")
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
            h, w = int.from_bytes(head[pos + 5:pos + 7], "big"), int.from_bytes(head[pos + 7:pos + 9], "big")
            if h == 0 or w == 0:        # height 0 means a DNL segment after the first scan gives it
                raise ValueError(f"{name}: the JPEG's frame header gives {h}x{w} (height x width); a height that "
                                 "is defined after the scan (DNL) is not read")
            return h, w, head[pos + 9], head[pos + 4]
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{name}: the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(head[pos + 2:pos + 4], "big")
    return None


def _frames(z: ZipFile, f: _Held, infos: list[ZipInfo], url: str) -> list[Frame]:
    """The frame header of each member, from the first HEAD bytes of its data (the whole member where the header
    lies later, behind an EXIF block or a colour profile). Members that lie close together in the zip are read in
    one piece: a request for a long run is cheaper than one per member."""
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


def _quote(names: list[str]) -> str:
    return ", ".join(repr(n) for n in names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


def _offers(url: str, members: list[str]) -> str:
    """The folders of a zip that hold members named as JPEGs, for an error: the choices of a pattern."""
    folders: dict[str, list[str]] = {}
    for n in sorted(members):
        if n.lower().endswith((".jpg", ".jpeg")):
            folders.setdefault(n.rpartition("/")[0], []).append(n.rpartition("/")[2])
    if not folders:
        return f"{url} has no member named .jpg or .jpeg among its {len(members)}: {_quote(sorted(members))}"
    rows = [f"{(folder + '/')!r} {len(names)} (e.g. {names[0]!r})" if folder else f"(top level) {len(names)} "
            f"(e.g. {names[0]!r})" for folder, names in list(folders.items())[:FOLDERS]]
    more = f"; ... ({len(folders)} folders in all)" if len(folders) > FOLDERS else ""
    return f"{url} holds .jpg/.jpeg members in these folders: " + "; ".join(rows) + more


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


def _check_names(url: str, glob: str, masks: list[str], images: str, pictures: list[str]) -> None:
    """Raise unless mask k and picture k, each list sorted by member name, are the same name between their
    pattern's fixed start and end ('100001' of 'mask/mask-100001.jpg' and of 'image/image-100001.jpg')."""
    if set(masks) & set(pictures):
        raise ValueError(f"{url}: params.glob {glob!r} and params.images {images!r} match the same members "
                         f"({_quote(sorted(set(masks) & set(pictures)))}); images names the pictures the masks "
                         "were drawn on, glob the masks")
    mask_keys, picture_keys = _keys(masks, glob), _keys(pictures, images)
    if mask_keys == picture_keys:
        return
    how = (f"{url}: the {len(masks)} masks of params.glob {glob!r} and the {len(pictures)} pictures of "
           f"params.images {images!r} do not pair. A mask belongs to the picture whose name is the same between "
           f"its pattern's fixed start and end ({_fixed(glob)[0]!r} ... {_fixed(glob)[1]!r} for the masks, "
           f"{_fixed(images)[0]!r} ... {_fixed(images)[1]!r} for the pictures; put what differs between a mask's "
           "name and its picture's into those fixed parts, as in 'mask/mask-*.jpg' and 'image/image-*.jpg')")
    lone_masks = [n for n, k in zip(masks, mask_keys) if k not in set(picture_keys)]
    lone_pictures = [n for n, k in zip(pictures, picture_keys) if k not in set(mask_keys)]
    if lone_masks or lone_pictures:
        raise ValueError(f"{how}: {len(lone_masks)} masks have no picture"
                         + (f" ({_quote(lone_masks)})" if lone_masks else "")
                         + f" and {len(lone_pictures)} pictures no mask"
                         + (f" ({_quote(lone_pictures)})" if lone_pictures else ""))
    k = next(i for i, (a, b) in enumerate(zip(mask_keys, picture_keys)) if a != b)
    raise ValueError(f"{how}; every mask has its picture, but sorted by member name they come in another order: "
                     f"plane {k} is the mask {masks[k]!r} and the picture {pictures[k]!r}")


def _sizes(planes: list[Plane]) -> str:
    """What the masks offer a canvas: their sizes with the number of masks of each, and the smallest canvas that
    holds them all."""
    count: dict[tuple[int, int], int] = {}
    for p in planes:
        count[p[3:5]] = count.get(p[3:5], 0) + 1
    hs, ws = [p[3] for p in planes], [p[4] for p in planes]
    kh, kw = int(np.argmax(hs)), int(np.argmax(ws))
    by_number = sorted(count.items(), key=lambda item: (-item[1], item[0]))
    sizes = ", ".join(f"{n} of {h}x{w}" for (h, w), n in by_number[:SHOWN])
    more = f", ... ({len(count)} sizes in all)" if len(count) > SHOWN else ""
    return (f"the {len(planes)} masks are {min(hs)} to {hs[kh]} pixels high and {min(ws)} to {ws[kw]} wide (height "
            f"x width: {sizes}{more}); the tallest is {planes[kh][2]} ({hs[kh]}x{ws[kh]}), the widest "
            f"{planes[kw][2]} ({hs[kw]}x{ws[kw]}); the smallest canvas that holds them all is canvas: "
            f"[{hs[kh]}, {ws[kw]}]")


class _Masks:
    """One mask per z plane, 0/1, each in the centre of a canvas of 0. A file is decoded when a region that meets
    it is read; the last one decoded is kept, so the patches of one plane cost one decoding."""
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
        """File k as 0/1, (h, w): 1 where its stored grey is THRESHOLD or more."""
        if self._last is None or self._last[0] != k:
            z, url, member, h, w = self._planes[k]
            name = f"{url}::{member}"
            data = z.read(member)               # zipfile inflates the member and checks its CRC
            if data[:2] != SOI:
                raise ValueError(f"{name} is not a JPEG (starts {data[:8]!r})")
            grey = np.asarray(imagecodecs.jpeg_decode(data))
            if grey.dtype != self.dtype or grey.shape != (h, w):
                raise ValueError(f"{name}: decoded as {grey.dtype} {grey.shape}, but its frame header gives "
                                 f"{h}x{w} (height x width) with one component of 8 bits")
            mid = int(np.count_nonzero((grey >= MID[0]) & (grey < MID[1])))
            if mid > MAX_MID * grey.size:
                raise ValueError(f"{name}: {mid / grey.size:.1%} of its pixels are greys from {MID[0]} to "
                                 f"{MID[1] - 1} (stored values {int(grey.min())} to {int(grey.max())}); a binary "
                                 f"mask saved as JPEG has few (at most {MAX_MID:.0%} are taken), so this is a "
                                 "picture or a mask of several classes, which this snippet does not threshold. "
                                 "Does params.glob name the masks?")
            self._last = (k, (grey >= THRESHOLD).astype(self.dtype))
        return self._last[1]


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, images, canvas, count = p.get("glob"), p.get("images"), p.get("canvas"), p.get("count")
    for key, value in (("glob", glob), ("images", images)):
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"params.{key} must be a member name pattern such as 'masks/*.jpg', got {value!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(map(_whole, canvas))):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the masks (at most one '::'); the pattern "
                             "for the masks inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls:
        raise ValueError("the urls match no zip")
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")

    planes: list[Plane] = []
    for url in urls:
        z, f = _open_zip(url, io)
        # a name the directory lists twice is read as zipfile reads it, from its last entry
        infos = {i.filename: i for i in z.infolist() if not i.is_dir()}
        if glob is None:
            raise ValueError("params.glob is needed: the pattern of the masks' member names (fnmatch; `*` also "
                             f"crosses `/`), e.g. 'masks/*.jpg'. {_offers(url, list(infos))}")
        names = sorted(n for n in infos if fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member matches params.glob {glob!r}. {_offers(url, list(infos))}")
        pictures: list[str] = []
        if images is not None:
            pictures = sorted(n for n in infos if fnmatchcase(n, images))
            if not pictures:
                raise ValueError(f"no member matches params.images {images!r}. {_offers(url, list(infos))}")
            _check_names(url, glob, names, images, pictures)
        frames = _frames(z, f, [infos[n] for n in names], url)
        for n, (h, w, parts, bits) in zip(names, frames):
            if parts != 1 or bits != 8:
                raise ValueError(f"{url}::{n} is a {bits}-bit JPEG with {parts} components ({h}x{w}, height x "
                                 "width); this snippet reads grey masks of 8 bits (one component) only. Does "
                                 "params.glob name the masks, not the pictures?")
        if pictures:
            theirs = _frames(z, f, [infos[n] for n in pictures], url)
            differ = [f"{n!r} is {a[0]}x{a[1]} and {m!r} {b[0]}x{b[1]}"
                      for n, a, m, b in zip(names, frames, pictures, theirs) if a[:2] != b[:2]]
            if differ:
                raise ValueError(f"{url}: {len(differ)} of the {len(names)} masks do not have the size of their "
                                 f"picture (height x width): {'; '.join(differ[:SHOWN])}"
                                 f"{', ...' if len(differ) > SHOWN else ''}. A mask is placed by its own size, so "
                                 "one of another size than its picture does not lie on it; nothing is resampled")
        planes += [(z, url, n, frame[0], frame[1]) for n, frame in zip(names, frames)]

    if canvas is None:
        raise ValueError(f"params.canvas is needed: [height, width] of every plane; {_sizes(planes)}. Give the "
                         "canvas the raw array is bound with: a mask lies on its picture when both sit in the "
                         "centre of the same canvas")
    H, W = canvas
    larger = [p for p in planes if p[3] > H or p[4] > W]
    if larger:
        raise ValueError(f"{len(larger)} of the masks are larger than params.canvas {H}x{W}, e.g. {larger[0][1]}::"
                         f"{larger[0][2]} ({larger[0][3]}x{larger[0][4]}); {_sizes(planes)}. Nothing is cropped: "
                         "give a canvas that holds them, the one the raw array is bound with")
    if count is not None and count != len(planes):
        raise ValueError(f"params.count is {count}, but the urls and params.glob choose {len(planes)} masks")
    return _Masks(planes, (H, W))
