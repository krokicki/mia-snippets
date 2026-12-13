"""PNG images of one height and width, members of a gzip-compressed tar archive chosen by a glob over their names,
one image per z plane; images and masks that lie in two archives are paired by file name.

An archive may hold images of several sizes. An array has one shape, so `params.size` (height, width) chooses the
images of one size, and the binding has one array per size; nothing is padded, cropped or resampled. The planes are
in the order of the member names.

A label array whose masks lie in another archive than the images names the images' archive (`pair_url`,
`pair_members`, `pair_count`): its planes are then the masks that have the file names of that archive's images of
`size`, in the images' order, so plane k of the label is the mask of plane k of the raw, whatever order and number
of members the two archives have. A mask that is missing, or has another size than its image, raises at open.

What a pixel's samples become:
- stored (the default): a grey image is one sample per pixel (`zyx`), a colour image its samples as c (`zcyx`).
  A 1 bit grey image is its stored 0 and 1, not the 0 and 255 a decoder shows;
- `grey: true`: a colour image whose colour samples are equal in every pixel, and whose alpha is opaque, is read as
  one sample per pixel (`zyx`), a grey image as stored. An image where they differ raises: no colour is converted;
- `threshold: T`: a mask (`zyx`, uint8, 0 and 1). A 1 bit image is its stored 0 and 1; an image of 8 or 16 bit is 1
  where its grey value (as with `grey`) is T or more.

A tar.gz has no index and cannot be read by range, so the archive is inflated from its first byte once, at open:
the compressed bytes come through `io.open` (range requests, cached in blocks, counted against the job's cap) up
to the last member wanted (`count`, `pair_count`, or the last paired name) or the archive's end. That pass reads
the PNG header (IHDR) of every member the glob matches and keeps no pixels. It keeps, for each member, a copy of
the inflater's state at the 1 MiB step of the archive the member starts in; `read` re-enters the stream there, so a
plane costs its own member and at most 1 MiB of compressed bytes before it, from the block cache."""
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

NAME = "png-targz-size-pairs-glob-krokicki-266"
STEP = 1 << 20          # compressed bytes inflated at a time; the stream can be re-entered at each: io's cache block
SCAN_READ = 32 << 20    # the most compressed bytes asked of io at a time during the scan: four 8 MiB range requests
                        # side by side. The scan asks for 1 MiB first and doubles, so an early member stays cheap
TAR_READ = 16 << 10     # tarfile's stream buffer: it copies what is left of it at every read
GLOB_CHARS = "*?["
GZIP = b"\x1f\x8b"
PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 29               # a PNG's signature (8) and its IHDR chunk up to the interlace byte
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
SAMPLES = {0: 1, 2: 3, 4: 2, 6: 4}      # samples per pixel of the colour types this snippet reads
ALPHA = (4, 6)                          # the colour types whose last sample is alpha
SHOWN = 12              # the most sizes, kinds, folders or names an error lists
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

    @property
    def file(self) -> str:
        """The name without its folders: what pairs an image with its mask."""
        return self.name.rpartition("/")[2]

    @property
    def what(self) -> str:
        return f"{self.depth} bit {KINDS.get(self.kind, f'colour type {self.kind}')}"


class _Scan(NamedTuple):
    """What one pass over the archive found."""
    members: list[_Member]      # the regular members whose names match the glob, in archive order
    folders: dict[str, int]     # every folder the pass saw, in archive order, with the regular files directly in it
    ended: bool                 # the pass read the archive to its end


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
                                 "reads a gzip-compressed tar (.tar.gz, .tgz), not a plain tar, a zip or another "
                                 "compression")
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


