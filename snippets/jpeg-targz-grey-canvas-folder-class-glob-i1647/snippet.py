"""Grey (one-component) 8 bit JPEG images of differing height and width, members of a gzip-compressed tar
archive chosen by a glob over their names, one image per z plane (`zyx`, uint8); and, with `params.classes`, the
class of each of those images as a label on the same planes (`zyx`, uint8): the id that `classes` gives the folder
the image lies in, over the image's own height x width.

An array has one shape, so every plane is `params.canvas` (height, width). An image's pixels sit unchanged in the
centre of its plane, at row (height - h) // 2 and column (width - w) // 2, and the rest of the plane is
`params.fill` (0 unless given). Nothing is cropped or resampled. The label is opened with the images' url,
`members`, `count`, `canvas`, `skip_larger`, `skip_fitting` and `planes`: both forms choose, order and place the
images in the same code, so plane k of the label is the class of plane k of the images, the id on the rows and
columns the image holds and 0 on the fill.

A tar.gz has no index and cannot be read by range, so the archive is inflated from its first byte once, at open:
the compressed bytes come through `io.open` (range requests, cached in blocks, counted against the job's cap) up
to the last member wanted (`count`) or the archive's end. That pass reads the JPEG frame header (SOF) of every
member the glob matches, so the heights and widths are known before any pixel is decoded: images that do not fit
the canvas raise there or are left out (`skip_larger`), images that fit a smaller size can be left to another
array (`skip_fitting`), and an error says what folders the archive has and what sizes the images have. A member
named `._*` that holds a macOS AppleDouble record (the sidecar macOS tar writes beside every file, under the
file's own name and extension) is never an image. The pass keeps no pixels. It keeps, for each image, a copy of
the inflater's state at the 1 MiB step of the archive the member starts in; `read` re-enters the stream there, so
a plane costs its own member and at most 1 MiB of compressed bytes before it, from the block cache, not the
archive again. A read of the label reads no byte."""
import tarfile
import weakref
import zlib
from collections import Counter
from fnmatch import fnmatchcase
from typing import Any, BinaryIO, Callable, NamedTuple, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "jpeg-targz-grey-canvas-folder-class-glob-i1647"
COLOUR = "jpeg-targz-colour-canvas-glob-i1077"    # reads three-component JPEGs, placed on the canvas as here
STEP = 1 << 20          # compressed bytes inflated at a time; the stream can be re-entered at each: io's cache block
SCAN_READ = 32 << 20    # the most compressed bytes asked of io at a time during the scan: four 8 MiB range requests
                        # side by side. The scan asks for 1 MiB first and doubles, so an early member stays cheap
TAR_READ = 16 << 10     # tarfile's stream buffer: it copies what is left of it at every read, and an archive of
                        # small members is read some five times a member, so a large one costs the scan its time
GLOB_CHARS = "*?["
GZIP = b"\x1f\x8b"
SOI = b"\xff\xd8"
APPLEDOUBLE = b"\x00\x05\x16\x07"       # the magic number of an AppleDouble file (a macOS ._* sidecar)
# the frame headers SOF0 to SOF15, which hold the size; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC) are other segments
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})    # markers with no length field: TEM, RSTn, SOI
HEAD = 2048             # bytes of a member read for its frame header; one that has it later is read whole
LADDER = (64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768, 65536)   # a JPEG is at most 65535 a side
FOLDERS_SHOWN = 400
CLASSES_SHOWN = 1000    # class folders an error lists: more than any mapping of ids 1 to 255 names one by one
T = TypeVar("T")

Size = tuple[int, int]  # (height, width)


class _Point(NamedTuple):
    """Where the gzip stream can be re-entered: `state` is the inflater before compressed byte `at`, with `out`
    bytes of the tar produced so far."""
    at: int
    out: int
    state: Any          # a zlib decompressobj; never fed, only copied


class _Member(NamedTuple):
    name: str
    offset: int         # of the member's data in the tar (the inflated stream)
    size: int
    point: _Point       # the last re-entry point at or before `offset`
    h: int
    w: int
    components: int     # 1 (grey) or 3 (colour), from the frame header


class _Scan(NamedTuple):
    """What one pass over the archive found."""
    members: list[_Member]              # the images whose names match the glob, in archive order
    folders: dict[str, Counter]         # every folder the pass saw, in archive order: its files by extension
    hidden: int                         # regular files whose names start with '.', which `folders` does not count
    sidecars: int                       # of those, the AppleDouble ._* members that the glob matched
    whole: bool                         # the pass reached the archive's end


