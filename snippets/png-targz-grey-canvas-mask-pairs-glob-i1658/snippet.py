"""Grey PNG images of differing height and width, members of a gzip-compressed tar archive chosen by a glob over
their names, one image per z plane (`zyx`); and, with `params.threshold`, the masks of those images from the same
archive as a label on the same planes (`zyx`, uint8, 0 and 1).

An image is one grey sample per pixel: a grey PNG of 8 or 16 bit as stored, and a palette PNG whose palette has
equal red, green and blue in every entry as the grey value the palette gives each pixel (uint8). No colour is
converted: an RGB or alpha PNG or a palette of colours raises at open, or is left out (`skip_not_grey`).

An array has one shape, so every plane is `params.canvas` (height, width). An image's pixels sit unchanged in the
centre of its plane, at row (height - h) // 2 and column (width - w) // 2, and the rest of the plane is
`params.fill` (0 unless given). Nothing is cropped or resampled.

The mask of an image is the member whose name is the image's with `params.pair`'s first text replaced by its
second (['/input/', '/mask/']: `a/input/x.png` has the mask `a/mask/x.png`), so the whole path pairs them and a
file name that occurs in two folders is no ambiguity. The label is opened with the images' url, `members`,
`count`, `pair`, `canvas`, the skip params and `planes`, and `threshold`: both arrays choose, order and place the
images in the same code, so plane k of the label is the mask of plane k of the images, at the image's place on
the canvas, 1 where the mask's value is the threshold or more, and 0 elsewhere and on the fill. A mask that no
image has is in no array. An image whose mask is missing or has another height or width raises at open, or is
left out of both arrays (`skip_unpaired`).

A tar.gz has no index and cannot be read by range, so the archive is inflated from its first byte once, at open:
the compressed bytes come through `io.open` (range requests, cached in blocks, counted against the job's cap) up
to the last member wanted (`count`) or the archive's end. That pass reads the PNG header (IHDR, and a palette) of
the members, so the heights, widths and kinds are known before any pixel is decoded, and an error says what
folders the archive has, what sizes the images have and which images have no mask. The pass keeps no pixels. It
keeps, for each member, a copy of the inflater's state at the 1 MiB step of the archive the member starts in;
`read` re-enters the stream there, so a plane costs its own member and at most 1 MiB of compressed bytes before
it, from the block cache, not the archive again."""
import struct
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

NAME = "png-targz-grey-canvas-mask-pairs-glob-i1658"
STEP = 1 << 20          # compressed bytes inflated at a time; the stream can be re-entered at each: io's cache block
SCAN_READ = 32 << 20    # the most compressed bytes asked of io at a time during the scan: four 8 MiB range requests
                        # side by side. The scan asks for 1 MiB first and doubles, so an early member stays cheap
TAR_READ = 16 << 10     # tarfile's stream buffer: it copies what is left of it at every read
GLOB_CHARS = "*?["
GZIP = b"\x1f\x8b"
PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 29               # a PNG's signature (8) and its IHDR chunk up to the interlace byte
PLTE_READ = 4096        # more bytes read of a palette PNG for its PLTE chunk; one that has it later is read whole
PALETTE = 3             # the IHDR colour type of a palette image
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
LADDER = (64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768, 65536)
SHOWN = 12              # the most names or kinds an error lists
FOLDERS_SHOWN = 400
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
    head: bytes         # the member's first HEAD bytes: of a PNG, its signature and IHDR
    grey_palette: bool  # a palette PNG whose palette has equal red, green and blue in every entry


class _Png(NamedTuple):
    """A member with what its PNG header states."""
    member: _Member
    h: int
    w: int
    depth: int          # bits per sample
    kind: int           # the IHDR colour type

    @property
    def name(self) -> str:
        return self.member.name

    @property
    def what(self) -> str:
        palette = "" if self.kind != PALETTE else " of greys" if self.member.grey_palette else " of colours"
        return f"{self.depth} bit {KINDS.get(self.kind, f'colour type {self.kind}')}{palette}"

    @property
    def grey(self) -> bool:
        """Whether the image is read as one grey sample per pixel: a grey PNG of 8 or 16 bit as stored, a palette
        PNG whose palette is grey as the grey value its palette gives each pixel."""
        return self.depth in (8, 16) if self.kind == 0 else self.kind == PALETTE and self.member.grey_palette

    @property
    def dtype(self) -> np.dtype:
        return np.dtype("uint16" if self.kind == 0 and self.depth == 16 else "uint8")


