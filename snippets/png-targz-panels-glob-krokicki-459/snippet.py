"""Grey PNG montages, members of a gzip-compressed tar archive chosen by a glob over their names: each image holds
several equally wide panels side by side along x (the channels of one field of view, flattened into one picture),
and is presented with the panels as a `c` axis, one image per z plane (`zcyx`).

Panel k of an image is its columns k * width / panels to (k + 1) * width / panels - 1, so plane (z, c) is panel c
of image z and x runs inside one panel: no crop straddles the seam between two channels. Nothing is resampled.

A tar.gz has no index and cannot be read by range, so the archive is inflated from its first byte once, at open:
the compressed bytes come through `io.open` (range requests, cached in blocks, counted against the job's cap) up
to the last member wanted (`count`) or the archive's end. That pass reads the PNG header (IHDR) of every member
the glob matches, so heights, widths and bit depths are known, and checked against each other and against
`panels`, before any pixel is read. The pass keeps no pixels. It keeps, for each member, a copy of the inflater's
state at the 1 MiB step of the archive the member starts in; `read` re-enters the stream there, so a plane costs
its own member and at most 1 MiB of compressed bytes before it, from the block cache, not the archive again."""
import struct
import tarfile
import zlib
from fnmatch import fnmatchcase
from typing import Any, BinaryIO, Callable, NamedTuple, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, BudgetExceeded, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "png-targz-panels-glob-krokicki-459"
STEP = 1 << 20          # compressed bytes inflated at a time; the stream can be re-entered at each: io's cache block
SCAN_READ = 32 << 20    # the most compressed bytes asked of io at a time during the scan: four 8 MiB range requests
                        # side by side. The scan asks for 1 MiB first and doubles, so an early member stays cheap
LIST_BYTES = 16 << 20   # the compressed bytes a pass without `members` reads to say what folders the archive has
LIST_READ = 4 << 20     # the most asked of io at a time during that pass, so it ends near LIST_BYTES
TAR_READ = 16 << 10     # tarfile's stream buffer: it copies what is left of it at every read, and an archive of
                        # small members is read some five times a member, so a large one costs the scan its time
GLOB_CHARS = "*?["
GZIP = b"\x1f\x8b"
PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 29               # a PNG's signature (8) and its IHDR chunk up to the interlace byte
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
FOLDERS_SHOWN = 60
SIZES_SHOWN = 12
MOST_PANELS = 64        # the divisors of a width that an error lists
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


class _Folder(NamedTuple):
    files: int          # the regular files directly in the folder that the pass saw
    first: str          # the name of the first of them, without the folder


class _Scan(NamedTuple):
    """What one pass over the archive found."""
    members: list[_Member]          # the regular members whose names match the glob, in archive order
    folders: dict[str, _Folder]     # every folder the pass saw, in archive order
    read: int                       # the compressed bytes the pass inflated
    whole: bool                     # whether the pass reached the archive's end


class _Gunzip:
    """The inflated stream of a gzip file, read forward from its start or from a re-entry point. It inflates one
    STEP only when everything inflated so far has been handed out, so `point`, the state before the last step,
    never lies behind a byte the reader has not been given yet."""

    def __init__(self, raw: BinaryIO, url: str, point: _Point | None = None, most: int = STEP):
        self._raw, self._url, self._ask, self._most = raw, url, STEP, most  # compressed bytes asked of io next, at most
        self._d = point.state.copy() if point else zlib.decompressobj(31)
        self.at = point.at if point else 0              # compressed bytes inflated
        self._out = point.out if point else 0           # tar bytes produced
        self._block, self._used = b"", 0                # compressed bytes read from io, and how many are inflated
        self._buf = bytearray()                         # produced, not handed out yet
        self.point = point or _Point(0, 0, self._d.copy())
        raw.seek(self.at)

    def _step(self) -> bool:
        """Inflate the next STEP of compressed bytes into the buffer; False at the end of the file."""
        if self._used >= len(self._block):
            self._block, self._used = self._raw.read(self._ask), 0
            self._ask = min(2 * self._ask, self._most)
            if not self._block:
                return False
            if self.at == 0 and self._block[:2] != GZIP:
                raise ValueError(f"{self._url} is not a gzip stream (it starts {self._block[:8]!r}); {NAME} reads "
                                 "a gzip-compressed tar (.tar.gz, .tgz, or a .tar name on a gzip stream), not a "
                                 "plain tar, a zip or another compression")
        self.point = _Point(self.at, self._out, self._d.copy())
        data = memoryview(self._block)[self._used:self._used + STEP]
        self._used, self.at = self._used + len(data), self.at + len(data)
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


