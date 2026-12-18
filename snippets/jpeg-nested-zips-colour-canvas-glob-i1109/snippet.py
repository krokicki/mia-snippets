"""Colour 8 bit JPEG images of differing height and width that lie in zips nested in zips to any depth, chosen by
a glob over the nested path, one image per z plane with red, green and blue as the c axis (`zcyx`, uint8).

A url names a zip that `io` can address: a plain zip url, or `<outer zip url>::<inner zip member>`. `params.glob`
goes on from there, one fnmatch pattern per zip level, the levels separated by `::` as in a member url:
`*.zip::*.zip::*.jpg` is the JPEGs in the zips in the zips of the url's zip. Every pattern but the last chooses
zips among the members of the zip above it, the last one the images. macOS sidecars (`__MACOSX/`, `.DS_Store`,
`._*`) are never matched, at any level.

A zip is read through `io` wherever `io` can address it (the url's zip, and a zip that is a member of a plain
url's zip): by range when it can be, staged whole when it cannot (a deflated member, a server without Range). A
zip nested deeper is inflated in memory from the zip around it, checked against that zip's CRC, and kept while
there is room for it, shared by the arrays of the job; one that was let go is inflated again when a read needs it.

An array has one shape, so every plane is `params.canvas` (height, width). An image's pixels sit unchanged in the
centre of its plane, at row (height - h) // 2 and column (width - w) // 2, and the rest of the plane is
`params.fill` (0 unless given) in all three channels. Nothing is cropped or resampled. `open_array` reads the
frame header (SOF) of every image the glob chooses, so the sizes are known before any pixel is decoded: a missing
or too small canvas raises there with the sizes of the whole set. Images larger than the canvas can be left out
(`skip_larger`) and images that fit a smaller size left to another array (`skip_fitting`), which binds one glob as
size classes. A JPEG with one component (grey) among the others is given as R = G = B.
"""
import threading
from collections import Counter
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO, Callable, NamedTuple
from weakref import WeakKeyDictionary, ref
from zipfile import BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SOI = b"\xff\xd8"
# the frame headers SOF0 to SOF15, which hold the size; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC) are other segments
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})    # markers with no length field: TEM, RSTn, SOI
HEAD = 4096                 # bytes of a member read for its frame header; one that has it later is read whole
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
GAP = 1 << 20               # members closer together than io's 1 MiB blocks are read in one request ...
RUN = 64 << 20              # ... of at most this many bytes
PIECE = 4 << 20             # a nested zip is inflated into memory in pieces of this many bytes
HELD = 1 << 30              # bytes of inflated nested zips kept in memory; the zips of the path in use stay beyond it
LADDER = (64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768, 65536)   # a JPEG is at most 65535 a side
LISTED = 12                 # patterns an error lists
SEP = "::"

NOT_A_ZIP = "; every level of params.glob but the last chooses zips"

Size = tuple[int, int]      # (height, width)
Path = tuple[str, ...]      # a url, then one member name per zip level below it


def _sidecar(name: str) -> bool:
    """A file macOS's Archive Utility adds to a zip: the `__MACOSX/` tree of AppleDouble files (named as the files
    they belong to, `__MACOSX/120/._3186.jpg`), a Finder `.DS_Store`, or an AppleDouble file anywhere."""
    *folders, file = name.split("/")
    return "__MACOSX" in folders or file == ".DS_Store" or file.startswith("._")


def _nested(url: str) -> int:
    """The number of `::` in a url's path (not in an IPv6 host)."""
    return url.count(SEP, max(url.find("/", url.find("://") + 3), 0))