class _Gunzip:
    """The inflated stream of a gzip file, read forward from its start or from a re-entry point. It inflates one
    STEP only when everything inflated so far has been handed out, so `point`, the state before the last step,
    never lies behind a byte the reader has not been given yet."""

    def __init__(self, raw: BinaryIO, url: str, point: _Point | None = None, most: int = STEP):
        self._raw, self._url, self._ask, self._most = raw, url, STEP, most  # compressed bytes asked of io next, at most
        self._d = point.state.copy() if point else zlib.decompressobj(31)
        self._at = point.at if point else 0             # compressed bytes inflated
        self._out = point.out if point else 0           # tar bytes produced
        self._block, self._used = b"", 0                # compressed bytes read from io, and how many are inflated
        self._buf = bytearray()                         # produced, not handed out yet
        self.point = point or _Point(0, 0, self._d.copy())
        raw.seek(self._at)

    def _step(self) -> bool:
        """Inflate the next STEP of compressed bytes into the buffer; False at the end of the file."""
        if self._used >= len(self._block):
            self._block, self._used = self._raw.read(self._ask), 0
            self._ask = min(2 * self._ask, self._most)
            if not self._block:
                return False
            if self._at == 0 and self._block[:2] != GZIP:
                raise ValueError(f"{self._url} is not a gzip stream (it starts {self._block[:8]!r}); {NAME} reads a "
                                 "gzip-compressed tar (.tar.gz, .tgz, or a .tar name on a gzip stream), not a plain "
                                 "tar, a zip or another compression")
        self.point = _Point(self._at, self._out, self._d.copy())
        data = memoryview(self._block)[self._used:self._used + STEP]
        self._used, self._at = self._used + len(data), self._at + len(data)
        got = self._d.decompress(data)
        while self._d.eof and self._d.unused_data.strip(b"\0"):     # a gzip file may be several streams, one after
            rest = self._d.unused_data                              # another; zero bytes behind the last are padding
            self._d = zlib.decompressobj(31)
            got += self._d.decompress(rest)
        self._out += len(got)
        self._buf += got
        return True

    def read(self, n: int) -> bytes:
        """Up to n bytes; fewer when the buffer holds fewer (the caller asks again), b"" at the end."""
        while not self._buf:
            if not self._step():
                return b""
        data = bytes(self._buf[:n])
        del self._buf[:n]
        return data

    def take(self, skip: int, n: int) -> bytes:
        """The n bytes that follow the next `skip` bytes."""
        out = bytearray()
        while len(out) < n:
            data = self.read(min(skip, STEP) if skip else n - len(out))
            if not data:
                raise ValueError(f"{self._url}: the archive ends {skip + n - len(out)} bytes before the member does")
            if skip:
                skip -= len(data)
            else:
                out += data
        return bytes(out)


def _archive(io: IO, url: str, work: Callable[[BinaryIO], T]) -> T:
    """`work` on the archive opened by range; on the whole file, staged once, when the server has no Range or
    Content-Length (NeedsFetch, which a server that ignores Range raises at the first read)."""
    try:
        with io.open(url) as raw:
            return work(raw)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as raw:
            return work(raw)


def _frame(head: bytes, name: str) -> tuple[int, int, int] | None:
    """(height, width, components) from a JPEG's frame header (SOFn), walking the segments before it; None when
    `head`, the start of the file, ends before the header does. Nothing is decoded."""
    if head[:2] != SOI:
        raise ValueError(f"{name} is not a JPEG (it starts {head[:8]!r}); params.members must match JPEG images only")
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
                raise ValueError(f"{name}: a {bits} bit JPEG with {n} components; {NAME} reads 8 bit JPEGs with "
                                 "one component (grey), and gives the class label of those with one or three")
            return h, w, n
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{name}: the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(head[pos + 2:pos + 4], "big")
    return None