class _Scan(NamedTuple):
    """What one pass over the archive found."""
    members: dict[str, _Member]         # the regular members the pass kept, by name, in archive order: all of them
                                        # without a count; with one, the images and what may be a mask of theirs
    images: list[str] | None            # with a count: the names of the first `count` matches of the glob
    twice: set[str]                     # the names of `members` that the archive holds more than once
    folders: dict[str, Counter]         # every folder the pass saw, in archive order: its files by extension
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


def _mask_name(name: str, pair: tuple[str, str], url: str) -> str:
    """The name of the mask of the image `name`: its one occurrence of the pair's first text replaced by the
    second."""
    old, new = pair
    if name.count(old) != 1:
        raise ValueError(f"params.pair's first text {old!r} occurs {name.count(old)} times in the name of the image "
                         f"{name!r} of {url}; it must occur exactly once in the name of every image that "
                         "params.members matches, so that one replacement names the image's mask: give a text "
                         "that only the images' folder has, with its slashes, such as '/input/', and a glob that "
                         "matches the images only")
    return name.replace(old, new)


def _grey_palette(data: bytes) -> bool | None:
    """Whether the palette (PLTE chunk) of the PNG that starts with `data` has equal red, green and blue in every
    entry; None when `data` ends before the chunk does."""
    pos = 8
    while pos + 8 <= len(data):
        n, kind = int.from_bytes(data[pos:pos + 4], "big"), data[pos + 4:pos + 8]
        if kind == b"PLTE":
            entries = data[pos + 8:pos + 8 + n]
            return None if len(entries) < n else n % 3 == 0 and entries[0::3] == entries[1::3] == entries[2::3]
        if kind in (b"IDAT", b"IEND"):      # no palette before the image data
            return False
        pos += 12 + n
    return None


def _scan_archive(io: IO, url: str, pattern: str | None, count: int | None, pair: tuple[str, str] | None) -> _Scan:
    """One pass over the archive, which keeps for a regular member its place in the stream and the start of its
    file (a PNG's header). Without a count it keeps every member and reads the archive to its end, whatever the
    glob and the pair are. With a count it keeps the first `count` members whose names match `pattern` (the
    images) and, with `pair`, the other members whose names hold its second text, among which the images' masks
    are; it stops at the count-th image, or at the last mask of those images where that lies behind it."""
    def scan(raw: BinaryIO) -> _Scan:
        members: dict[str, _Member] = {}
        images: list[str] = []
        twice: set[str] = set()
        folders: dict[str, Counter] = {}
        wanted: set[str] = set()        # the masks of the images so far that the pass has not come to yet
        gz = _Gunzip(raw, url, most=SCAN_READ)
        with tarfile.open(fileobj=gz, mode="r|", bufsize=TAR_READ) as tar:
            for info in tar:
                if not info.isreg():
                    continue
                folder, _, base = info.name.rpartition("/")
                ext = "." + base.rpartition(".")[2].lower() if "." in base[1:] else "(no extension)"
                folders.setdefault(folder + "/" if folder else "(top level)", Counter())[ext] += 1
                image = (count is not None and pattern is not None and len(images) != count
                         and fnmatchcase(info.name, pattern))
                if count is not None and not image and (pair is None or pair[1] not in info.name):
                    continue
                point = gz.point        # before the member's first bytes are read, which may inflate a step more
                if point.out > info.offset_data:
                    raise RuntimeError(f"{info.name}: the stream was inflated past the member's start")
                data = tar.extractfile(info) if info.size else None
                head = data.read(HEAD) if data else b""
                grey_palette = None
                if head[:8] == PNG and len(head) == HEAD and head[25] == PALETTE:
                    start = head + data.read(PLTE_READ)
                    grey_palette = _grey_palette(start)
                    if grey_palette is None and info.size > len(start):     # behind a colour profile
                        grey_palette = _grey_palette(start + data.read())
                if info.name in members:
                    twice.add(info.name)
                members[info.name] = _Member(info.name, info.offset_data, info.size, point, head, bool(grey_palette))
                if image:
                    images.append(info.name)
                    wanted.add(_mask_name(info.name, pair, url) if pair else info.name)
                    wanted -= members.keys()
                else:
                    wanted.discard(info.name)
                if len(images) == count and not wanted:
                    return _Scan(members, images, twice, folders, False)    # what lies behind was not read
        return _Scan(members, None if count is None else images, twice, folders, True)

    return _archive(io, url, scan)


