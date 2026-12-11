"""One image per member (PNG or JPEG, told apart by the member's first bytes) of a plain, uncompressed tar
archive, the members chosen by a glob over their names and stacked along z. A colour member's samples are a `c`
axis (`zcyx`). The planes are ordered by member name, or by `key`, a regular expression that takes the part of
the name two arrays share.

The url is the tar's own, and the tar is never fetched whole. A tar has no index: its members lie one after
another, each behind a 512-byte header that states its name and size. `open_array` walks those headers by range
reads, from the tar's first byte or from the header at `start`, to the `count`-th match or the tar's end, going
from one header to the next by the size field. A member of 4 MiB or more is hopped over: its body is not asked
for, and its header costs one request. Behind a smaller member the walk reads on, 8 MiB a request, so that a
request holds several headers and not one: a host that limits requests (Zenodo) serves a folder of small files
in a fraction of the time, for bytes that reading the planes needs anyway. It then reads the first bytes of
each matched member (the PNG IHDR chunk, the JPEG frame header), which state the image's size, samples and bit
depth, so that members of differing size are found at open; no pixel is decoded there. `read` takes one member
by range and decodes it.

Without `members`, or when the glob matches nothing, the error lists the folders the walk saw: how many files
each holds, of which extensions, and the byte its first header is at."""
import io as stdio
import re
import tarfile
from fnmatch import fnmatchcase
from typing import BinaryIO, Callable, NamedTuple, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "png-jpeg-tar-glob-krokicki-171"
RECORD = 512            # a tar is a sequence of 512-byte records: headers, and bodies padded to a multiple of it
BLOCK = 1 << 20         # what io asks a host for at least, and keeps: a read is free up to the end of its block
AHEAD = 8 * BLOCK       # what the walk asks for at a time behind a small member: the most io puts in one request
NEAR = AHEAD // 2       # a member shorter than this is small: a request of AHEAD then holds two headers or more
LISTED = 256            # files a listing walk (no params.members) reads when params.count does not say
SHOWN = 40              # folders, or sizes, quoted in an error that lists what the tar offers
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


class _Walk(NamedTuple):
    files: list[_Member]    # every regular file the walk passed, in archive order
    found: list[_Member]    # those that matched
    start: int              # byte of the header the walk began at
    end: int                # byte the walk stopped at: the next header, or the tar's end
    whole: bool             # the walk reached the tar's end
    size: int               # of the tar


class _Kind(NamedTuple):
    shape: tuple[int, ...]  # (Y, X) or (C, Y, X)
    dtype: np.dtype


class _Window(stdio.RawIOBase):
    """The tar as the walk reads it: a header here, the next one a member further on. A read behind a hop of
    NEAR bytes or more takes the rest of its block, which is what `io` fetches for it; a read behind a shorter
    hop takes AHEAD bytes from the start of its block, one request, and the headers in them cost no more."""

    def __init__(self, raw: BinaryIO):
        self._raw, self.size = raw, raw.seek(0, 2)
        self._pos, self._at, self._data = 0, 0, b""
        self._read_to: int | None = None        # where the last read ended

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
            near = self._read_to is not None and 0 <= self._pos - self._read_to < NEAR
            block = self._pos // BLOCK * BLOCK
            stop = min(self.size, max(end, block + (AHEAD if near else BLOCK)))
            self._raw.seek(self._pos)
            self._at, self._data = self._pos, self._raw.read(stop - self._pos)
            if len(self._data) != stop - self._pos:
                raise OSError(f"bytes {self._pos}..{stop} of the tar read back as {len(self._data)} bytes")
        data = self._data[self._pos - self._at:end - self._at]
        self._pos = self._read_to = end
        return data

    def readall(self) -> bytes:
        return self.read()

    def readinto(self, b) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)


def _walk(base: BinaryIO, url: str, start: int, wanted: Callable[[str], bool], count: int | None) -> _Walk:
    """The regular files of the tar from the header at byte `start`, header by header, up to the `count`-th one
    `wanted` takes, or to the tar's end when `count` is None or is not reached."""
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
    whole = True
    try:
        with tarfile.open(fileobj=raw, mode="r:") as tar:
            for info in tar:
                if not info.isreg() or info.issparse():
                    continue
                m = _Member(info.name.removeprefix("./"), info.offset, info.offset_data, info.size)
                files.append(m)
                if wanted(m.name):
                    found.append(m)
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
    return _Walk(files, found, start, min(end, size), whole, size)


def _offers(walk: _Walk) -> str:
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


def _ordered(members: list[_Member], key: re.Pattern | None) -> list[_Member]:
    """The members sorted by name, or by what `key` finds in the name: its groups, or the whole match when it
    has none. A name `key` does not match, or two members with one key, raise."""
    def key_of(m: _Member) -> tuple[str, ...]:
        if key is None:
            return (m.name,)
        hit = key.search(m.name)
        if hit is None:
            raise ValueError(f"params.key {key.pattern!r} does not match the member {m.name!r}")
        return tuple(g or "" for g in hit.groups()) or (hit.group(0),)

    by_key: dict[tuple[str, ...], _Member] = {}
    for m in members:
        k = key_of(m)
        if k in by_key:
            raise ValueError(f"the members {by_key[k].name!r} and {m.name!r} have the same "
                             f"{'name' if key is None else 'key ' + repr(k)}; the plane order would be arbitrary")
        by_key[k] = m
    return [by_key[k] for k in sorted(by_key)]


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
    if colour not in PNG_SAMPLES or depth not in (8, 16):
        raise ValueError(f"{name}: PNG colour type {colour} with bit depth {depth} is not read")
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
    raise ValueError(f"{m.name}: not a PNG or JPEG file: header={head[:8]!r}")