def _scan_archive(io: IO, url: str, pattern: str | None, count: int | None) -> _Scan:
    """One pass over the archive: the regular members whose names match `pattern`, AppleDouble sidecars left out,
    with the size their JPEG frame header states; the first `count` of them or, when it is None, all (which reads
    the archive to its end)."""
    def scan(raw: BinaryIO) -> _Scan:
        members: list[_Member] = []
        folders: dict[str, Counter] = {}
        hidden = sidecars = 0
        whole = True
        gz = _Gunzip(raw, url, most=SCAN_READ)
        with tarfile.open(fileobj=gz, mode="r|", bufsize=TAR_READ) as tar:
            for info in tar:
                if not info.isreg():
                    continue
                folder, _, base = info.name.rpartition("/")
                if base.startswith("."):
                    hidden += 1
                else:
                    ext = "." + base.rpartition(".")[2].lower() if "." in base else "(no extension)"
                    folders.setdefault(folder + "/" if folder else "(top level)", Counter())[ext] += 1
                if pattern is None or not fnmatchcase(info.name, pattern):
                    continue
                point = gz.point        # before the member's first bytes are read, which may inflate a step more
                if point.out > info.offset_data:
                    raise RuntimeError(f"{info.name}: the stream was inflated past the member's start")
                data = tar.extractfile(info)
                head = data.read(HEAD) if info.size else b""
                if base.startswith("._") and head[:4] == APPLEDOUBLE:
                    sidecars += 1       # macOS metadata under the image's name, not an image
                    continue
                name = f"{url}: {info.name}"
                frame = _frame(head, name)
                if frame is None and info.size > HEAD:      # behind an EXIF block or a colour profile
                    frame = _frame(head + data.read(), name)
                if frame is None:
                    raise ValueError(f"{name}: the JPEG ends after {info.size} bytes, before a frame header (SOF)")
                members.append(_Member(info.name, info.offset_data, info.size, point, *frame))
                if len(members) == count:
                    whole = False       # what lies behind the count-th match was not read
                    break
        return _Scan(members, folders, hidden, sidecars, whole)

    return _archive(io, url, scan)


_SCANS: "weakref.WeakKeyDictionary[Any, dict[tuple[str, str | None, int | None], _Scan]]" = weakref.WeakKeyDictionary()


def _scanned(io: IO, url: str, pattern: str | None, count: int | None) -> _Scan:
    """The pass over the archive, made once for the arrays of one job (one `io`) that name the same url, members
    and count: the size classes of one archive. An `io` that cannot be a weak key is scanned for each array."""
    key = (url, pattern, count)
    try:
        known = _SCANS.setdefault(io, {})
    except TypeError:
        return _scan_archive(io, url, pattern, count)
    if key not in known:
        known[key] = _scan_archive(io, url, pattern, count)
    return known[key]


def _folders(scan: _Scan) -> str:
    """What the archive offers a glob and a count: its folders, in archive order, with the files directly in each
    by extension and, behind `/`, how many files of that extension the archive holds up to the folder's end.
    Every error that says it comes from a pass that read the archive to its end (no members, no match, or fewer
    than count)."""
    so_far: Counter = Counter()
    shown = []
    for folder, exts in scan.folders.items():
        so_far.update(exts)
        shown.append(f"{folder} ({', '.join(f'{n}/{so_far[ext]} {ext}' for ext, n in exts.most_common(4))})")
    return ("the archive's folders, in archive order, each with its files by extension as "
            "'<files in the folder>/<files of that extension in the archive up to this folder's end> .ext' (the "
            "second number is the count that stops the scan at the folder's end, for a glob that matches every "
            "file of that extension and an archive that stores a folder's files together): "
            + ("; ".join(shown[:FOLDERS_SHOWN]) or "no regular files")
            + (f"; ... ({len(shown)} folders)" if len(shown) > FOLDERS_SHOWN else "")
            + (f". Not counted: {scan.hidden} files whose names start with '.' (macOS ._* AppleDouble sidecars, "
               ".DS_Store), which are not images" if scan.hidden else ""))


def _fill_share(members: list[_Member], canvas: Size) -> str:
    """The share of an array's pixels that would be fill, were `members` its planes on `canvas`."""
    return f"{1 - sum(m.h * m.w for m in members) / (len(members) * canvas[0] * canvas[1]):.0%}"