_SCANS: "weakref.WeakKeyDictionary[Any, dict[tuple[Any, ...], _Scan]]" = weakref.WeakKeyDictionary()


def _scanned(io: IO, url: str, pattern: str | None, count: int | None, pair: tuple[str, str] | None) -> _Scan:
    """The pass over the archive, made once for the arrays of one job (one `io`) that ask the same of it: without
    a count every array of the archive, whatever its glob (the images and their label, the size classes, the
    arrays of several folders); with one, those that name the same members, count and pair. An `io` that cannot
    be a weak key is scanned for each array."""
    key = (url, pattern, count, pair) if count is not None else (url,)
    try:
        known = _SCANS.setdefault(io, {})
    except TypeError:
        return _scan_archive(io, url, pattern, count, pair)
    if key not in known:
        known[key] = _scan_archive(io, url, pattern, count, pair)
    return known[key]


def _png(member: _Member, url: str, role: str) -> _Png:
    """The member with the height, width, bit depth and colour type its PNG header states."""
    head, name = member.head, f"{url}: {member.name}"
    if head[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (it starts {head[:8]!r}); {role}")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if not (height and width):
        raise ValueError(f"{name}: a PNG of {height}x{width} pixels (height x width)")
    return _Png(member, height, width, depth, kind)


def _listed(items: list[str], shown: int = SHOWN) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items)} in all)" if len(items) > shown else "")


def _folders(scan: _Scan) -> str:
    """What the archive offers a glob and a pair: its folders, in archive order, with the files directly in each
    by extension."""
    shown = [f"{folder} ({', '.join(f'{n} {ext}' for ext, n in exts.most_common(4))})"
             for folder, exts in scan.folders.items()]
    seen = sum(sum(exts.values()) for exts in scan.folders.values())
    return (("the archive's folders, in archive order, each with the number of files directly in it by extension: "
             if scan.whole else f"the folders of the archive's first {seen} files, where params.count stopped the "
             "scan, in archive order, each with the number of files directly in it by extension: ")
            + (_listed(shown, FOLDERS_SHOWN) or "no regular files"))


def _fill_share(members: list[_Png], canvas: Size) -> str:
    """The share of an array's pixels that would be fill, were `members` its planes on `canvas`."""
    return f"{1 - sum(m.h * m.w for m in members) / (len(members) * canvas[0] * canvas[1]):.0%}"


def _sizes(members: list[_Png]) -> str:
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


def _kinds(members: list[_Png]) -> str:
    return _listed([f"{n} are {what}" for what, n in Counter(m.what for m in members).most_common()])


def _by_folder(some: list[_Png], of: list[_Png]) -> str:
    """How many of the images of each folder are among `some`, for the folders that hold one of them."""
    here = Counter(m.name.rpartition("/")[0] + "/" for m in some)
    held = Counter(m.name.rpartition("/")[0] + "/" for m in of)
    return _listed([f"{n} of the {held[folder]} of {folder}" for folder, n in sorted(here.items())], FOLDERS_SHOWN)


def _cut(canvas: Size, m: _Png, y: int | slice, x: int | slice) -> tuple[tuple, tuple, tuple, tuple]:
    """Where the region (y, x) of a plane of `canvas` meets the image `m`, which lies in its centre: the shape of
    the region as numpy cuts it (an IndexError when out of range), the index that gives that shape from a (rows,
    columns) array, the np.ix_ of the region's rows and columns that lie on the image, and the np.ix_ of the
    image's rows and columns they are."""
    (H, W), top, left = canvas, (canvas[0] - m.h) // 2, (canvas[1] - m.w) // 2
    ys, xs = np.arange(H)[y], np.arange(W)[x]                  # the rows and columns asked for
    rows, cols = np.atleast_1d(ys), np.atleast_1d(xs)
    on_y, on_x = (rows >= top) & (rows < top + m.h), (cols >= left) & (cols < left + m.w)
    squeeze = tuple(0 if np.ndim(asked) == 0 else slice(None) for asked in (ys, xs))
    return ((len(rows), len(cols)), squeeze, np.ix_(np.flatnonzero(on_y), np.flatnonzero(on_x)),
            np.ix_(rows[on_y] - top, cols[on_x] - left))