class _Held:
    """A zip's file with one run of its bytes held in memory, for zipfile to read through. `io` serves every read
    of a file it reads by range from 1 MiB blocks, so the many small reads that zipfile makes of a member are
    answered from one read of the run they lie in; a read outside the run goes to the file. A file on disk (a
    staged zip, one in the raw cache) is read as it is and holds nothing."""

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
    """One zip of a nested path: read through `io` (`file` is then what zipfile reads it through), or held in
    memory, inflated from the zip around it (`file` None, `size` its bytes)."""

    def __init__(self, name: str, zf: ZipFile, file: _Held | None, size: int):
        self.name, self.zip, self.file, self.size = name, zf, file, size
        # a name the directory lists twice is read as zipfile reads it, from its last entry
        self.members = {i.filename: i for i in zf.infolist() if not i.is_dir() and not _sidecar(i.filename)}

    def span(self, info: ZipInfo, data: int) -> tuple[int, int]:
        """The bytes of the zip that hold `info`'s local header and the first `data` bytes of its data."""
        return info.header_offset, info.header_offset + 30 + len(info.filename.encode()) + SLACK + data

    def hold(self, start: int, end: int) -> None:
        if self.file is not None:
            self.file.hold(start, end)

    def drop(self) -> None:
        if self.file is not None:
            self.file.drop()

    def read(self, member: str) -> bytes:
        """A member whole: zipfile inflates it and checks its CRC."""
        info = self.members[member]
        self.hold(*self.span(info, info.compress_size))
        try:
            return self.zip.read(info)
        finally:
            self.drop()

    def inflate(self, member: str) -> BytesIO:
        """A member whole, as a file in memory: a nested zip, which may be gigabytes, so it is inflated piece by
        piece into the one buffer that holds it. zipfile checks its CRC as the last piece is read."""
        info, out = self.members[member], BytesIO()
        if self.file is not None and info.compress_size <= RUN:
            self.hold(*self.span(info, info.compress_size))
        try:
            with self.zip.open(info) as f:
                while piece := f.read(PIECE):
                    out.write(piece)
        finally:
            self.drop()
        return out


class Image(NamedTuple):
    """One z plane: a file by its nested path, and what its frame header states."""
    path: Path
    h: int
    w: int
    components: int

    @property
    def name(self) -> str:
        return SEP.join(self.path)

    @property
    def member(self) -> str:
        """The name without the url of the outermost zip, which is long and the same for every image."""
        return SEP.join((*self.path[0].split(SEP)[1:], *self.path[1:]))


class _Zips:
    """The zips of one job, by nested path, and the images found in them. The zips `io` reads stay open; the ones
    inflated in memory are kept while they are no more than HELD bytes together, the largest let go first, and
    inflated again when a read comes back to one that was let go."""

    def __init__(self, io: IO):
        # not the io itself: _JOBS would then keep its key, and the job's open files, alive
        self._io: Callable[[], IO | None]
        try:
            self._io = ref(io)
        except TypeError:       # an io that takes no weak reference is kept
            self._io = lambda: io
        self._through_io: dict[Path, _Zip] = {}
        self._memory: dict[Path, _Zip] = {}
        self.frames: dict[tuple[str, str], list[Image]] = {}       # (url, glob) -> the images, in path order
        self.lock = threading.RLock()

    def zip(self, path: Path) -> _Zip:
        with self.lock:
            if len(path) == 1 or (len(path) == 2 and not _nested(path[0])):
                if path not in self._through_io:
                    self._through_io[path] = self._open(path)
                return self._through_io[path]
            if path in self._memory:
                return self._memory[path]
            above = self.zip(path[:-1])
            if path[-1] not in above.members:
                raise KeyError(f"{above.name} has no member {path[-1]!r}")
            # room for it first: the largest go first (a zip of zips is only the way to the zips in it, which
            # are kept without it), but never a zip of the path being opened
            size = above.members[path[-1]].file_size
            for old in sorted(self._memory, key=lambda q: -self._memory[q].size):
                if size + sum(m.size for m in self._memory.values()) <= HELD:
                    break
                if old != path[:len(old)]:
                    del self._memory[old]
            data = above.inflate(path[-1])
            try:
                z = _Zip(SEP.join(path), ZipFile(data), None, size)
            except BadZipFile as e:
                raise ValueError(f"{SEP.join(path)} is not a zip ({e}){NOT_A_ZIP}") from None
            self._memory[path] = z
            return z

    def _open(self, path: Path) -> _Zip:
        """A zip `io` can address, by range when it can be (a plain URL, a stored member; `io` reads a zip that
        is in the raw cache in place) and staged whole when it cannot (a deflated member, a server without
        Range)."""
        url, io = SEP.join(path), self._io()
        if io is None:
            raise RuntimeError(f"the job's io is gone; {url} cannot be opened")
        try:
            try:                # a server that ignores Range says so at the first read, of the zip's directory
                file = _Held(io.open(url))
                zf = ZipFile(file)              # zipfile needs seek, tell and read of its file, no more
            except NeedsFetch:
                file = _Held(open(io.fetch(url), "rb"))
                zf = ZipFile(file)
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}){NOT_A_ZIP * (len(path) > 1)}") from None
        return _Zip(url, zf, file, 0)


