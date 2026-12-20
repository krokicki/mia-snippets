"""Grey or colour PNG images of differing height and width, members of a gzip-compressed tar archive chosen by a
glob over their names, one image per z plane, with a choice of the stored samples (`params.channels`).

A PNG stores one to four samples per pixel (grey: 0; grey with alpha: 0, 1; RGB: 0, 1, 2; RGB with alpha: 0 to 3),
and they need not be a colour: the files this was written for keep two fluorescence images and a segmentation mask
as the three samples of an RGB PNG. `channels` names the samples the array holds, in the order given: several are
`zcyx`, one is `zyx`. `params.threshold` reads one sample as a mask of 0 and 1 (`zyx`, uint8): 1 where the stored
value is the threshold or more. Nothing is converted between colour and grey.

An array has one shape, so every plane is `params.canvas` (height, width). An image's pixels sit unchanged in the
centre of its plane, at row (height - h) // 2 and column (width - w) // 2, and the rest of the plane is
`params.fill` (0 unless given), in every channel. Nothing is cropped or resampled. Two arrays that name the same
url, members, count, canvas and size params hold the same images in the same planes at the same place, so a mask
sample read as a label lies on the samples read as its raw.

A tar.gz has no index and cannot be read by range, so the archive is inflated from its first byte once, at open:
the compressed bytes come through `io.open` (range requests, cached in blocks, counted against the job's cap) up
to the last member wanted (`count`) or the archive's end. That pass reads the PNG header (IHDR) of every member
the glob matches, so the heights, widths and kinds are known before any pixel is: images that do not fit the
canvas raise there or are left out (`skip_larger`), images that fit a smaller size can be left to another array
(`skip_fitting`), and an error says what folders the archive has, what sizes the images have and which samples
they store. The pass keeps no pixels. It keeps, for each member, a copy of the inflater's state at the 1 MiB step
of the archive the member starts in; `read` re-enters the stream there, so a plane costs its own member and at
most 1 MiB of compressed bytes before it, from the block cache, not the archive again."""
import struct
import tarfile
import weakref
import zlib
from fnmatch import fnmatchcase
from typing import Any, BinaryIO, Callable, NamedTuple, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

STEP = 1 << 20          # compressed bytes inflated at a time; the stream can be re-entered at each: io's cache block
SCAN_READ = 32 << 20    # the most compressed bytes asked of io at a time during the scan: four 8 MiB range requests
                        # side by side. The scan asks for 1 MiB first and doubles, so an early member stays cheap
TAR_READ = 16 << 10     # tarfile's stream buffer: it copies what is left of it at every read, and an archive of
                        # small members is read some five times a member, so a large one costs the scan its time
GLOB_CHARS = "*?["
GZIP = b"\x1f\x8b"
PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 29               # a PNG's signature (8) and its IHDR chunk up to the interlace byte
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
SAMPLES = {0: ("grey",), 2: ("red", "green", "blue"), 4: ("grey", "alpha"),               # what a kind stores
           6: ("red", "green", "blue", "alpha")}                                          # per pixel, in order
KINDS_SHOWN = 12
SQUARES = (16, 32, 64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384)
FOLDERS_SHOWN = 120
T = TypeVar("T")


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
    height: int
    width: int
    depth: int          # bits per sample, from the IHDR
    kind: int           # the IHDR colour type


class _Scan(NamedTuple):
    """What one pass over the archive found."""
    members: list[_Member]      # the regular members whose names match the glob, in archive order
    folders: dict[str, int]     # every folder the pass saw, in archive order, with the regular files directly in it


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
                raise ValueError(f"{self._url} is not a gzip stream (it starts {self._block[:8]!r}); this snippet "
                                 "reads a gzip-compressed tar (.tar.gz, .tgz, or a .tar name on a gzip stream), not "
                                 "a plain tar, a zip or another compression")
        self.point = _Point(self._at, self._out, self._d.copy())
        data = memoryview(self._block)[self._used:self._used + STEP]
        self._used, self._at = self._used + len(data), self._at + len(data)
        got = self._d.decompress(data)
        while self._d.eof and self._d.unused_data:      # a gzip file may be several streams, one after another
            rest = self._d.unused_data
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