def _folders(scan: _Scan) -> str:
    """What the archive offers a glob: the folders the pass saw, in archive order, with the number of files
    directly in each and the name of the first, and how far into the archive the pass went."""
    shown = [f"{folder} ({f.files} file{'s' * (f.files != 1)}, the first {f.first})"
             for folder, f in scan.folders.items()]
    reach = ("the archive has" if scan.whole
             else f"the first {scan.read} compressed bytes of the archive (the pass stopped there) have")
    return (f"{reach} " + (", ".join(shown[:FOLDERS_SHOWN]) or "no regular files")
            + (f", ... ({len(shown)} folders)" if len(shown) > FOLDERS_SHOWN else ""))


def _scan_archive(io: IO, url: str, pattern: str | None, count: int | None) -> _Scan:
    """One pass over the archive: the regular members whose names match `pattern` with what their PNG headers
    state, the first `count` of them or, when it is None, all (which reads the archive to its end). Without a
    pattern the pass only counts the files of each folder, and stops after LIST_BYTES compressed bytes."""
    def scan(raw: BinaryIO) -> _Scan:
        members: list[_Member] = []
        folders: dict[str, _Folder] = {}
        gz = _Gunzip(raw, url, most=SCAN_READ if pattern is not None else LIST_READ)
        whole = True
        try:
            with tarfile.open(fileobj=gz, mode="r|", bufsize=TAR_READ) as tar:
                for info in tar:
                    if pattern is None and gz.at >= LIST_BYTES:
                        whole = False
                        break
                    if not info.isreg():
                        continue
                    folder, _, base = info.name.rpartition("/")
                    folder = folder + "/" if folder else "(top level)"
                    seen = folders.get(folder)
                    folders[folder] = _Folder(seen.files + 1, seen.first) if seen else _Folder(1, base)
                    if pattern is None or not fnmatchcase(info.name, pattern):
                        continue
                    point = gz.point    # before the member's first bytes are read, which may inflate a step more
                    if point.out > info.offset_data:
                        raise RuntimeError(f"{info.name}: the stream was inflated past the member's start")
                    head = tar.extractfile(info).read(HEAD) if info.size else b""
                    members.append(_Member(info.name, info.offset_data, info.size, point,
                                           *_ihdr(head, f"{url}: {info.name}")))
                    if len(members) == count:
                        whole = False
                        break
        except BudgetExceeded as e:     # the cap holds; the error also says what the bytes spent have shown
            found = _Scan(members, folders, gz.at, False)
            raise BudgetExceeded(f"{e}; the pass over the archive had found {len(members)} members matching "
                                 f"params.members {pattern!r}"
                                 + (f" of the {count} that params.count says" if count else "")
                                 + f": {_folders(found)}") from e
        return _Scan(members, folders, gz.at, whole)

    return _archive(io, url, scan)


def _divisors(width: int) -> str:
    return ", ".join(str(d) for d in range(1, min(width, MOST_PANELS) + 1) if width % d == 0)