_JOBS: "WeakKeyDictionary[IO, _Zips]" = WeakKeyDictionary()     # one _Zips per job's io, shared by its arrays
_JOBS_LOCK = threading.Lock()


def _zips(io: IO) -> _Zips:
    with _JOBS_LOCK:
        try:
            if io not in _JOBS:
                _JOBS[io] = _Zips(io)
            return _JOBS[io]
        except TypeError:       # an io that cannot be a weak key or is not hashable: nothing is shared
            return _Zips(io)


def _frame(head: bytes, name: str) -> tuple[int, int, int] | None:
    """(height, width, components) from a JPEG's frame header (SOFn), walking the segments before it; None when
    `head`, the start of the file, ends before the header does. Nothing is decoded."""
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
            if bits != 8 or n not in (1, 3):
                raise ValueError(f"{name}: a {bits} bit JPEG with {n} components; this snippet reads 8 bit JPEGs "
                                 "with three components (colour) or one (grey, given as R = G = B)")
            return h, w, n
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{name}: the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(head[pos + 2:pos + 4], "big")
    return None


def _frames(z: _Zip, path: Path, names: list[str]) -> list[Image]:
    """Each of the members `names` of the zip at `path` with the (height, width, components) of its frame header,
    from the first HEAD bytes of its data (the whole member where the frame header lies later, behind an EXIF
    block or a colour profile). In a zip read by range, members that lie close together are read in one piece: a
    request for a long run is cheaper than one per member."""
    infos = [z.members[n] for n in names]
    spans = {i.filename: z.span(i, HEAD) for i in infos}
    frames: dict[str, tuple[int, int, int]] = {}
    order = sorted(infos, key=lambda i: i.header_offset)
    k = 0
    while k < len(order):
        start, end = spans[order[k].filename]
        j = k + 1
        while j < len(order) and order[j].header_offset - end < GAP and order[j].header_offset - start < RUN:
            end, j = max(end, spans[order[j].filename][1]), j + 1
        z.hold(start, end)
        try:
            for info in order[k:j]:
                name = f"{z.name}{SEP}{info.filename}"
                with z.zip.open(info) as member:    # zipfile reads the local header and inflates the member
                    frame = _frame(member.read(HEAD), name)
                if frame is None and info.file_size > HEAD:
                    frame = _frame(z.zip.read(info), name)
                if frame is None:
                    raise ValueError(f"{name}: the JPEG ends after {info.file_size} bytes, before a frame header "
                                     "(SOF)")
                frames[info.filename] = frame
        finally:
            z.drop()
        k = j
    return [Image((*path, n), *frames[n]) for n in names]


def _walk(zips: _Zips, path: Path, levels: list[str]) -> list[Image]:
    """The images that the patterns `levels` choose below the zip at `path`: the first pattern over its members,
    which are the images when it is the last one and zips to go on in otherwise. In order of the nested path,
    names compared as strings level by level."""
    z = zips.zip(path)
    names = sorted(n for n in z.members if fnmatchcase(n, levels[0]))
    if len(levels) == 1:
        return _frames(z, path, names)
    return [image for n in names for image in _walk(zips, (*path, n), levels[1:])]