def _sizes(members: list[_Member]) -> str:
    """What the images offer a canvas: the range of their heights and widths, how many fit each square, how many
    are of each size class, and the smallest canvas that holds them all with its share of fill."""
    tall, wide = max(members, key=lambda m: m.h), max(members, key=lambda m: m.w)
    fits = []
    for s in LADDER:
        n = sum(m.h <= s and m.w <= s for m in members)
        if n:
            fits.append(f"{n} fit {s}x{s}")
        if n == len(members):
            break
    step = Counter((next(s for s in LADDER if m.h <= s), next(s for s in LADDER if m.w <= s)) for m in members)
    classes = ", ".join(f"[{h}, {w}] {n}" for (h, w), n in sorted(step.items()))
    return (f"the {len(members)} images are {min(m.h for m in members)} to {tall.h} pixels high and "
            f"{min(m.w for m in members)} to {wide.w} wide (height x width; {', '.join(fits)}); the tallest is "
            f"{tall.name} ({tall.h}x{tall.w}), the widest {wide.name} ({wide.h}x{wide.w}). Counted by the "
            f"smallest [height, width] of 64, 128, 256, ... that holds each, the size classes are: {classes}. The "
            f"smallest canvas that holds them all is canvas: [{tall.h}, {wide.w}], of which "
            f"{_fill_share(members, (tall.h, wide.w))} would be fill")


CLASSES = ("An array whose planes are mostly fill gives crops without an image: where the share of fill is high, "
           "bind one array per size class instead, all with the same url, members and count (they share one pass "
           "over the archive), e.g. canvas: [256, 256], skip_fitting: [128, 128], skip_larger: true for the images "
           "that fit 256x256 and not 128x128")


def _cut(canvas: Size, m: _Member, y: int | slice, x: int | slice) -> tuple[tuple, tuple, tuple, tuple]:
    """Where the region (y, x) of a plane of `canvas` meets the image of member `m`, which lies in its centre:
    the shape of the region as numpy cuts it (an IndexError when out of range), the index that gives that shape
    from a (rows, columns) array, the np.ix_ of the region's rows and columns that lie on the image, and the
    np.ix_ of the image's rows and columns they are."""
    (H, W), top, left = canvas, (canvas[0] - m.h) // 2, (canvas[1] - m.w) // 2
    ys, xs = np.arange(H)[y], np.arange(W)[x]                  # the rows and columns asked for
    rows, cols = np.atleast_1d(ys), np.atleast_1d(xs)
    on_y, on_x = (rows >= top) & (rows < top + m.h), (cols >= left) & (cols < left + m.w)
    squeeze = tuple(0 if np.ndim(asked) == 0 else slice(None) for asked in (ys, xs))
    return ((len(rows), len(cols)), squeeze, np.ix_(np.flatnonzero(on_y), np.flatnonzero(on_x)),
            np.ix_(rows[on_y] - top, cols[on_x] - left))


class _Stack:
    """One member per z plane, each in the centre of a canvas. `_plane` gives the region (y, x) of plane k."""
    axes = "zyx"
    dtype = np.dtype("uint8")
    voxel_size_nm = None        # a JPEG's JFIF density is a print size, not a pixel size

    def __init__(self, members: list[_Member], canvas: Size):
        self._members, self._canvas = members, canvas
        self.shape = (len(members), *canvas)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise KeyError(f"the region names {sorted(set(region) - set(self.axes))}; the axes are {self.axes}")
        z, y, x = (region.get(axis, slice(None)) for axis in self.axes)
        if not isinstance(z, slice):
            return self._plane(range(len(self._members))[z], y, x)     # IndexError when out of range, like numpy
        planes = [self._plane(k, y, x) for k in range(len(self._members))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.uint8(0), self.shape[1:])[y, x].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        raise NotImplementedError


class _Planes(_Stack):
    """The images: member k's pixels in the centre of plane k, `fill` around them. A member is inflated and
    decoded when a region that meets it is read; the last one decoded is kept, so the patches of one image cost
    one decoding."""
    access = "plane"            # one member per z plane: a y/x region that meets the image costs decoding it whole

    def __init__(self, io: IO, url: str, members: list[_Member], canvas: Size, fill: int):
        super().__init__(members, canvas)
        self._io, self._url, self._fill = io, url, fill
        self._last: tuple[int, np.ndarray] | None = None

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        shape, squeeze, on_plane, on_image = _cut(self._canvas, self._members[k], y, x)
        out = np.full(shape, self._fill, self.dtype)
        if on_plane[0].size and on_plane[1].size:       # a region on the fill alone reads nothing
            out[on_plane] = self._decoded(k)[on_image]
        return out[squeeze]

    def _decoded(self, k: int) -> np.ndarray:
        """Member k decoded, (h, w): a one-component JPEG's samples."""
        if self._last is None or self._last[0] != k:
            self._last = None                   # the image kept is let go before the next is decoded
            m = self._members[k]
            name = f"{self._url}: {m.name}"
            data = _archive(self._io, self._url,
                            lambda raw: _Gunzip(raw, self._url, m.point).take(m.offset - m.point.out, m.size))
            if data[:2] != SOI:
                raise ValueError(f"{name} is not a JPEG (it starts {data[:8]!r})")
            a = np.asarray(imagecodecs.jpeg_decode(data))
            if a.dtype != self.dtype or a.shape != (m.h, m.w):
                raise ValueError(f"{name}: decoded as {a.dtype} {a.shape}, but its frame header gives {m.h}x{m.w} "
                                 "(height x width) with one component of 8 bits")
            self._last = (k, a)
        return self._last[1]


