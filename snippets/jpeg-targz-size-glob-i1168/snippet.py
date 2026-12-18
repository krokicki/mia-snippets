"""Colour 8 bit JPEG images of one height and width, members of a gzip-compressed tar archive chosen by a glob
over their names, one image per z plane with red, green and blue as the c axis (`zcyx`, uint8).

An archive may hold images of several sizes under one glob. An array has one shape, so `params.size` (height,
width) chooses the images of one size and the binding has one array per size: every plane is a file's pixels as
decoded, and nothing is padded, cropped or resampled. `params.channels` chooses which of the file's R, G and B
samples the c axis holds, for files that carry fewer than three channels of data in them.

A tar.gz has no index and cannot be read by range, so the archive is inflated from its first byte once, at open:
the compressed bytes come through `io.open` (range requests, cached in blocks, counted against the job's cap) up
to the last member wanted (`count`) or the archive's end. That pass reads the JPEG frame header (SOF) of every
member the glob matches, so the heights and widths are known before any pixel is decoded: where the images differ
in size and no `size` is given, the error states each size with the number of images that have it, and with it
the archive's folders and their file counts. A member named `._*` that holds a macOS AppleDouble record (the
sidecar macOS tar writes beside every file, under the file's own name and extension) is never an image. The pass
keeps no pixels. It keeps, for each image, a copy of the inflater's state at the 1 MiB step of the archive the
member starts in; `read` re-enters the stream there, so a plane costs its own member and at most 1 MiB of
compressed bytes before it, from the block cache, not the archive again."""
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

NAME = "jpeg-targz-size-glob-i1168"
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
FOLDERS_SHOWN = 400
SIZES_SHOWN = 40        # the most sizes an error lists, the most frequent first
SAMPLES = "0 (R, red), 1 (G, green), 2 (B, blue)"   # what a JPEG of three components offers params.channels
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
    components: int     # 3 (colour) or 1 (grey), from the frame header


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
                                 "three components (colour) or one (grey, given as R = G = B)")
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
    and count: the sizes of one archive. An `io` that cannot be a weak key is scanned for each array."""
    key = (url, pattern, count)
    try:
        known = _SCANS.setdefault(io, {})
    except TypeError:
        return _scan_archive(io, url, pattern, count)
    if key not in known:
        known[key] = _scan_archive(io, url, pattern, count)
    return known[key]


def _folders(scan: _Scan) -> str:
    """What the archive offers a glob and a count: the folders the pass saw, in archive order, with the files
    directly in each by extension and, behind `/`, how many files of that extension the archive holds up to the
    folder's end. A pass that `count` ended saw the archive's start only, and says so."""
    so_far: Counter = Counter()
    shown = []
    for folder, exts in scan.folders.items():
        so_far.update(exts)
        shown.append(f"{folder} ({', '.join(f'{n}/{so_far[ext]} {ext}' for ext, n in exts.most_common(4))})")
    seen = ("the archive's folders" if scan.whole else
            "the folders of the archive's start, up to the member params.count ended the scan at (the archive "
            "goes on behind it, the last folder listed may hold more files, and binding without count lists them "
            "all)")
    return (f"{seen}, in archive order, each with its files by extension as '<files in the folder>/<files of "
            "that extension in the archive up to this folder's end> .ext' (the second number is the count that "
            "stops the scan at the folder's end, for a glob that matches every file of that extension and an "
            "archive that stores a folder's files together): "
            + ("; ".join(shown[:FOLDERS_SHOWN]) or "no regular files")
            + (f"; ... ({len(shown)} folders)" if len(shown) > FOLDERS_SHOWN else "")
            + (f". Not counted: {scan.hidden} files whose names start with '.' (macOS ._* AppleDouble sidecars, "
               ".DS_Store), which are not images" if scan.hidden else ""))


def _sizes(members: list[_Member]) -> str:
    """What the images offer `size`: each [height, width] with the number of images that have it and the first of
    them by name, the most frequent size first."""
    groups: dict[Size, list[_Member]] = {}
    for m in members:
        groups.setdefault((m.h, m.w), []).append(m)
    order = sorted(groups, key=lambda s: (-len(groups[s]), s))
    shown = []
    for h, w in order[:SIZES_SHOWN]:
        group = groups[(h, w)]
        grey = sum(m.components == 1 for m in group)
        shown.append(f"{len(group)} are [{h}, {w}] (the first by name: {min(m.name for m in group)}"
                     + (f"; {grey} of them have one component, grey" if grey else "") + ")")
    return (f"the {len(members)} images have {len(groups)} size{'s' if len(groups) > 1 else ''} as [height, "
            f"width]: {'; '.join(shown)}"
            + (f"; ... ({len(order) - SIZES_SHOWN} more sizes with {len(groups[order[SIZES_SHOWN]])} images or "
               "fewer each)" if len(order) > SIZES_SHOWN else ""))


class _Planes:
    """One member per z plane, with the samples `channels` names (of red, green, blue: 0, 1, 2) along c. A member
    is inflated and decoded when a region of its plane is read; the last one decoded is kept, so the channels and
    the patches of one image cost one decoding."""
    axes = "zcyx"
    dtype = np.dtype("uint8")
    access = "plane"            # one member per z plane: any y/x region of it costs decoding the member whole
    voxel_size_nm = None        # a JPEG's JFIF density is a print size, not a pixel size

    def __init__(self, io: IO, url: str, members: list[_Member], size: Size, channels: list[int]):
        self._io, self._url, self._members, self._channels = io, url, members, channels
        self.shape = (len(members), len(channels), *size)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise KeyError(f"the region names {sorted(set(region) - set(self.axes))}; the axes are {self.axes}")
        z, c, y, x = (region.get(axis, slice(None)) for axis in self.axes)
        if not isinstance(z, slice):
            return self._decoded(range(len(self._members))[z])[c, y, x].copy()  # IndexError when out of range
        planes = [self._decoded(k)[c, y, x] for k in range(len(self._members))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.uint8(0), self.shape[1:])[c, y, x].shape), self.dtype)
        return np.stack(planes)

    def _decoded(self, k: int) -> np.ndarray:
        """Member k decoded, as (c, height, width): the samples `channels` names of a three-component JPEG's R, G
        and B, or a grey JPEG's one sample for each of them."""
        if self._last is None or self._last[0] != k:
            self._last = None                   # the image kept is let go before the next is decoded
            m = self._members[k]
            name = f"{self._url}: {m.name}"
            data = _archive(self._io, self._url,
                            lambda raw: _Gunzip(raw, self._url, m.point).take(m.offset - m.point.out, m.size))
            if data[:2] != SOI:
                raise ValueError(f"{name} is not a JPEG (it starts {data[:8]!r})")
            a = np.asarray(imagecodecs.jpeg_decode(data))
            stated = (m.h, m.w) if m.components == 1 else (m.h, m.w, 3)
            if a.dtype != self.dtype or a.shape != stated:
                raise ValueError(f"{name}: decoded as {a.dtype} {a.shape}, but its frame header gives {m.h}x{m.w} "
                                 f"(height x width) with {m.components} components of 8 bits")
            # (y, x, c) as decoded -> (c, y, x); grey: the same value in R, G and B
            a = np.broadcast_to(a, (3, *a.shape)) if a.ndim == 2 else np.moveaxis(a, 2, 0)
            self._last = (k, a[self._channels])
        return self._last[1]