def _offers(zips: _Zips, url: str) -> str:
    """What the zip at `url` offers a glob, for an error message: every file in it and in the zips nested in it
    (members named `.zip`, to any depth; macOS sidecars left out), as patterns that can be given as params.glob,
    each with its number of files and a first file. The patterns name each file's folders, its extension and
    the zips it lies in; where that makes more than LISTED patterns, the zips' names are written `*`, and then
    the folders' too."""
    files: list[Path] = []      # the nested path of every file, without the url

    def descend(path: Path) -> None:
        z = zips.zip(path)
        for n in sorted(z.members):
            if n.lower().endswith(".zip"):
                try:
                    descend((*path, n))
                    continue
                except ValueError:      # named .zip, but not one: a file like any other
                    pass
            files.append((*path[1:], n))

    def pattern(file: Path, wild: int) -> str:
        levels = []
        for depth, name in enumerate(file):
            *folders, base = name.split("/")
            ext = "." + base.rpartition(".")[2] if "." in base.strip(".") else ""
            if depth == len(file) - 1 or wild >= 1:
                base = "*" + ext
            if wild >= 2:
                folders = ["*"] * len(folders)
            levels.append("/".join([*folders, base]))
        return SEP.join(levels)

    descend((url,))
    if not files:
        return "no file (macOS sidecars left out)"
    for wild in (0, 1, 2):
        found: dict[str, list[Path]] = {}
        for file in files:
            found.setdefault(pattern(file, wild), []).append(file)
        if len(found) <= LISTED:
            break
    lines = []
    for glob, matched in sorted(found.items(), key=lambda kv: (kv[0].count(SEP), kv[0])):
        inner = len({f[:-1] for f in matched})
        lines.append(f"'{glob}' ({len(matched)} file{'s' * (len(matched) > 1)}"
                     f"{f' in {inner} zips' * (inner > 1)}; e.g. {SEP.join(matched[0])})")
    return ("; ".join(lines[:LISTED]) + (f"; ... ({len(lines)} patterns)" if len(lines) > LISTED else "")
            + f" ('{SEP}' goes into a nested zip; macOS sidecars left out)")


def _fill_share(images: list[Image], canvas: Size) -> str:
    """The share of an array's pixels that would be fill, were `images` its planes on `canvas`."""
    return f"{1 - sum(i.h * i.w for i in images) / (len(images) * canvas[0] * canvas[1]):.0%}"


def _sizes(images: list[Image]) -> str:
    """What the images offer a canvas: the range of their heights and widths, how many fit each square, how many
    are of each size class, and the smallest canvas that holds them all with its share of fill."""
    tall, wide = max(images, key=lambda i: i.h), max(images, key=lambda i: i.w)
    fits = []
    for s in LADDER:
        n = sum(i.h <= s and i.w <= s for i in images)
        if n:
            fits.append(f"{n} fit {s}x{s}")
        if n == len(images):
            break
    step = Counter((next(s for s in LADDER if i.h <= s), next(s for s in LADDER if i.w <= s)) for i in images)
    classes = ", ".join(f"[{h}, {w}] {n}" for (h, w), n in sorted(step.items()))
    return (f"the {len(images)} images are {min(i.h for i in images)} to {tall.h} pixels high and "
            f"{min(i.w for i in images)} to {wide.w} wide (height x width; {', '.join(fits)}); the tallest is "
            f"{tall.member} ({tall.h}x{tall.w}), the widest {wide.member} ({wide.h}x{wide.w}). Counted by the "
            f"smallest [height, width] of 64, 128, 256, ... that holds each, the size classes are: {classes}. The "
            f"smallest canvas that holds them all is canvas: [{tall.h}, {wide.w}], of which "
            f"{_fill_share(images, (tall.h, wide.w))} would be fill")


CLASSES = ("An array whose planes are mostly fill gives crops without an image: where the share of fill is high, "
           "bind one array per size class instead, e.g. canvas: [H, W], skip_fitting: [[H/2, W], [H, W/2]], "
           "skip_larger: true for the images counted under [H, W] (higher than H/2 and wider than W/2), with one "
           "skip_fitting size where the class has no smaller one on that side")