class _Classes(_Stack):
    """The images' class label: plane k holds member k's class id on the rows and columns the image holds on the
    images' plane k, and 0 on the fill. The members and their sizes are the scan's, which read every frame header
    at open: a read of the label reads no byte."""
    access = "plane"            # one member per z plane, as the images it pairs with

    def __init__(self, members: list[_Member], canvas: Size, ids: list[int]):
        super().__init__(members, canvas)
        self._ids = ids         # the class id of each plane

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        shape, squeeze, on_plane, _ = _cut(self._canvas, self._members[k], y, x)
        out = np.zeros(shape, self.dtype)
        out[on_plane] = self._ids[k]
        return out[squeeze]


def _class(name: str) -> str:
    """The folder that holds a member directly, the last of its path: 'copepod' for 'lib/copepod/a.jpg'; '' for a
    member at the top level of the archive."""
    return name.rpartition("/")[0].rpartition("/")[2]


def _class_ids(value: object) -> dict[str, int]:
    """params.classes as folder name -> id. YAML reads a folder named 0 or 12 as a number: it is taken as the
    name '0' or '12'. An empty mapping is taken, and open then says which folders the images lie in."""
    if not (isinstance(value, dict) and all(
            (isinstance(k, str) or _whole(k, 0)) and _whole(v, 1) and v <= 255 for k, v in value.items())):
        raise ValueError("params.classes must map folder names to class ids from 1 to 255 (0 is 'no class', the "
                         f"value of the plane outside the image), such as {{copepod: 1, detritus: 2}}, got {value!r}")
    classes = {str(k): v for k, v in value.items()}
    if len(classes) != len(value):
        raise ValueError(f"params.classes names a folder twice, as a number and as text: {value!r}")
    return classes