def _sizes(members: list[_Member]) -> str:
    """The heights and widths of the images, most frequent first, with one image of each."""
    by_size: dict[tuple[int, int], list[_Member]] = {}
    for m in members:
        by_size.setdefault((m.height, m.width), []).append(m)
    ranked = sorted(by_size.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    shown = [f"{h}x{w} ({len(ms)} image{'s' * (len(ms) != 1)}, e.g. {ms[0].name})" for (h, w), ms in ranked]
    return (", ".join(shown[:SIZES_SHOWN])
            + (f", ... ({len(shown)} sizes)" if len(shown) > SIZES_SHOWN else ""))


class _Panels:
    """One member per z plane, its panels on c. A member is inflated and decoded when a region of its plane is
    read; the last one decoded is kept, so the panels and patches of one image cost one decoding."""
    axes = "zcyx"
    access = "plane"            # one member per z plane: a PNG is one deflate stream, so any region of any of its
                                # panels costs inflating and decoding the member whole
    voxel_size_nm = None        # nothing in the files is read as a pixel size (a PNG's pHYs is a print size)

    def __init__(self, io: IO, url: str, members: list[_Member], panels: int):
        self._io, self._url, self._members, self._panels = io, url, members, panels
        first = members[0]
        self._plane_shape = (panels, first.height, first.width // panels)
        self.shape = (len(members), *self._plane_shape)
        self.dtype = np.dtype("uint8" if first.depth == 8 else "uint16")
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in "cyx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return np.array(self._image(range(len(self._members))[z])[idx])     # IndexError when out of range
        planes = [self._image(k)[idx] for k in range(len(self._members))[z]]
        if not planes:          # an empty z range, as numpy
            empty = np.broadcast_to(np.zeros((), self.dtype), self._plane_shape)[idx]
            return np.empty((0, *empty.shape), self.dtype)
        return np.stack(planes)

    def _image(self, k: int) -> np.ndarray:
        """Member k decoded and cut into its panels, (c, y, x), checked against what its header said at open."""
        if self._last is None or self._last[0] != k:
            m = self._members[k]
            name = f"{self._url}: {m.name}"
            data = _archive(self._io, self._url,
                            lambda raw: _Gunzip(raw, self._url, m.point).take(m.offset - m.point.out, m.size))
            if data[:8] != PNG:
                raise ValueError(f"{name} is not a PNG (it starts {data[:8]!r})")
            a = np.asarray(imagecodecs.png_decode(data))
            if a.ndim != 2 or a.dtype != self.dtype:
                raise ValueError(f"{name} decodes to {a.dtype} {a.shape}, not to one {self.dtype} sample per pixel "
                                 "(a grey PNG with a transparent colour decodes with an alpha sample)")
            if a.shape != (m.height, m.width):
                raise ValueError(f"{name} decodes to {a.shape[0]}x{a.shape[1]} (height x width), but its header "
                                 f"says {m.height}x{m.width}")
            c, h, w = self._plane_shape
            # (y, c * w + x) -> (c, y, x): panel c is the columns c * w .. (c + 1) * w - 1
            self._last = (k, np.ascontiguousarray(a.reshape(h, c, w).transpose(1, 0, 2)))
        return self._last[1]


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    pattern, count, panels = p.get("members"), p.get("count"), p.get("panels")
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the members of one archive, got {len(src.urls)} urls; bind one array per "
                         "archive")
    url = src.urls[0]
    if pattern is not None and (not isinstance(pattern, str) or not pattern):
        raise ValueError("params.members must be a member name or a glob over member names such as "
                         f"'crops/*.png', got {pattern!r}")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if panels is not None and not _whole(panels):
        raise ValueError(f"params.panels must be a positive whole number, got {panels!r}")
    if pattern is None:
        raise ValueError("params.members is required: a glob over the member names of the images, such as "
                         f"'<folder>/*.png'; {url}: {_folders(_scan_archive(io, url, None, None))}")
    if panels is None:
        count = 1               # the first match says what a file offers; the others are not needed to say it
    elif count is None and not any(ch in pattern for ch in GLOB_CHARS):
        count = 1               # a plain name is one member: the scan stops at it

    scan = _scan_archive(io, url, pattern, count)
    found = scan.members
    if not found:
        raise ValueError(f"no member of {url} matches params.members {pattern!r}; {_folders(scan)}")
    if count is not None and len(found) < count:
        raise ValueError(f"{url}: {len(found)} members match params.members {pattern!r}, params.count says {count}; "
                         f"{_folders(scan)}")
    first = found[0]
    by_name: dict[str, _Member] = {}
    for m in found:
        if m.name in by_name:
            raise ValueError(f"{url} holds the member {m.name!r} twice; the plane order would be arbitrary")
        by_name[m.name] = m
        if m.kind != 0 or m.depth not in (8, 16):
            raise ValueError(f"{url}: {m.name} is a {m.depth} bit {KINDS.get(m.kind, f'colour type {m.kind}')} PNG "
                             f"of {m.height}x{m.width} (height x width); {NAME} reads 8 and 16 bit grey PNGs (one "
                             "sample per pixel), whose panels are side by side along x")
        if m.depth != first.depth:
            raise ValueError(f"{url}: {m.name} is a {m.depth} bit PNG, but the first image, {first.name}, is "
                             f"{first.depth} bit; all images of one array must agree")
    offers = (f"{first.name} is {first.height} rows by {first.width} columns (height x width), {first.depth} bit "
              f"grey; its width divides evenly into {_divisors(first.width)} panels"
              + (f", and panels as wide as they are high would be {first.width // first.height} (panels: "
                 f"{first.width // first.height})" if first.width % first.height == 0 else ""))
    if panels is None:
        raise ValueError("params.panels is required: the number of equally wide panels each image holds side by "
                         f"side along x. What the first image that params.members matches offers: {offers}. Which "
                         "number it is, and what each panel shows, comes from the dataset's description of its "
                         "files")
    if any((m.height, m.width) != (first.height, first.width) for m in found):
        raise ValueError(f"the {len(found)} images that params.members {pattern!r} matches in {url} differ in size "
                         f"(height x width): {_sizes(found)}. All images of one array must have one size; narrow "
                         "the glob to the images of one size")
    if first.width % panels:
        raise ValueError(f"params.panels is {panels}, but the images are {first.height} rows by {first.width} "
                         f"columns (height x width), which does not divide into {panels} equally wide panels: "
                         f"{offers}")
    return _Panels(io, url, [by_name[name] for name in sorted(by_name)], panels)