class _Planes:
    """One file per z plane, each in the centre of a canvas of `fill`, red, green and blue along c. A file is
    decoded when a region that meets it is read; the last one decoded is kept, so the channels and the patches of
    one image cost one decoding."""
    axes = "zcyx"
    dtype = np.dtype("uint8")
    access = "plane"            # one file per z plane: a y/x region that meets the image costs decoding it whole
    voxel_size_nm = None        # a JPEG's JFIF density is a print size, not a pixel size

    def __init__(self, io: IO, zips: _Zips, images: list[Image], canvas: Size, fill: int):
        self._io = io           # kept with the array: the zips are read through it for as long as planes are
        self._zips, self._images, self._canvas, self._fill = zips, images, canvas, fill
        self.shape = (len(images), 3, *canvas)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise KeyError(f"the region names {sorted(set(region) - set(self.axes))}; the axes are {self.axes}")
        z, c, y, x = (region.get(axis, slice(None)) for axis in self.axes)
        if not isinstance(z, slice):
            return self._plane(range(len(self._images))[z], c, y, x)   # IndexError when out of range, like numpy
        planes = [self._plane(k, c, y, x) for k in range(len(self._images))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.uint8(0), self.shape[1:])[c, y, x].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, c: int | slice, y: int | slice, x: int | slice) -> np.ndarray:
        """The region (c, y, x) of plane k: file k's pixels where the region meets them, fill elsewhere."""
        (H, W), image = self._canvas, self._images[k]
        top, left = (H - image.h) // 2, (W - image.w) // 2
        cs, ys, xs = np.arange(3)[c], np.arange(H)[y], np.arange(W)[x]     # the channels, rows, columns asked for
        chans, rows, cols = np.atleast_1d(cs), np.atleast_1d(ys), np.atleast_1d(xs)
        on_y, on_x = (rows >= top) & (rows < top + image.h), (cols >= left) & (cols < left + image.w)
        out = np.full((len(chans), len(rows), len(cols)), self._fill, self.dtype)
        if len(chans) and on_y.any() and on_x.any():
            pixels = self._decoded(k)[np.ix_(rows[on_y] - top, cols[on_x] - left, chans)]      # (y, x, c)
            out[np.ix_(np.arange(len(chans)), np.flatnonzero(on_y), np.flatnonzero(on_x))] = np.moveaxis(pixels, 2, 0)
        return out[tuple(0 if np.ndim(asked) == 0 else slice(None) for asked in (cs, ys, xs))]

    def _decoded(self, k: int) -> np.ndarray:
        """File k decoded, (h, w, 3) RGB: a three-component JPEG's samples, or a grey JPEG's as R = G = B."""
        if self._last is None or self._last[0] != k:
            self._last = None                   # the image kept is let go before the next is decoded
            image = self._images[k]
            with self._zips.lock:               # the zips above the file, inflated again if they were let go
                data = self._zips.zip(image.path[:-1]).read(image.path[-1])
            if data[:2] != SOI:
                raise ValueError(f"{image.name} is not a JPEG (starts {data[:4]!r})")
            a = np.asarray(imagecodecs.jpeg_decode(data))
            stated = (image.h, image.w) if image.components == 1 else (image.h, image.w, 3)
            if a.dtype != self.dtype or a.shape != stated:
                raise ValueError(f"{image.name}: decoded as {a.dtype} {a.shape}, but its frame header gives "
                                 f"{image.h}x{image.w} (height x width) with {image.components} components of 8 "
                                 "bits")
            if a.ndim == 2:                     # grey: the same value in R, G and B
                a = np.broadcast_to(a[:, :, None], (*a.shape, 3))
            self._last = (k, a)
        return self._last[1]


def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


