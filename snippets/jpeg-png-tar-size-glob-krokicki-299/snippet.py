"""One image per member (JPEG or PNG, told apart by the member's first bytes) of a plain, uncompressed tar
archive, the members chosen by a glob over their names and, where the images of a folder differ in height and
width, by `size`: one array holds the files of one size, unpadded, and a tar binds as one array per size. The
files are stacked along z in name order; a colour member's samples are a `c` axis (`zcyx`).

The url is the tar's own, and the tar is never fetched whole. A tar has no index: its members lie one after
another, each behind a 512-byte header that states its name and size. `open_array` walks those headers by range
reads, from the tar's first byte or from the header at `start`, to the `count`-th match or the tar's end. A
member of 4 MiB or more is hopped over, its body not asked for. Behind smaller members the walk reads on, in
reads that double up to 32 MiB (four requests of 8 MiB at once). As it passes a matched member it reads the
image header in the member's first bytes (the JPEG frame header, the PNG IHDR chunk), which states height,
width, samples and bit depth: every file's size is known at open, and no pixel is decoded there. The walk of a
tar is kept for the job, so the arrays that bind one tar size by size walk it once. `read` takes one member by
range and decodes it.

An error for a param that is missing or does not fit lists what the tar offers: its folders with their file
counts and header bytes, or the sizes of the matched files, each written as the `size` and `planes` that bind
it."""
import io as stdio
import tarfile
from fnmatch import fnmatchcase
from typing import BinaryIO, Callable, NamedTuple, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "jpeg-png-tar-size-glob-krokicki-299"
RECORD = 512            # a tar is a sequence of 512-byte records: headers, and bodies padded to a multiple of it
BLOCK = 1 << 20         # what io asks a host for at least, and keeps: a read is free up to the end of its block
AHEAD = 32 * BLOCK      # the most the walk asks for at a time: four of io's requests (8 MiB each), sent at once
NEAR = 4 * BLOCK        # a member shorter than this is small: the walk reads through it instead of hopping over
LISTED = 256            # files a listing walk (no params.members) reads when params.count does not say
SHOWN = 40              # folders, or sizes, quoted in an error that lists what the tar offers
KEPT = 16               # walks kept for the job (one per tar, start, glob and count)
PEEK = 32               # first bytes of a member: the magic bytes, and a PNG's IHDR chunk
JPEG_STEP = 1 << 16     # bytes of a JPEG read at a time in search of its frame header (it lies behind the EXIF)
GLOB_CHARS = "*?["
PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
PNG_SAMPLES = {0: 1, 2: 3, 4: 2, 6: 4}      # colour type -> samples: grey, RGB, grey + alpha, RGBA
JPEG_FRAMES = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}     # SOF0..SOF15: the markers of a frame header
T = TypeVar("T")


class _Member(NamedTuple):
    name: str           # as the tar spells it, a leading ./ aside
    header: int         # byte of the member's first header record (its pax or GNU long-name record, if it has one)
    offset: int         # byte of the member's data
    size: int


class _Kind(NamedTuple):
    shape: tuple[int, ...]  # (Y, X) or (C, Y, X)
    dtype: np.dtype


class _Walk(NamedTuple):
    files: list[_Member]    # every regular file the walk passed, in archive order
    found: list[_Member]    # those that matched
    kinds: list[_Kind]      # what the image header of each of `found` says (empty for a listing walk)
    start: int              # byte of the header the walk began at
    end: int                # byte the walk stopped at: the next header, or the tar's end
    whole: bool             # the walk reached the tar's end
    size: int               # of the tar


_WALKS: dict[tuple, tuple[IO, _Walk]] = {}      # (id of the job's io, url, start, glob, count) -> that io, its walk