def _ihdr(head: bytes, name: str) -> tuple[int, int, int, int]:
    """(height, width, bit depth, colour type) from the start of a PNG."""
    if head[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (it starts {head[:8]!r}); params.members must match PNG images only")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if not (height and width):
        raise ValueError(f"{name}: a PNG of {height}x{width} pixels (height x width)")
    return height, width, depth, kind


def _scan_archive(io: IO, url: str, pattern: str | None, count: int | None) -> _Scan:
    """One pass over the archive: the regular members whose names match `pattern` with the size their PNG header
    states, the first `count` of them or, when it is None, all (which reads the archive to its end)."""
    def scan(raw: BinaryIO) -> _Scan:
        members: list[_Member] = []
        folders: dict[str, int] = {}
        gz = _Gunzip(raw, url, most=SCAN_READ)
        with tarfile.open(fileobj=gz, mode="r|", bufsize=TAR_READ) as tar:
            for info in tar:
                if not info.isreg():
                    continue
                folder = info.name.rpartition("/")[0] + "/" if "/" in info.name else "(top level)"
                folders[folder] = folders.get(folder, 0) + 1
                if pattern is None or not fnmatchcase(info.name, pattern):
                    continue
                point = gz.point        # before the member's first bytes are read, which may inflate a step more
                if point.out > info.offset_data:
                    raise RuntimeError(f"{info.name}: the stream was inflated past the member's start")
                head = tar.extractfile(info).read(HEAD) if info.size else b""
                members.append(_Member(info.name, info.offset_data, info.size, point,
                                       *_ihdr(head, f"{url}: {info.name}")))
                if len(members) == count:
                    break
        return _Scan(members, folders)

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
    """What the archive offers a glob: its folders, in archive order, with the number of files directly in each.
    Every error that says it comes from a pass that read the archive to its end (no match, or fewer than count)."""
    shown = [f"{folder} ({n} files)" for folder, n in scan.folders.items()]
    return ("the archive has " + (", ".join(shown[:FOLDERS_SHOWN]) or "no regular files")
            + (f", ... ({len(shown)} folders)" if len(shown) > FOLDERS_SHOWN else ""))


def _sizes(members: list[_Member]) -> str:
    """What the images offer a canvas: the range of their heights and widths and how many fit each square."""
    hs, ws = [m.height for m in members], [m.width for m in members]
    fits = []
    for s in SQUARES:
        n = sum(h <= s and w <= s for h, w in zip(hs, ws))
        if n:
            fits.append(f"{n} fit {s}x{s}")
        if n == len(members):
            break
    return (f"the {len(members)} images are {min(hs)} to {max(hs)} pixels high and {min(ws)} to {max(ws)} wide "
            f"(height x width; {', '.join(fits)})")


def _what(m: _Member) -> str:
    return f"{m.depth} bit {KINDS.get(m.kind, f'colour type {m.kind}')}"


def _offers(m: _Member) -> str:
    """What an image offers `channels`: its stored samples by number, with the name PNG gives each."""
    names = SAMPLES[m.kind]
    return (f"{_what(m)} PNGs, which store {len(names)} sample{'s' if len(names) > 1 else ''} per pixel: "
            + ", ".join(f"{i} ({n})" for i, n in enumerate(names)))


def _kinds(members: list[_Member]) -> str:
    """The kinds of the images with the number of images of each, the most frequent first."""
    counts: dict[str, int] = {}
    for m in members:
        counts[_what(m)] = counts.get(_what(m), 0) + 1
    shown = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return (", ".join(f"{n} are {what}" for what, n in shown[:KINDS_SHOWN])
            + (f", ... ({len(shown)} kinds)" if len(shown) > KINDS_SHOWN else ""))


class _Canvas:
    """One member per z plane, each in the centre of a canvas of `fill`, as the samples `channels` names. A member
    is inflated and decoded when a region that meets it is read; the last one decoded is kept, so the patches of
    one image cost one decoding."""
    access = "plane"            # one member per z plane: a y/x region that meets the image costs decoding it whole
    voxel_size_nm = None        # nothing in the files is read as a pixel size (a PNG's pHYs is a print size)

    def __init__(self, io: IO, url: str, members: list[_Member], canvas: tuple[int, int], fill: int,
                 channels: list[int], threshold: int | None):
        self._io, self._url, self._members, self._canvas, self._fill = io, url, members, canvas, fill
        self._channels, self._threshold = channels, threshold
        self._stored = len(SAMPLES[members[0].kind])                # samples per pixel in the files
        self._file_dtype = np.dtype("uint8" if members[0].depth == 8 else "uint16")
        self.dtype = np.dtype("uint8") if threshold is not None else self._file_dtype
        self._c = len(channels) > 1                                 # one sample is zyx, several are zcyx
        self.axes = "zcyx" if self._c else "zyx"
        self.shape = (len(members), len(channels), *canvas) if self._c else (len(members), *canvas)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        c = region.get("c", slice(None)) if self._c else 0
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._members))[z], c, idx)    # IndexError when out of range, like numpy
        planes = [self._plane(k, c, idx) for k in range(len(self._members))[z]]
        if not planes:          # an empty z range, as numpy
            empty = np.broadcast_to(np.zeros((), self.dtype), (len(self._channels), *self._canvas))
            return np.empty((0, *empty[(c, *idx)].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, c: int | slice, idx: tuple[int | slice, int | slice]) -> np.ndarray:
        """The region `idx` (y, x) of the channels `c` of plane k: member k's samples where the region meets the
        image, fill elsewhere."""
        (H, W), m = self._canvas, self._members[k]
        top, left = (H - m.height) // 2, (W - m.width) // 2
        ys, xs = np.arange(H)[idx[0]], np.arange(W)[idx[1]]         # the canvas rows and columns asked for
        rows, cols = np.atleast_1d(ys), np.atleast_1d(xs)
        which = np.arange(len(self._channels))[c]                   # positions in `channels`; IndexError like numpy
        wanted = [self._channels[i] for i in np.atleast_1d(which)]  # the stored samples asked for
        on_y, on_x = (rows >= top) & (rows < top + m.height), (cols >= left) & (cols < left + m.width)
        out = np.full((len(wanted), len(rows), len(cols)), self._fill, self.dtype)
        if wanted and on_y.any() and on_x.any():
            img = self._image(k)                                    # (h, w, stored samples)
            part = img[(rows[on_y] - top)[:, None], (cols[on_x] - left)[None, :]][:, :, wanted]
            if self._threshold is not None:
                part = part >= self._threshold
            out[:, np.flatnonzero(on_y)[:, None], np.flatnonzero(on_x)[None, :]] = np.moveaxis(part, -1, 0)
        return out[0 if np.ndim(which) == 0 else slice(None),
                   0 if np.ndim(ys) == 0 else slice(None), 0 if np.ndim(xs) == 0 else slice(None)]

    def _image(self, k: int) -> np.ndarray:
        """Member k decoded, (h, w, stored samples), checked against what its header said at open."""
        if self._last is None or self._last[0] != k:
            m = self._members[k]
            name = f"{self._url}: {m.name}"
            data = _archive(self._io, self._url,
                            lambda raw: _Gunzip(raw, self._url, m.point).take(m.offset - m.point.out, m.size))
            if data[:8] != PNG:
                raise ValueError(f"{name} is not a PNG (it starts {data[:8]!r})")
            a = np.asarray(imagecodecs.png_decode(data))
            if a.ndim == 2:
                a = a[:, :, None]
            if a.ndim != 3 or a.shape[2] != self._stored or a.dtype != self._file_dtype:
                raise ValueError(f"{name} decodes to {a.dtype} {a.shape}, not to {self._stored} {self._file_dtype} "
                                 f"samples per pixel as its header says ({_what(m)}; a PNG with a transparent "
                                 "colour, a tRNS chunk, decodes with an alpha sample its header does not count)")
            if a.shape[:2] != (m.height, m.width):
                raise ValueError(f"{name} decodes to {a.shape[0]}x{a.shape[1]} (height x width), but its header "
                                 f"says {m.height}x{m.width}")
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
    channels, threshold = p.get("channels"), p.get("threshold")
    if len(src.urls) != 1:
        raise ValueError(f"png-rgb-targz-canvas-channels-glob-i1214 reads the members of one archive, got "
                         f"{len(src.urls)} urls; bind one array per archive")
    url = src.urls[0]
    if pattern is not None and (not isinstance(pattern, str) or not pattern):
        raise ValueError("params.members must be a member name or a glob over member names such as "
                         f"'images/*/*.png', got {pattern!r}")
    for key, value in (("count", count), ("planes", planes), ("threshold", threshold)):
        if value is not None and not _whole(value, 1):
            raise ValueError(f"params.{key} must be a positive whole number, got {value!r}")
    for key, value in (("canvas", canvas), ("skip_fitting", skip_fitting)):
        if value is not None and not _size(value):
            raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    if not _whole(fill, 0):
        raise ValueError(f"params.fill must be a whole number from 0 to the dtype's largest value, got {fill!r}")
    if channels is not None and not (isinstance(channels, list) and channels and all(_whole(c, 0) for c in channels)
                                     and len(set(channels)) == len(channels)):
        raise ValueError("params.channels must be a list of distinct stored samples counted from 0, such as [0, 1] "
                         f"or [2], got {channels!r}")
    if not isinstance(skip_larger, bool):
        raise ValueError(f"params.skip_larger must be true or false, got {skip_larger!r}")
    if pattern is not None and count is None and not any(ch in pattern for ch in GLOB_CHARS):
        count = 1               # a plain name is one member: the scan stops at it

    scan = _scanned(io, url, pattern, count)
    if pattern is None:
        raise ValueError("params.members is required: a glob over the member names of the images, such as "
                         f"'images/*/*.png' or one folder's 'images/<folder>/*.png'; {url}: {_folders(scan)}")
    found = scan.members
    if not found:
        raise ValueError(f"no member of {url} matches params.members {pattern!r}; {_folders(scan)}")
    if count is not None and len(found) < count:
        raise ValueError(f"{url}: {len(found)} members match params.members {pattern!r}, params.count says {count}; "
                         f"{_folders(scan)}")
    by_name: dict[str, _Member] = {}
    for m in found:
        if m.name in by_name:
            raise ValueError(f"{url} holds the member {m.name!r} twice; the plane order would be arbitrary")
        by_name[m.name] = m
    first = found[0]
    for m in found:
        if m.kind not in SAMPLES or m.depth not in (8, 16):
            raise ValueError(f"{url}: {m.name} is a {_what(m)} PNG; this snippet reads the stored samples of 8 and "
                             "16 bit grey, grey with alpha, RGB and RGB with alpha PNGs (a palette PNG stores "
                             f"indices into a colour table, not samples). Of the {len(found)} images, "
                             f"{_kinds(found)}; narrow params.members to the ones it reads")
    if len({(m.kind, m.depth) for m in found}) > 1:
        raise ValueError(f"the images of {url} that params.members {pattern!r} matches differ in kind, and an array "
                         f"has one dtype and its channels one meaning: of the {len(found)} images, {_kinds(found)}. "
                         "Narrow params.members to one kind and bind one array per kind")
    offered = len(SAMPLES[first.kind])
    if channels is None:
        channels = list(range(offered))
    if max(channels) >= offered:
        raise ValueError(f"params.channels is {channels}, but the {len(found)} images of {url} that params.members "
                         f"matches are {_offers(first)}; name some of those")
    if threshold is not None and len(channels) != 1:
        raise ValueError(f"params.threshold reads one sample as a mask of 0 and 1, but params.channels "
                         f"{'is ' + str(channels) if p.get('channels') is not None else 'is not given'}: name the "
                         f"one sample that holds the mask, e.g. channels: [{offered - 1}]; the images are "
                         f"{_offers(first)}")
    most = (1 << first.depth) - 1
    if threshold is not None and threshold > most:
        raise ValueError(f"params.threshold is {threshold}, but the files are {first.depth} bit: at most {most}")
    if canvas is None:
        raise ValueError("params.canvas is required: [height, width] of every plane; "
                         f"{_sizes(found)}; they are {_offers(first)}. Images larger than the canvas raise, or "
                         "are left out with skip_larger: true")
    H, W = canvas
    larger = [m for m in found if m.height > H or m.width > W]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of the images are larger than params.canvas {H}x{W}, e.g. {larger[0].name} "
                         f"({larger[0].height}x{larger[0].width}); {_sizes(found)}. Nothing is cropped: give a "
                         "canvas that holds them, or skip_larger: true to leave them out of the array")
    chosen = [by_name[name] for name in sorted(by_name)
              if by_name[name].height <= H and by_name[name].width <= W
              and not (skip_fitting and by_name[name].height <= skip_fitting[0]
                       and by_name[name].width <= skip_fitting[1])]
    if not chosen:
        raise ValueError(f"no image is left: {len(larger)} are larger than params.canvas {H}x{W} and the others fit "
                         f"params.skip_fitting {skip_fitting}; {_sizes(found)}")
    if planes is not None and planes != len(chosen):
        raise ValueError(f"params.planes is {planes}, but params.members, count and the size params choose "
                         f"{len(chosen)} images (of {len(found)} that the glob matches)")
    if fill > (1 if threshold is not None else most):
        raise ValueError(f"params.fill is {fill}, but " + ("with params.threshold the array holds 0 and 1: at most 1"
                                                           if threshold is not None else
                                                           f"the files are {first.depth} bit: at most {most}"))
    return _Canvas(io, url, chosen, (H, W), fill, channels, threshold)