class _Stack:
    """One member per z plane, each in the centre of a canvas: the images as stored with `fill` around them, or
    (with a threshold) their masks as 0 and 1 with 0 around them. A member is inflated and decoded when a region
    that meets it is read; the last one decoded is kept, so the patches of one image cost one decoding."""
    axes = "zyx"
    access = "plane"            # one member per z plane: a y/x region that meets the image costs decoding it whole
    voxel_size_nm = None        # nothing in the files is read as a pixel size (a PNG's pHYs is a print size)

    def __init__(self, io: IO, url: str, members: list[_Png], canvas: Size, fill: int, threshold: int | None):
        self._io, self._url, self._members, self._canvas = io, url, members, canvas
        self._fill, self._threshold = fill, threshold
        self.shape = (len(members), *canvas)
        self.dtype = np.dtype("uint8") if threshold is not None else members[0].dtype
        self._last: tuple[int, np.ndarray] | None = None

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
        shape, squeeze, on_plane, on_image = _cut(self._canvas, self._members[k], y, x)
        out = np.full(shape, self._fill, self.dtype)
        if on_plane[0].size and on_plane[1].size:       # a region on the fill alone reads nothing
            out[on_plane] = self._decoded(k)[on_image]
        return out[squeeze]

    def _decoded(self, k: int) -> np.ndarray:
        """Member k as the array has it, (h, w): an image's stored samples, a mask's 0 and 1."""
        if self._last is None or self._last[0] != k:
            self._last = None                   # the image kept is let go before the next is decoded
            m = self._members[k]
            at, name = m.member, f"{self._url}: {m.name}"
            data = _archive(self._io, self._url,
                            lambda raw: _Gunzip(raw, self._url, at.point).take(at.offset - at.point.out, at.size))
            if data[:8] != PNG:
                raise ValueError(f"{name} is not a PNG (it starts {data[:8]!r})")
            a = np.asarray(imagecodecs.png_decode(data))
            shape = (m.h, m.w, 3) if m.kind == PALETTE else (m.h, m.w)     # the decoder applies a palette
            if a.shape != shape or a.dtype != m.dtype:
                raise ValueError(f"{name} decodes to {a.dtype} {a.shape}, but its header says {m.what}, {m.dtype} "
                                 f"{shape} (a PNG with a transparent colour, tRNS, decodes with an alpha sample; "
                                 f"{NAME} does not read it)")
            if m.kind == PALETTE:       # a palette of greys: the grey value it gives each pixel
                if (a[..., 1:] != a[..., :1]).any():
                    raise ValueError(f"{name}: a palette PNG whose pixels are not grey, though its palette is")
                a = np.ascontiguousarray(a[..., 0])
            if m.depth == 1:            # the decoder shows a 1 bit sample as 0 or 255; the file stores 0 or 1
                if ((a != 0) & (a != 255)).any():
                    raise ValueError(f"{name}: a 1 bit PNG decoded to other values than 0 and 255")
                a = (a != 0).astype(np.uint8)
            elif self._threshold is not None:
                top = int(a.max())
                if 0 < top < self._threshold:       # the label would be empty where the mask is not
                    values = np.unique(a).tolist()
                    raise ValueError(f"{name}: the mask's values are {_listed([str(v) for v in values])}, all "
                                     f"below params.threshold {self._threshold}, so its plane would be empty "
                                     "though the mask is not: the masks of this archive do not all mark with one "
                                     f"value. A threshold of {top} or less takes this mask's largest value as 1")
                a = (a >= self._threshold).astype(np.uint8)
            self._last = (k, a)
        return self._last[1]