class _Window(stdio.RawIOBase):
    """The tar as the walk reads it: a header here, the next one a member further on. A read that is not in the
    bytes it holds takes `reach` bytes from the start of its 1 MiB block, which the walk sets: one block behind a
    long member, whose body is thus not asked for, and up to AHEAD behind small ones, whose headers then cost no
    request of their own."""

    def __init__(self, raw: BinaryIO):
        self._raw, self.size = raw, raw.seek(0, 2)
        self._pos, self._at, self._data = 0, 0, b""
        self.reach = BLOCK

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self.size)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        end = self.size if n is None or n < 0 else min(self.size, self._pos + n)
        if end <= self._pos:
            return b""
        if self._pos < self._at or end > self._at + len(self._data):
            stop = min(self.size, max(end, self._pos // BLOCK * BLOCK + self.reach))
            self._raw.seek(self._pos)
            self._at, self._data = self._pos, self._raw.read(stop - self._pos)
            if len(self._data) != stop - self._pos:
                raise OSError(f"bytes {self._pos}..{stop} of the tar read back as {len(self._data)} bytes")
        data = self._data[self._pos - self._at:end - self._at]
        self._pos = end
        return data

    def readall(self) -> bytes:
        return self.read()

    def readinto(self, b) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)


def _part(raw: BinaryIO, m: _Member, at: int, n: int) -> bytes:
    """Bytes [at, at + n) of the member, cut at its end."""
    n = min(n, m.size - at)
    if n <= 0:
        return b""
    raw.seek(m.offset + at)
    data = raw.read(n)
    if len(data) != n:
        raise OSError(f"{m.name}: bytes {at}..{at + n} of the member read back as {len(data)} bytes")
    return data


def _png_kind(head: bytes, name: str) -> _Kind:
    """What a PNG's IHDR chunk, which follows the signature, says the image is."""
    if len(head) < 26 or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG signature without an IHDR chunk behind it")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    depth, colour = head[24], head[25]
    if colour == 3 or depth < 8:
        raise ValueError(f"{name}: a palette or 1/2/4-bit PNG; the decoder would replace the stored indices by "
                         "palette colours or rescale them to 0..255, so this snippet does not read it")
    if colour not in PNG_SAMPLES or depth not in (8, 16) or not height or not width:
        raise ValueError(f"{name}: a PNG of {height} x {width}, colour type {colour}, bit depth {depth} is not read")
    samples = PNG_SAMPLES[colour]
    return _Kind((height, width) if samples == 1 else (samples, height, width), np.dtype(f"uint{depth}"))


def _jpeg_kind(raw: BinaryIO, m: _Member) -> _Kind:
    """What a JPEG's frame header says the image is. The header lies behind the application segments (EXIF, a
    thumbnail), each of which states its length, so the file is read in steps only as far as the header."""
    data = bytearray()

    def have(n: int) -> None:
        while len(data) < n:
            more = _part(raw, m, len(data), max(JPEG_STEP, n - len(data)))
            if not more:
                raise ValueError(f"{m.name}: the JPEG ends before its frame header")
            data.extend(more)

    at = 2
    while True:
        have(at + 4)
        marker = data[at + 1]
        if data[at] != 0xFF or marker in (0x00, 0xD9, 0xDA):
            raise ValueError(f"{m.name}: no JPEG frame header before the image data")
        if marker == 0xFF:                                  # a fill byte before a marker
            at += 1
        elif marker == 0x01 or 0xD0 <= marker <= 0xD8:      # markers that stand alone
            at += 2
        elif marker in JPEG_FRAMES:
            have(at + 10)
            depth, samples = data[at + 4], data[at + 9]
            height, width = int.from_bytes(data[at + 5:at + 7], "big"), int.from_bytes(data[at + 7:at + 9], "big")
            if not height or not width or not samples:
                raise ValueError(f"{m.name}: a JPEG frame header of {height} x {width} with {samples} samples "
                                 "is not read")
            return _Kind((height, width) if samples == 1 else (samples, height, width),
                         np.dtype("uint8" if depth <= 8 else "uint16"))
        else:
            at += 2 + int.from_bytes(data[at + 2:at + 4], "big")


def _kind(raw: BinaryIO, m: _Member) -> _Kind:
    """The plane shape and dtype of a member from its first bytes; no pixel is decoded."""
    head = _part(raw, m, 0, PEEK)
    if head[:8] == PNG:
        return _png_kind(head, m.name)
    if head[:3] == JPEG:
        return _jpeg_kind(raw, m)
    raise ValueError(f"{m.name}: not a JPEG or PNG file (it starts {head[:8]!r}); params.members is to match "
                     "the images only")


def _walk(base: BinaryIO, url: str, start: int, wanted: Callable[[str], bool], count: int | None,
          probe: bool) -> _Walk:
    """The regular files of the tar from the header at byte `start`, header by header, up to the `count`-th one
    `wanted` takes, or to the tar's end when `count` is None or is not reached; with `probe`, the image header
    of each wanted file, read as the walk passes it."""
    raw = _Window(base)
    size = raw.size
    if start >= size:
        raise ValueError(f"params.start {start} lies behind the end of {url} ({size} bytes)")
    raw.seek(start)
    try:        # tarfile takes bytes that are no header for the tar's end, unless they are its first: say so here
        tarfile.TarInfo.frombuf(raw.read(RECORD), tarfile.ENCODING, "surrogateescape")
    except tarfile.HeaderError as e:
        raise ValueError(f"{url}: byte {start} is not the start of a tar header ({e}). " + (
            "The file is not a plain tar: a tar.gz, tar.bz2 or zip needs another snippet" if start == 0 else
            "params.start must be the byte of a member's header, as this snippet's listing gives it")) from None
    raw.seek(start)
    files: list[_Member] = []
    found: list[_Member] = []
    kinds: list[_Kind] = []
    whole = True
    try:
        with tarfile.open(fileobj=raw, mode="r:") as tar:
            for info in tar:
                if not info.isreg() or info.issparse():
                    continue
                m = _Member(info.name.removeprefix("./"), info.offset, info.offset_data, info.size)
                if m.offset + m.size > size:
                    raise ValueError(f"{url} ends at byte {size}, inside its member {m.name!r} (bytes {m.offset} "
                                     f"to {m.offset + m.size}); the archive is cut short")
                # what the next read that leaves the bytes in hand asks for: more behind each small file, one
                # block behind a long one
                raw.reach = min(2 * raw.reach, AHEAD) if m.size < NEAR else BLOCK
                files.append(m)
                if wanted(m.name):
                    found.append(m)
                    if probe:
                        kinds.append(_kind(raw, m))
                    if len(found) == count:
                        whole = False
                        break
            end = tar.offset
    except tarfile.TarError as e:
        raise ValueError(f"{url} is not read as a plain tar from byte {start}: {e}") from None
    if whole and end < size:
        raw.seek(end)
        if any(raw.read(RECORD)):       # the end of a tar is a record of zeros, or the end of the file
            raise ValueError(f"{url}: byte {end} is neither a tar header nor the tar's end; the archive is damaged")
    return _Walk(files, found, kinds, start, min(end, size), whole, size)


def _folders(walk: _Walk) -> str:
    """What the walk saw, for an error: each folder with its number of files, their extensions and the byte of
    its first file's header, in archive order; and where the walk stopped."""
    folders: dict[str, tuple[int, dict[str, int]]] = {}
    for m in walk.files:
        folder, _, base = m.name.rpartition("/")
        ext = "." + base.rpartition(".")[2] if "." in base[1:] else "no extension"
        counts = folders.setdefault(folder + "/" if folder else "(top level)", (m.header, {}))[1]
        counts[ext] = counts.get(ext, 0) + 1
    listed = [f"{folder!r} ({sum(counts.values())} files: "
              f"{', '.join(f'{n} {ext}' for ext, n in sorted(counts.items()))}; first header at byte {header})"
              for folder, (header, counts) in folders.items()]
    more = f", ... ({len(listed)} folders in all)" if len(listed) > SHOWN else ""
    span = (f"that is every file from byte {walk.start} to the tar's end" if walk.whole else
            f"the walk stopped after {len(walk.files)} files, at byte {walk.end} of {walk.size}: the last folder "
            f"may hold more, and params.start: {walk.end} walks on from there")
    if not listed:
        return f"the tar holds no file from byte {walk.start} on"
    return f"the tar's folders from byte {walk.start}, in its order: {', '.join(listed[:SHOWN])}{more}; {span}"


def _samples(kind: _Kind) -> int:
    return kind.shape[0] if len(kind.shape) == 3 else 1


def _describe(kind: _Kind) -> str:
    return f"{kind.dtype} {' x '.join(map(str, kind.shape))} ({'c, y, x' if len(kind.shape) == 3 else 'y, x'})"


def _sizes(by_kind: dict[_Kind, list[_Member]]) -> str:
    """The sizes of the matched files, for an error: the most frequent first, each as the params that bind it
    (`size`, as [height, width], or [samples, height, width] where files of one height and width differ in
    samples; `planes`, its number of files), what its files are, and one of their names."""
    shared: dict[tuple[int, ...], int] = {}
    for kind in by_kind:
        shared[kind.shape[-2:]] = shared.get(kind.shape[-2:], 0) + 1
    listed = []
    for kind, members in sorted(by_kind.items(), key=lambda item: (-len(item[1]), item[0].shape, str(item[0].dtype))):
        size = list(kind.shape[-2:]) if shared[kind.shape[-2:]] == 1 else [_samples(kind), *kind.shape[-2:]]
        listed.append(f"size: {size}, planes: {len(members)} ({_describe(kind)}, e.g. {members[0].name!r})")
    more = f"; ... ({len(listed)} sizes in all)" if len(listed) > SHOWN else ""
    return "; ".join(listed[:SHOWN]) + more


class _Images:
    def __init__(self, io: IO, url: str, members: list[_Member], kind: _Kind, stacked: bool):
        self._io, self._url, self._members, self._kind = io, url, members, kind
        self.dtype = kind.dtype
        self.axes = ("z" if stacked else "") + ("cyx" if len(kind.shape) == 3 else "yx")
        self.shape = ((len(members),) if stacked else ()) + kind.shape
        self.access = "plane"           # one member per z plane: any region of it costs the whole member
        self.voxel_size_nm = None       # JPEG/PNG resolution fields describe print size
        self._last: tuple[int, np.ndarray] | None = None    # the last member decoded: c planes are read one by one

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in self.axes if k != "z")
        if "z" not in self.axes:
            return self._plane(0)[idx]
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._members))[sel])[idx]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._members))[sel]]
        if not planes:
            return np.empty((0,) + np.empty(self._kind.shape, self.dtype)[idx].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Member k decoded, as (Y, X) or (C, Y, X), checked against what its header said at open."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        m = self._members[k]
        data = _archive(self._io, self._url, lambda raw: _part(raw, m, 0, m.size))
        if data[:8] == PNG:
            a = np.asarray(imagecodecs.png_decode(data))
        elif data[:3] == JPEG:
            a = np.asarray(imagecodecs.jpeg_decode(data))
        else:       # the walk saw an image here: the bytes at the url are no longer those
            raise ValueError(f"{m.name}: not a JPEG or PNG file (it starts {data[:8]!r})")
        if a.ndim == 3:
            a = np.ascontiguousarray(np.moveaxis(a, 2, 0))
        if a.shape != self._kind.shape or a.dtype != self.dtype:
            raise ValueError(f"{m.name}: decoded to {a.dtype} {a.shape}, its header said {_describe(self._kind)}; "
                             "a PNG with a transparency chunk or a JPEG in a colour space the decoder converts "
                             "is not read by this snippet")
        self._last = (k, a)
        return a


def _archive(io: IO, url: str, work: Callable[[BinaryIO], T]) -> T:
    """`work` on the tar opened by range; on the whole file, staged once, when the server has no Range or
    Content-Length (NeedsFetch, which a server that ignores Range raises at the first read)."""
    try:
        with io.open(url) as raw:
            return work(raw)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as raw:
            return work(raw)


def _indexed(io: IO, url: str, start: int, pattern: str, count: int | None) -> _Walk:
    """The walk for these params with every matched file's image header: made once in a job, so the arrays that
    bind one tar size by size share it."""
    key = (id(io), url, start, pattern, count)
    kept = _WALKS.get(key)
    if kept is not None and kept[0] is io:
        return kept[1]

    def wanted(name: str) -> bool:      # ._<name> is the AppleDouble file macOS tar writes beside <name>: no image
        return fnmatchcase(name, pattern) and not name.rpartition("/")[2].startswith("._")

    walk = _archive(io, url, lambda raw: _walk(raw, url, start, wanted, count, True))
    while len(_WALKS) >= KEPT:
        del _WALKS[next(iter(_WALKS))]
    _WALKS[key] = (io, walk)        # holding io keeps its id from naming another job's
    return walk


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the members of one tar, got {len(src.urls)} urls")
    url = src.urls[0]
    pattern, size, planes = src.params.get("members"), src.params.get("size"), src.params.get("planes")
    count, start = src.params.get("count"), src.params.get("start", 0)
    if pattern is not None and (not isinstance(pattern, str) or not pattern):
        raise ValueError(f"params.members must be a member name or a glob over member names, got {pattern!r}")
    if count is not None and (not _whole(count) or count < 1):
        raise ValueError(f"params.count must be a positive integer, got {count!r}")
    if not _whole(start) or start < 0 or start % RECORD:
        raise ValueError(f"params.start must be the byte of a tar header, a multiple of {RECORD}, got {start!r}")
    if planes is not None and (not _whole(planes) or planes < 1):
        raise ValueError(f"params.planes must be a positive integer, got {planes!r}")
    if size is not None and not (isinstance(size, (list, tuple)) and len(size) in (2, 3)
                                 and all(_whole(n) and n > 0 for n in size)):
        raise ValueError(f"params.size must be [height, width] or [samples, height, width] in pixels, got {size!r}")
    if pattern is None:     # nothing to read: say what the tar offers, from a walk that is bounded
        walk = _archive(io, url, lambda raw: _walk(raw, url, start, lambda name: True, count or LISTED, False))
        raise ValueError(f"params.members is needed: a glob over the names of the files in {url}, "
                         f"e.g. <folder>/*.jpg; {_folders(walk)}")
    stacked = any(ch in pattern for ch in GLOB_CHARS)
    if count is None and not stacked:
        count = 1               # a plain name is one member: the walk stops at it

    walk = _indexed(io, url, start, pattern, count)
    if not walk.found:
        raise ValueError(f"no file of {url} matches params.members {pattern!r}; {_folders(walk)}")
    if count is not None and len(walk.found) < count:
        raise ValueError(f"{len(walk.found)} files of {url} match params.members {pattern!r}, params.count says "
                         f"{count}; {_folders(walk)}")
    by_name: dict[str, _Member] = {}
    by_kind: dict[_Kind, list[_Member]] = {}
    for m, kind in zip(walk.found, walk.kinds):
        if m.name in by_name:
            raise ValueError(f"{url} holds the member {m.name!r} twice (headers at bytes {by_name[m.name].header} "
                             f"and {m.header}); the plane order would be arbitrary")
        by_name[m.name] = m
        by_kind.setdefault(kind, []).append(m)
    matched = f"the {len(walk.found)} files params.members {pattern!r} matches in {url}"
    if size is None:
        if len(by_kind) > 1:
            raise ValueError(f"{matched} are not of one size, and one array holds files of one size, unpadded; "
                             f"give params.size (and params.planes), one array per size: {_sizes(by_kind)}")
        fits = list(by_kind)
    else:
        fits = [kind for kind in by_kind
                if list(kind.shape[-2:]) == list(size[-2:]) and (len(size) == 2 or _samples(kind) == size[0])]
        if not fits:
            raise ValueError(f"none of {matched} is of params.size {list(size)}; they are: {_sizes(by_kind)}")
        if len(fits) > 1:
            raise ValueError(f"the files of params.size {list(size)} among {matched} are not of one type: "
                             f"{_sizes({kind: by_kind[kind] for kind in fits})}; give size as [samples, height, "
                             "width]. Files that differ in bit depth alone are not told apart by a param")
    chosen = sorted(by_kind[fits[0]])       # by name: _Member's first field, and no two share one
    if planes is not None and len(chosen) != planes:
        raise ValueError(f"{len(chosen)} of {matched} are {_describe(fits[0])}, params.planes says {planes}; "
                         f"they are: {_sizes(by_kind)}")
    return _Images(io, url, chosen, fits[0], stacked)