GLOB = ("the pattern of the images below the zip a url names, one fnmatch pattern per zip level, the levels "
        f"separated by '{SEP}', such as '*.zip{SEP}*.zip{SEP}*.jpg' for the JPEGs in the zips in the zips of the "
        "url's zip, or 'set/*.jpg' for images in the url's zip itself")


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, canvas, fill, count = p.get("glob"), p.get("canvas"), p.get("fill", 0), p.get("count")
    skip_larger, skip_fitting = p.get("skip_larger", False), p.get("skip_fitting")
    if glob is not None and (not isinstance(glob, str) or not all(glob.split(SEP))):
        raise ValueError(f"params.glob must be {GLOB}; got {glob!r}")
    if canvas is not None and not _size(canvas):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if _size(skip_fitting):
        skip_fitting = [skip_fitting]
    if skip_fitting is not None and not (isinstance(skip_fitting, list) and skip_fitting
                                         and all(_size(s) for s in skip_fitting)):
        raise ValueError("params.skip_fitting must be [height, width], two positive whole numbers, or a list of "
                         f"such sizes [[height, width], ...], got {p.get('skip_fitting')!r}")
    if not isinstance(fill, int) or isinstance(fill, bool) or not 0 <= fill <= 255:
        raise ValueError(f"params.fill must be a whole number from 0 to 255, got {fill!r}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if not isinstance(skip_larger, bool):
        raise ValueError(f"params.skip_larger must be true or false, got {skip_larger!r}")
    for url in src.urls:
        if _nested(url) > 1:
            raise ValueError(f"{url}: a url names a zip that io can address, a plain zip url or <outer zip url>"
                             f"{SEP}<inner zip member> (at most one '{SEP}'); the zip levels below it go in "
                             f"params.glob, {GLOB}")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls:
        raise ValueError("the urls match no zip")
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")

    zips = _zips(io)
    found: list[Image] = []
    with zips.lock:
        for url in urls:
            if glob is None:
                raise ValueError(f"params.glob is required: {GLOB}. {url} has {_offers(zips, url)}")
            if (url, glob) not in zips.frames:
                images = _walk(zips, (url,), glob.split(SEP))
                if not images:
                    raise ValueError(f"no file in {url} matches params.glob {glob!r}; it has "
                                     f"{_offers(zips, url)}")
                zips.frames[url, glob] = images
            found += zips.frames[url, glob]

    rest = found
    left = ""               # what skip_fitting left out, for the errors below
    if skip_fitting is not None:
        rest = [i for i in found if not any(i.h <= s[0] and i.w <= s[1] for s in skip_fitting)]
        fitting = " or ".join(f"{s[0]}x{s[1]}" for s in skip_fitting)
        left = (f"; of the {len(found)} images the glob matches, {len(found) - len(rest)} fit params.skip_fitting "
                f"{fitting} and are left out")
        if not rest:
            raise ValueError(f"no image is left: all fit params.skip_fitting {fitting}; {_sizes(found)}")
    if canvas is None:
        raise ValueError(f"params.canvas is required: [height, width] of every plane; {_sizes(rest)}{left}. "
                         f"Images larger than the canvas raise, or are left out with skip_larger: true. {CLASSES}")
    H, W = canvas
    larger = [i for i in rest if i.h > H or i.w > W]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of the images are larger than params.canvas {H}x{W}, e.g. "
                         f"{larger[0].name} ({larger[0].h}x{larger[0].w}); {_sizes(rest)}{left}. Nothing is "
                         "cropped: give a canvas that holds them, or skip_larger: true to leave them out of the "
                         f"array. {CLASSES}")
    chosen = [i for i in rest if i.h <= H and i.w <= W]
    if not chosen:
        raise ValueError(f"no image is left: all {len(larger)} are larger than params.canvas {H}x{W}; "
                         f"{_sizes(rest)}{left}")
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but the urls, params.glob and the size params choose "
                         f"{len(chosen)} images (of {len(found)} the glob matches; on canvas {H}x{W} "
                         f"{_fill_share(chosen, (H, W))} of the array is fill)")
    return _Planes(io, zips, chosen, (H, W), fill)