def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def _whole(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    pattern, count, canvas, planes = p.get("members"), p.get("count"), p.get("canvas"), p.get("planes")
    fill, skip_larger, skip_fitting = p.get("fill", 0), p.get("skip_larger", False), p.get("skip_fitting")
    pair, threshold, skip_unpaired = p.get("pair"), p.get("threshold"), p.get("skip_unpaired", False)
    skip_not_grey = p.get("skip_not_grey", False)
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the members of one archive, got {len(src.urls)} urls; bind one array per "
                         "archive")
    url = src.urls[0]
    if pattern is not None and (not isinstance(pattern, str) or not pattern):
        raise ValueError("params.members must be a member name or a glob over member names such as "
                         f"'*/input/*.png', got {pattern!r}")
    for key, value in (("count", count), ("planes", planes), ("threshold", threshold)):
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
    if not _whole(fill, 0) or fill > 65535:
        raise ValueError(f"params.fill must be a whole number from 0 to the images' largest value, got {fill!r}")
    for key, value in (("skip_larger", skip_larger), ("skip_unpaired", skip_unpaired),
                       ("skip_not_grey", skip_not_grey)):
        if not isinstance(value, bool):
            raise ValueError(f"params.{key} must be true or false, got {value!r}")
    if pair is not None:
        if not (isinstance(pair, list) and len(pair) == 2 and all(isinstance(v, str) and v for v in pair)
                and pair[0] != pair[1]):
            raise ValueError("params.pair must be two different texts [in the images' names, in the masks' names], "
                             f"such as ['/input/', '/mask/'], got {pair!r}")
        pair = (pair[0], pair[1])
    if threshold is not None and "fill" in p:
        raise ValueError("params.fill is the images'; with params.threshold the array is their masks as 0 and 1, "
                         "which is 0 outside the image whatever the images' fill is: leave fill out of the label")
    if skip_unpaired and pair is None:
        raise ValueError("params.skip_unpaired leaves out the images that have no mask, which params.pair names; "
                         "pair is not given")
    if pattern is not None and count is None and not any(ch in pattern for ch in GLOB_CHARS):
        count = 1               # a plain name is one member: the scan stops at it

    scan = _scanned(io, url, pattern, count, pair)
    if pattern is None:
        raise ValueError("params.members is required: a glob over the member names of the images, such as "
                         f"'*/input/*.png' or one folder's 'set/input/*.png'; {url}: {_folders(scan)}")
    names = scan.images if scan.images is not None else [n for n in scan.members if fnmatchcase(n, pattern)]
    if not names:
        raise ValueError(f"no member of {url} matches params.members {pattern!r}; {_folders(scan)}")
    if count is not None and len(names) < count:
        raise ValueError(f"{url}: {len(names)} members match params.members {pattern!r}, params.count says "
                         f"{count}; {_folders(scan)}")
    if threshold is not None and pair is None:
        raise ValueError("params.threshold makes the array the masks of the images, and params.pair says which "
                         "member is an image's mask: [text in the image's name, text that replaces it in the "
                         f"mask's name], such as ['/input/', '/mask/']. {url}: {_folders(scan)}")
    twice = sorted(scan.twice.intersection(names))
    if twice:
        raise ValueError(f"{url} holds the member {twice[0]!r} twice; the plane order would be arbitrary")
    found = [_png(scan.members[name], url, "params.members must match PNG images only") for name in sorted(names)]
    matched = len(found)
    part = "" if scan.whole else (f"; these are the first {matched} matches in archive order (params.count), "
                                  "not the whole archive")

    masks: dict[str, _Png] = {}         # image name -> its mask
    if pair is not None:
        mask_of = {m.name: _mask_name(m.name, pair, url) for m in found}
        lone = [m for m in found if mask_of[m.name] not in scan.members]
        if len(lone) == matched:
            raise ValueError(f"none of the {matched} images that params.members {pattern!r} matches in {url} "
                             f"has a mask by params.pair {list(pair)!r}: e.g. {found[0].name} would have the mask "
                             f"{mask_of[found[0].name]}, which the archive does not hold{part}; {_folders(scan)}")
        other = []                      # the images whose mask has another height or width
        for m in found:
            if mask_of[m.name] in scan.twice:
                raise ValueError(f"{url} holds the member {mask_of[m.name]!r}, the mask of {m.name}, more than once")
            if mask_of[m.name] in scan.members:
                mask = _png(scan.members[mask_of[m.name]], url, f"params.pair makes it the mask of {m.name}")
                if (mask.h, mask.w) == (m.h, m.w):
                    masks[m.name] = mask
                else:
                    other.append((m, mask))
        if (lone or other) and not skip_unpaired:
            say = []
            if lone:
                say.append(f"{len(lone)} have no mask: {_listed([m.name for m in lone])}; by folder, "
                           f"{_by_folder(lone, found)}")
            if other:
                say.append(f"{len(other)} have a mask of another height x width: "
                           + _listed([f"{m.name} is {m.h}x{m.w} and {mask.name} {mask.h}x{mask.w}"
                                      for m, mask in other])
                           + f"; by folder, {_by_folder([m for m, _ in other], found)}")
            raise ValueError(f"of the {matched} images that params.members {pattern!r} matches in {url}, paired "
                             f"by params.pair {list(pair)!r}, {'; and '.join(say)}{part}. Nothing is resampled. "
                             "Give skip_unpaired: true, on the images and on their label, to leave these images "
                             "out of both, or narrow params.members to the images that have a mask of their size")
        if lone or other:
            part += (f"; {len(lone)} images have no mask and {len(other)} a mask of another size, and are left "
                     "out (params.skip_unpaired)")
        found = [m for m in found if m.name in masks]

    colour = [m for m in found if not m.grey]
    if colour and not skip_not_grey:
        raise ValueError(f"{len(colour)} of the {len(found)} images of {url} are not grey images: {_kinds(colour)}, "
                         f"e.g. {colour[0].name}; by folder, {_by_folder(colour, found)}{part}. {NAME} reads one "
                         "grey sample per pixel and converts no colour: a grey PNG of 8 or 16 bit as stored, and "
                         "a palette PNG whose palette is grey as the grey value the palette gives each pixel. "
                         "Give skip_not_grey: true, on the images and on their label, to leave the others out "
                         "of both, or narrow params.members")
    if colour:
        part += f"; {len(colour)} images are not grey ({_kinds(colour)}) and are left out (params.skip_not_grey)"
        found = [m for m in found if m.grey]
        if not found:
            raise ValueError(f"no image is left: none of those that params.members {pattern!r} matches in {url} "
                             f"is a grey image{part}")

    rest = found
    if skip_fitting is not None:
        rest = [m for m in found if not any(m.h <= s[0] and m.w <= s[1] for s in skip_fitting)]
        fitting = " or ".join(f"{s[0]}x{s[1]}" for s in skip_fitting)
        part += (f"; of the {len(found)} images, {len(found) - len(rest)} fit params.skip_fitting {fitting} and are "
                 "left out")
        if not rest:
            raise ValueError(f"no image is left: all fit params.skip_fitting {fitting}; {_sizes(found)}")
    if canvas is None:
        raise ValueError(f"params.canvas is required: [height, width] of every plane; {_sizes(rest)}{part}. "
                         "Images larger than the canvas raise, or are left out with skip_larger: true")
    H, W = canvas
    larger = [m for m in rest if m.h > H or m.w > W]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of the images are larger than params.canvas {H}x{W}, e.g. "
                         f"{larger[0].name} ({larger[0].h}x{larger[0].w}); {_sizes(rest)}{part}. Nothing is "
                         "cropped: give a canvas that holds them, or skip_larger: true to leave them out of the "
                         "array")
    chosen = [m for m in rest if m.h <= H and m.w <= W]
    if not chosen:
        raise ValueError(f"no image is left: all {len(larger)} are larger than params.canvas {H}x{W}; "
                         f"{_sizes(rest)}{part}")
    if planes is not None and planes != len(chosen):
        raise ValueError(f"params.planes is {planes}, but params.members, count, pair and the skip params choose "
                         f"{len(chosen)} images (of {matched} the glob matches{part}; on canvas {H}x{W} "
                         f"{_fill_share(chosen, (H, W))} of the array is fill)")

    if threshold is None:
        if len({m.dtype for m in chosen}) > 1:
            raise ValueError(f"the {len(chosen)} images of {url} are not of one bit depth: {_kinds(chosen)}. An "
                             "array has one dtype: narrow params.members to the images of one depth (one array "
                             "per depth)")
        if fill > np.iinfo(chosen[0].dtype).max:
            raise ValueError(f"params.fill is {fill}, but the images are {chosen[0].what} with values up to "
                             f"{np.iinfo(chosen[0].dtype).max}")
        return _Stack(io, url, chosen, (H, W), fill, None)
    label = [masks[m.name] for m in chosen]
    bad = [m for m in label if m.kind != 0 or m.depth not in (1, 8, 16)]
    if bad:
        raise ValueError(f"the {len(label)} masks of {url} are not all grey PNGs of 1, 8 or 16 bit: {_kinds(label)}, "
                         f"e.g. {bad[0].name} is {bad[0].what}. {NAME} reads a 1 bit grey mask as its stored 0 and "
                         "1 and an 8 or 16 bit grey mask as 1 where its value is the threshold or more; it "
                         "converts no colour and applies no palette")
    most = min([(1 << m.depth) - 1 for m in label if m.depth > 1], default=None)
    if most is not None and threshold > most:
        raise ValueError(f"params.threshold is {threshold}, but masks of {url} have values up to {most} only: "
                         f"{_kinds(label)}")
    return _Stack(io, url, label, (H, W), 0, threshold)