def _decode(data: bytes, name: str) -> np.ndarray:
    """The member's one image as (Y, X) or (C, Y, X), by its magic bytes (a member's name is not trusted)."""
    if data[:8] == PNG:
        a = np.asarray(imagecodecs.png_decode(data))
    elif data[:3] == JPEG:
        a = np.asarray(imagecodecs.jpeg_decode(data))
    else:
        raise ValueError(f"{name}: not a PNG or JPEG file: header={data[:8]!r}")
    return a if a.ndim != 3 else np.ascontiguousarray(np.moveaxis(a, 2, 0))


def _describe(kind: _Kind) -> str:
    return f"{kind.dtype} {' x '.join(map(str, kind.shape))} ({'c, y, x' if len(kind.shape) == 3 else 'y, x'})"


class _Images:
    def __init__(self, io: IO, url: str, members: list[_Member]):
        self._io, self._url, self._members = io, url, members
        kinds = self._archive(lambda raw: [_kind(raw, m) for m in members])
        by_kind: dict[_Kind, list[str]] = {}
        for m, kind in zip(members, kinds):
            by_kind.setdefault(kind, []).append(m.name)
        if len(by_kind) > 1:
            sizes = [f"{_describe(kind)}: {len(names)} files, e.g. {names[0]!r}"
                     for kind, names in sorted(by_kind.items(), key=lambda item: -len(item[1]))]
            raise ValueError(f"the {len(members)} files params.members matches in {url} are not of one size, and "
                             f"one array holds files of one size; narrow the glob to one of: "
                             f"{'; '.join(sizes[:SHOWN])}{'; ...' if len(sizes) > SHOWN else ''}")
        self._kind = kinds[0]
        n = len(members)
        self.dtype = self._kind.dtype
        self.axes = ("z" if n > 1 else "") + ("cyx" if len(self._kind.shape) == 3 else "yx")
        self.shape = ((n,) if n > 1 else ()) + self._kind.shape
        self.access = "plane"           # one member per z plane: any region of it costs the whole member
        self.voxel_size_nm = None       # PNG/JPEG resolution fields describe print size
        self._last: tuple[int, np.ndarray] | None = None    # the last member decoded: c planes are read one by one

    def _archive(self, work: Callable[[BinaryIO], T]) -> T:
        """`work` on the tar opened by range; on the whole file, staged once, when the server has no Range or
        Content-Length (NeedsFetch, which a server that ignores Range raises at the first read)."""
        return _archive(self._io, self._url, work)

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
        a = _decode(self._archive(lambda raw: _part(raw, m, 0, m.size)), m.name)
        if a.shape != self._kind.shape or a.dtype != self.dtype:
            raise ValueError(f"{m.name}: decoded to {a.dtype} {a.shape}, its header said {_describe(self._kind)}; "
                             "a PNG with a transparency chunk or a JPEG in a colour space the decoder converts "
                             "is not read by this snippet")
        self._last = (k, a)
        return a


def _archive(io: IO, url: str, work: Callable[[BinaryIO], T]) -> T:
    try:
        with io.open(url) as raw:
            return work(raw)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as raw:
            return work(raw)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the members of one tar, got {len(src.urls)} urls")
    url = src.urls[0]
    pattern, key = src.params.get("members"), src.params.get("key")
    count, start = src.params.get("count"), src.params.get("start", 0)
    if pattern is not None and (not isinstance(pattern, str) or not pattern):
        raise ValueError(f"params.members must be a member name or a glob over member names, got {pattern!r}")
    if key is not None and not isinstance(key, str):
        raise ValueError(f"params.key must be a regular expression, got {key!r}")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be a positive integer, got {count!r}")
    if isinstance(start, bool) or not isinstance(start, int) or start < 0 or start % RECORD:
        raise ValueError(f"params.start must be the byte of a tar header, a multiple of {RECORD}, got {start!r}")
    if pattern is None:     # nothing to read: say what the tar offers, from a walk that is bounded
        walk = _archive(io, url, lambda raw: _walk(raw, url, start, lambda name: True, count or LISTED))
        raise ValueError(f"params.members is needed: a glob over the names of the files in {url}, "
                         f"e.g. <folder>/*.png; {_offers(walk)}")
    if count is None and not any(ch in pattern for ch in GLOB_CHARS):
        count = 1               # a plain name is one member: the walk stops at it

    def wanted(name: str) -> bool:      # ._<name> is the AppleDouble file macOS tar writes beside <name>: no image
        return fnmatchcase(name, pattern) and not name.rpartition("/")[2].startswith("._")

    walk = _archive(io, url, lambda raw: _walk(raw, url, start, wanted, count))
    if not walk.found:
        raise ValueError(f"no file of {url} matches params.members {pattern!r}; {_offers(walk)}")
    if count is not None and len(walk.found) < count:
        raise ValueError(f"{len(walk.found)} files of {url} match params.members {pattern!r}, params.count says "
                         f"{count}; {_offers(walk)}")
    return _Images(io, url, _ordered(walk.found, re.compile(key) if key is not None else None))