def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def _whole(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    pattern, count, canvas, planes = p.get("members"), p.get("count"), p.get("canvas"), p.get("planes")
    fill, skip_larger, skip_fitting = p.get("fill", 0), p.get("skip_larger", False), p.get("skip_fitting")
    classes = _class_ids(p["classes"]) if "classes" in p else None
    if classes is not None and "fill" in p:
        raise ValueError("params.fill is the images'; with params.classes the array is their class label, which is "
                         "0 outside the image whatever the images' fill is: leave fill out of the label")
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the members of one archive, got {len(src.urls)} urls; bind one array per "
                         "archive")
    url = src.urls[0]
    if pattern is not None and (not isinstance(pattern, str) or not pattern):
        raise ValueError("params.members must be a member name or a glob over member names such as "
                         f"'imgs/*/*.jpg', got {pattern!r}")
    for key, value in (("count", count), ("planes", planes)):
        if value is not None and not _whole(value, 1):
            raise ValueError(f"params.{key} must be a positive whole number, got {value!r}")
    if canvas is not None and not _size(canvas):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if _size(skip_fitting):
        skip_fitting = [skip_fitting]
    if skip_fitting is not None and not (isinstance(skip_fitting, list) and skip_fitting
                                         and all(_size(s) for s in skip_fitting)):
        raise ValueError("params.skip_fitting must be [height, width], two positive whole numbers, or a list of "
                         f"such sizes [[height, width], ...], got {p.get('skip_fitting')!r}")
    if not _whole(fill, 0) or fill > 255:
        raise ValueError(f"params.fill must be a whole number from 0 to 255, got {fill!r}")
    if not isinstance(skip_larger, bool):
        raise ValueError(f"params.skip_larger must be true or false, got {skip_larger!r}")
    if pattern is not None and count is None and not any(ch in pattern for ch in GLOB_CHARS):
        count = 1               # a plain name is one member: the scan stops at it

    scan = _scanned(io, url, pattern, count)
    if pattern is None:
        raise ValueError("params.members is required: a glob over the member names of the images, such as "
                         f"'imgs/*/*.jpg' or one folder's 'imgs/<folder>/*.jpg'; {url}: {_folders(scan)}")
    found = scan.members
    skipped = (f" ({scan.sidecars} more members match it and are macOS AppleDouble ._* sidecars, never images)"
               if scan.sidecars else "")
    if not found:
        raise ValueError(f"no image of {url} matches params.members {pattern!r}{skipped}; {_folders(scan)}")
    if count is not None and len(found) < count:
        raise ValueError(f"{url}: {len(found)} images match params.members {pattern!r}{skipped}, params.count says "
                         f"{count}; {_folders(scan)}")
    by_name: dict[str, _Member] = {}
    for m in found:
        if m.name in by_name:
            raise ValueError(f"{url} holds the member {m.name!r} twice; the plane order would be arbitrary")
        by_name[m.name] = m
    found = [by_name[name] for name in sorted(by_name)]

    part = "" if scan.whole else (f"; these are the first {len(found)} matches in archive order (params.count), "
                                  "not the whole archive")
    rest = found
    if skip_fitting is not None:
        rest = [m for m in found if not any(m.h <= s[0] and m.w <= s[1] for s in skip_fitting)]
        fitting = " or ".join(f"{s[0]}x{s[1]}" for s in skip_fitting)
        part += (f"; of the {len(found)} images the glob matches, {len(found) - len(rest)} fit params.skip_fitting "
                 f"{fitting} and are left out")
        if not rest:
            raise ValueError(f"no image is left: all fit params.skip_fitting {fitting}; {_sizes(found)}")
    if canvas is None:
        raise ValueError(f"params.canvas is required: [height, width] of every plane; {_sizes(rest)}{part}. "
                         f"Images larger than the canvas raise, or are left out with skip_larger: true. {CLASSES}")
    H, W = canvas
    larger = [m for m in rest if m.h > H or m.w > W]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of the images are larger than params.canvas {H}x{W}, e.g. "
                         f"{larger[0].name} ({larger[0].h}x{larger[0].w}); {_sizes(rest)}{part}. Nothing is "
                         "cropped: give a canvas that holds them, or skip_larger: true to leave them out of the "
                         f"array. {CLASSES}")
    chosen = [m for m in rest if m.h <= H and m.w <= W]
    if not chosen:
        raise ValueError(f"no image is left: all {len(larger)} are larger than params.canvas {H}x{W}; "
                         f"{_sizes(rest)}{part}")
    if planes is not None and planes != len(chosen):
        raise ValueError(f"params.planes is {planes}, but params.members, count and the size params choose "
                         f"{len(chosen)} images (of {len(found)} the glob matches; on canvas {H}x{W} "
                         f"{_fill_share(chosen, (H, W))} of the array is fill)")
    if classes is None:
        colour = [m for m in chosen if m.components != 1]
        if colour:
            raise ValueError(f"{len(colour)} of the {len(chosen)} images have three components (colour), e.g. "
                             f"{colour[0].name}; {NAME} gives one-component (grey) JPEGs as they are (zyx) and "
                             f"converts nothing. Read colour images with {COLOUR}, which chooses, orders and "
                             "places the images as this snippet does, and pair this snippet's label with it "
                             "(params.classes, with the same url, members, count, canvas, skip_larger, "
                             "skip_fitting and planes)")
        return _Planes(io, url, chosen, (H, W), fill)
    held, here = Counter(_class(m.name) for m in found), Counter(_class(m.name) for m in chosen)
    missing = sorted(set(here) - set(classes))
    if missing:
        folders = [f"{folder or '(the top level of the archive)'!r} ({here[folder]}/{n})"
                   for folder, n in sorted(held.items())]
        raise ValueError(f"params.classes gives no id to {len(missing)} of the {len(here)} folders that hold this "
                         f"array's images, e.g. {missing[0] or '(the top level of the archive)'!r}. The folder "
                         "that holds an image directly (the last of its path) is its class. The "
                         f"{len(found)} images that params.members {pattern!r} matches in {url}{part} lie in "
                         f"{len(held)} folders, here in name order, each with '(<images in this array>/<images "
                         f"the glob matches>)': {', '.join(folders[:CLASSES_SHOWN])}"
                         + (f", ... ({len(folders)} folders)" if len(folders) > CLASSES_SHOWN else "")
                         + f". params.classes names {sorted(classes)}. Give each folder that holds an image of "
                         "this array an id from 1 to 255 (two folders may share one; names no image lies in are "
                         "ignored), the same mapping on every label of the archive")
    return _Classes(chosen, (H, W), [classes[_class(m.name)] for m in chosen])