def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def _whole(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    pattern, count, size, planes = p.get("members"), p.get("count"), p.get("size"), p.get("planes")
    channels = p.get("channels", [0, 1, 2])
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the members of one archive, got {len(src.urls)} urls; bind one array per "
                         "archive")
    url = src.urls[0]
    if pattern is not None and (not isinstance(pattern, str) or not pattern):
        raise ValueError("params.members must be a member name or a glob over member names such as "
                         f"'set/val/images/*.jpg', got {pattern!r}")
    for key, value in (("count", count), ("planes", planes)):
        if value is not None and not _whole(value, 1):
            raise ValueError(f"params.{key} must be a positive whole number, got {value!r}")
    if size is not None and not _size(size):
        raise ValueError(f"params.size must be [height, width], two positive whole numbers, got {size!r}")
    if not (isinstance(channels, list) and channels and len(set(channels)) == len(channels)
            and all(_whole(ch, 0) and ch <= 2 for ch in channels)):
        raise ValueError("params.channels must be a list of different samples of the JPEG's three, in the order "
                         f"the c axis is to have them, e.g. [0, 1]; a file offers {SAMPLES}; got {channels!r}")
    if pattern is not None and count is None and not any(ch in pattern for ch in GLOB_CHARS):
        count = 1               # a plain name is one member: the scan stops at it

    scan = _scanned(io, url, pattern, count)
    if pattern is None:
        raise ValueError("params.members is required: a glob over the member names of the images, such as "
                         f"'set/val/images/*.jpg' for one folder or 'set/*/images/*.jpg' for several; {url}: "
                         f"{_folders(scan)}")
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

    part = "" if scan.whole else (f" (the first {len(found)} matches in archive order, where params.count ended "
                                  "the scan, not the whole archive)")
    offers = f"{_sizes(found)}{part}. {url}: {_folders(scan)}"
    if size is None and len({(m.h, m.w) for m in found}) > 1:
        raise ValueError(f"the images that params.members {pattern!r} matches differ in size and an array has one "
                         "shape: give params.size [height, width] and bind one array per size, all with the same "
                         f"url, members and count (they share one pass over the archive); {offers}")
    chosen = found if size is None else [m for m in found if (m.h, m.w) == tuple(size)]
    if not chosen:
        raise ValueError(f"no image that params.members {pattern!r} matches is params.size {size}; {offers}")
    if planes is not None and planes != len(chosen):
        raise ValueError(f"params.planes is {planes}, but params.members, count and size choose {len(chosen)} "
                         f"images; {offers}")
    return _Planes(io, url, chosen, (chosen[0].h, chosen[0].w), channels)