def _ihdr(head: bytes, name: str, key: str) -> tuple[int, int, int, int]:
    """(height, width, bit depth, colour type) from the start of a PNG."""
    if head[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (it starts {head[:8]!r}); params.{key} must match PNG images only")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if not (height and width):
        raise ValueError(f"{name}: a PNG of {height}x{width} pixels (height x width)")
    return height, width, depth, kind


def _scan_archive(io: IO, url: str, key: str, pattern: str | None, count: int | None,
                  wanted: frozenset[str] | None) -> _Scan:
    """One pass over the archive: the regular members whose names match `pattern`, with what their PNG headers
    state. It stops at the `count`-th match, or when a match has been seen for every file name in `wanted`;
    with neither it reads the archive to its end. Without a pattern it only counts the files of each folder, the
    first `count` of them."""
    def scan(raw: BinaryIO) -> _Scan:
        members: list[_Member] = []
        folders: dict[str, int] = {}
        left, files = set(wanted or ()), 0
        gz = _Gunzip(raw, url, most=SCAN_READ)
        with tarfile.open(fileobj=gz, mode="r|", bufsize=TAR_READ) as tar:
            for info in tar:
                if not info.isreg():
                    continue
                folder = info.name.rpartition("/")[0] + "/" if "/" in info.name else "(top level)"
                folders[folder] = folders.get(folder, 0) + 1
                files += 1
                if pattern is None:
                    if files == count:
                        return _Scan(members, folders, False)
                    continue
                if not fnmatchcase(info.name, pattern):
                    continue
                point = gz.point        # before the member's first bytes are read, which may inflate a step more
                if point.out > info.offset_data:
                    raise RuntimeError(f"{info.name}: the stream was inflated past the member's start")
                head = tar.extractfile(info).read(HEAD) if info.size else b""
                member = _Member(info.name, info.offset_data, info.size, point,
                                 *_ihdr(head, f"{url}: {info.name}", key))
                members.append(member)
                left.discard(member.file)
                if len(members) == count or (wanted is not None and not left):
                    return _Scan(members, folders, False)
        return _Scan(members, folders, True)

    return _archive(io, url, scan)


_SCANS: "weakref.WeakKeyDictionary[Any, dict[tuple[Any, ...], _Scan]]" = weakref.WeakKeyDictionary()


def _scanned(io: IO, url: str, key: str, pattern: str | None, count: int | None,
             wanted: frozenset[str] | None = None) -> _Scan:
    """The pass over an archive, made once for the arrays of one job (one `io`) that ask the same of it: the raw
    arrays of an archive's sizes, and the label arrays that are paired with them. An `io` that cannot be a weak
    key is scanned for each array."""
    asked = (url, pattern, count, wanted)
    try:
        known = _SCANS.setdefault(io, {})
    except TypeError:
        return _scan_archive(io, url, key, pattern, count, wanted)
    if asked not in known:
        known[asked] = _scan_archive(io, url, key, pattern, count, wanted)
    return known[asked]


def _listed(items: list[str], n: int) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({n} in all)" if n > SHOWN else "")


def _folders(scan: _Scan) -> str:
    """What the archive offers a glob: its folders, in archive order, with the number of files directly in each."""
    shown = [f"{folder} ({n} files)" for folder, n in scan.folders.items()]
    part = "the archive has " if scan.ended else f"the first {sum(scan.folders.values())} files of the archive are in "
    return part + (_listed(shown, len(shown)) or "no regular files")


def _sizes(members: list[_Member]) -> str:
    """What the images offer `size` and `bits`: each height x width and kind with the number of images of it."""
    sizes = Counter((m.height, m.width, m.what) for m in members).most_common()
    return (f"of the {len(members)} images, "
            + _listed([f"{n} are [{h}, {w}] {what}" for (h, w, what), n in sizes], len(sizes))
            + " ([height, width])")


def _kinds(members: list[_Member]) -> str:
    kinds = Counter(m.what for m in members).most_common()
    return _listed([f"{n} are {what}" for what, n in kinds], len(kinds))


def _matched(io: IO, url: str, key: str, pattern: str | None, count: int | None,
             wanted: frozenset[str] | None = None) -> list[_Member]:
    """The members of `url` that the glob `params.<key>` matches, in archive order; an error that says what the
    archive offers when the glob is missing, matches nothing or matches fewer than `count`."""
    example = "'images/*.png'"
    if pattern is not None and count is None and not any(ch in pattern for ch in GLOB_CHARS):
        count = 1               # a plain name is one member: the scan stops at it
    scan = _scanned(io, url, key, pattern, count, wanted)
    if pattern is None:
        raise ValueError(f"params.{key} is required: a glob over the member names of the images, such as "
                         f"{example}; {url}: {_folders(scan)}")
    if not scan.members:
        raise ValueError(f"no member of {url} matches params.{key} {pattern!r}; {_folders(scan)}")
    if count is not None and len(scan.members) < count:
        raise ValueError(f"{url}: {len(scan.members)} members match params.{key} {pattern!r}, but "
                         f"params.{'pair_count' if key == 'pair_members' else 'count'} says {count}; "
                         f"{_folders(scan)}")
    names = Counter(m.name for m in scan.members)
    twice = [name for name, n in names.items() if n > 1]
    if twice:
        raise ValueError(f"{url} holds the member {twice[0]!r} twice; the plane order would be arbitrary")
    return scan.members


def _of_size(members: list[_Member], size: list[int] | None, bits: int | None, url: str) -> list[_Member]:
    """The images of `size` and, where it is given, of `bits` per sample, sorted by name; all of them when they
    have one size and none is given."""
    sizes = {(m.height, m.width) for m in members}
    if size is None and len(sizes) > 1:
        raise ValueError(f"the images of {url} differ in size and an array has one shape: give params.size "
                         f"[height, width] and bind one array per size; {_sizes(members)}")
    chosen = [m for m in members if (size is None or (m.height, m.width) == tuple(size))
              and (bits is None or m.depth == bits)]
    if not chosen:
        raise ValueError(f"no image of {url} is params.size {size}" + (f" with params.bits {bits}" if bits else "")
                         + f"; {_sizes(members)}")
    return sorted(chosen, key=lambda m: m.name)


def _paired(lead: list[_Member], mine: list[_Member], url: str, pair_url: str, pattern: str) -> list[_Member]:
    """For each image of `lead` (the other archive's, in plane order) this archive's member of the same file name."""
    by_file: dict[str, _Member] = {}
    for m in mine:
        if m.file in by_file:
            raise ValueError(f"{url}: {by_file[m.file].name} and {m.name} have the same file name; members are "
                             "paired by file name, so params.members must match one folder's files")
        by_file[m.file] = m
    files = Counter(m.file for m in lead)
    twice = [m.name for m in lead if files[m.file] > 1]
    if twice:
        raise ValueError(f"{pair_url}: {_listed(twice, len(twice))} have the same file name; members are paired "
                         "by file name, so params.pair_members must match one folder's files")
    missing = [m.file for m in lead if m.file not in by_file]
    if missing:
        raise ValueError(f"{len(missing)} of the {len(lead)} images of {pair_url} have no member of the same file "
                         f"name among those params.members {pattern!r} matches in {url}: "
                         f"{_listed(missing, len(missing))}. Narrow params.pair_members (and the raw's members) "
                         "to the images that have one")
    other = [(m, by_file[m.file]) for m in lead
             if (by_file[m.file].height, by_file[m.file].width) != (m.height, m.width)]
    if other:
        a, b = other[0]
        raise ValueError(f"{len(other)} of the {len(lead)} members paired by file name differ in size from their "
                         f"image, e.g. {b.name} is [{b.height}, {b.width}] and {a.name} [{a.height}, {a.width}] "
                         "(height, width); nothing is resampled, so narrow the globs to the pairs that agree")
    return [by_file[m.file] for m in lead]


class _Stack:
    """One member per z plane. A member is inflated and decoded when a region of its plane is read; the last one
    decoded is kept, so the patches of one image cost one decoding."""
    access = "plane"            # one member per z plane: any y/x region costs decoding the image whole
    voxel_size_nm = None        # nothing in the files is read as a pixel size (a PNG's pHYs is a print size)

    def __init__(self, io: IO, url: str, members: list[_Member], grey: bool, threshold: int | None):
        self._io, self._url, self._members, self._grey, self._threshold = io, url, members, grey, threshold
        first = members[0]
        samples = 1 if grey or threshold is not None else SAMPLES[first.kind]
        self.axes = "zyx" if samples == 1 else "zcyx"
        plane = (first.height, first.width) if samples == 1 else (samples, first.height, first.width)
        self.shape = (len(members), *plane)
        self.dtype = np.dtype("uint16" if threshold is None and first.depth == 16 else "uint8")
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(ax, slice(None)) for ax in self.axes[1:])
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._members))[z])[idx]   # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._members))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k as the array has it: (h, w), or (samples, h, w)."""
        if self._last is None or self._last[0] != k:
            m = self._members[k]
            name = f"{self._url}: {m.name}"
            data = _archive(self._io, self._url,
                            lambda raw: _Gunzip(raw, self._url, m.point).take(m.offset - m.point.out, m.size))
            self._last = (k, self._shown(_decoded(data, m, name), m, name))
        return self._last[1]

    def _shown(self, a: np.ndarray, m: _Member, name: str) -> np.ndarray:
        """The stored samples of one image, (h, w) or (h, w, samples), as this array's plane."""
        if self._threshold is None and not self._grey:
            return a if a.ndim == 2 else np.ascontiguousarray(np.moveaxis(a, -1, 0))
        if a.ndim == 3:
            a = _one_sample(a, m, name)
        if self._threshold is None or m.depth == 1:
            return a
        return (a >= self._threshold).astype(np.uint8)


def _decoded(data: bytes, m: _Member, name: str) -> np.ndarray:
    """The member's stored samples, (h, w) or (h, w, samples), checked against what its header said at open."""
    if data[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (it starts {data[:8]!r})")
    a = np.asarray(imagecodecs.png_decode(data))
    samples = SAMPLES[m.kind]
    shape = (m.height, m.width) if samples == 1 else (m.height, m.width, samples)
    dtype = np.dtype("uint16" if m.depth == 16 else "uint8")
    if a.shape != shape or a.dtype != dtype:
        raise ValueError(f"{name} decodes to {a.dtype} {a.shape}, but its header says {m.what}, {dtype} {shape} "
                         "(a PNG with a transparent colour, tRNS, decodes with an alpha sample; this snippet "
                         "does not read it)")
    if m.depth == 1:            # the decoder shows a 1 bit sample as 0 or 255; the file stores 0 or 1
        if ((a != 0) & (a != 255)).any():
            raise ValueError(f"{name}: a 1 bit PNG decoded to other values than 0 and 255")
        a = (a != 0).astype(np.uint8)
    return a


def _one_sample(a: np.ndarray, m: _Member, name: str) -> np.ndarray:
    """A colour image (h, w, samples) as one sample per pixel, when that loses nothing: its colour samples are
    equal in every pixel and its alpha, if it has one, is opaque everywhere."""
    if m.kind in ALPHA:
        full = np.iinfo(a.dtype).max
        clear = int((a[..., -1] != full).sum())
        if clear:
            raise ValueError(f"{name}: {clear} of its pixels have an alpha below {full}; this snippet reads one "
                             "sample per pixel only of an opaque image. Read the stored samples as c instead "
                             "(neither grey nor threshold), or leave the image out by the glob")
        a = a[..., :-1]
    first = a[..., 0]
    if a.shape[-1] > 1:
        differ = int((a[..., 1:] != first[..., None]).any(axis=-1).sum())
        if differ:
            raise ValueError(f"{name}: {differ} of its pixels have colour samples that differ (it is not a grey "
                             f"image stored as {KINDS[m.kind]}); this snippet converts no colour. Read the stored "
                             "samples as c instead (neither grey nor threshold), or leave the image out by the "
                             "glob")
    return first


def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _glob(value: object) -> bool:
    return value is None or (isinstance(value, str) and bool(value))


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    pattern, count, size, planes = p.get("members"), p.get("count"), p.get("size"), p.get("planes")
    bits = p.get("bits")
    grey, threshold = p.get("grey", False), p.get("threshold")
    pair_url, pair_pattern, pair_count = p.get("pair_url"), p.get("pair_members"), p.get("pair_count")
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the members of one archive, got {len(src.urls)} urls; bind one array per "
                         "archive, and name the archive a label is paired with in params.pair_url")
    url = src.urls[0]
    for key, value in (("members", pattern), ("pair_members", pair_pattern)):
        if not _glob(value):
            raise ValueError(f"params.{key} must be a member name or a glob over member names such as "
                             f"'images/*.png', got {value!r}")
    for key, value in (("count", count), ("pair_count", pair_count), ("planes", planes), ("threshold", threshold),
                       ("bits", bits)):
        if value is not None and not _whole(value):
            raise ValueError(f"params.{key} must be a positive whole number, got {value!r}")
    if size is not None and not _size(size):
        raise ValueError(f"params.size must be [height, width], two positive whole numbers, got {size!r}")
    if not isinstance(grey, bool):
        raise ValueError(f"params.grey must be true or false, got {grey!r}")
    if pair_url is not None and (not isinstance(pair_url, str) or "://" not in pair_url):
        raise ValueError(f"params.pair_url must be the url of the archive that holds the images, got {pair_url!r}")
    if pair_url is None and (pair_pattern is not None or pair_count is not None):
        raise ValueError("params.pair_members and params.pair_count belong to params.pair_url, which is not given")
    if pair_url is not None and count is not None:
        raise ValueError("params.count is not read with params.pair_url: the images' archive says which members "
                         "are wanted (pair_count), and the scan of this archive stops at the last of them")

    if pair_url is None:
        chosen = _of_size(_matched(io, url, "members", pattern, count), size, bits, url)
    else:
        lead = _matched(io, pair_url, "pair_members", pair_pattern, pair_count)
        mine = _matched(io, url, "members", pattern, None, frozenset(m.file for m in lead))
        chosen = _paired(_of_size(lead, size, bits, pair_url), mine, url, pair_url, pattern)
    if planes is not None and planes != len(chosen):
        raise ValueError(f"params.planes is {planes}, but the globs, counts, size and bits choose {len(chosen)} "
                         "images")

    for m in chosen:
        if m.kind not in SAMPLES or m.depth not in ((1, 8, 16) if m.kind == 0 else (8, 16)):
            raise ValueError(f"{url}: {m.name} is a {m.what} PNG; this snippet reads grey PNGs of 1, 8 and 16 bit "
                             "and RGB or alpha PNGs of 8 and 16 bit, not a palette or a 2 or 4 bit image, whose "
                             f"stored values the decoder replaces or rescales; {_kinds(chosen)}")
    if threshold is not None:
        most = min([(1 << m.depth) - 1 for m in chosen if m.depth > 1], default=None)
        if most is not None and threshold > most:
            raise ValueError(f"params.threshold is {threshold}, but images of {url} have values up to {most} "
                             f"only; {_kinds(chosen)}")
    elif len({m.depth for m in chosen}) > 1 or (not grey and len({m.kind for m in chosen}) > 1):
        raise ValueError(f"the {len(chosen)} images of {url} are not of one kind: {_kinds(chosen)}. An array has "
                         "one dtype and one number of samples: choose the images of one bit depth with params.bits "
                         "(one array per depth), read grey images stored as colour as one sample with grey: true, "
                         "read masks as 0 and 1 with params.threshold (a 1 bit image as stored, an 8 or 16 bit "
                         "image 1 where its value is the threshold or more), or narrow the glob to one kind")
    return _Stack(io, url, chosen, grey, threshold)
