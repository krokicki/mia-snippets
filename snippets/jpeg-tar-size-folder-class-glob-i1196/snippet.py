"""8 bit JPEG images of one height and width, members of a plain, uncompressed tar chosen by a glob over their
names, one image per z plane with red, green and blue as the c axis (`zcyx`, uint8); and, with `params.classes`,
the class of each of those images as a label: the same planes, each filled with the id that `classes` gives the
folder the image lies in (`zyx`, uint8).

A tar may hold images of several sizes under one glob, and an array has one shape, so `params.size` (height,
width) chooses the images of one size and the binding has one array per size: every plane is a file's pixels as
decoded, and nothing is padded, cropped or resampled. The label is opened with the raw's url, `members`, `count`
and `size`: both forms choose and order the images in the same code, so plane k of the label is the class of
plane k of the raw.

A tar has no index: its members lie one after another, each behind 512-byte header records that state its name
and size. `open_array` walks those headers by range reads, from the tar's first byte to the `count`-th match or
the tar's end, going from one header to the next by the size field, and reads the first bytes of every matched
member, where a JPEG's frame header (SOF) states its height, width and components. The sizes are therefore known
before any pixel is decoded: where the images differ in size and no `size` is given, the error states each size
with the number of images that have it. The tar is never fetched whole. `io` reads in blocks of 1 MiB, so the
walk costs the blocks that hold a header: every block of a tar whose members are shorter than that, fewer where
they are longer. `read` takes one member by range and decodes it; a label's `read` reads nothing."""
import io as stdio
import tarfile
import weakref
from collections import Counter
from fnmatch import fnmatchcase
from typing import Any, BinaryIO, Callable, NamedTuple, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "jpeg-tar-size-folder-class-glob-i1196"
RECORD = 512            # a tar is a sequence of 512-byte records: headers, and bodies padded to a multiple of it
BLOCK = 1 << 20         # what io asks a host for at least, and keeps: a read is free up to the end of its block
AHEAD = 32 * BLOCK      # the most the walk asks for at a time behind short members: four 8 MiB requests side by side
NEAR = 2 * BLOCK        # a header less than this behind the last read is read on to; one further on is hopped to
LISTED = 256            # files a listing walk (no params.members) passes when params.count does not say
HEAD = 2048             # bytes of a member read first for its frame header; one that has it later is read on
FOLDERS_SHOWN = 40      # folders an error lists
SIZES_SHOWN = 40        # sizes an error lists, the most frequent first
GLOB_CHARS = "*?["
SOI = b"\xff\xd8"
APPLEDOUBLE = b"\x00\x05\x16\x07"       # the magic number of an AppleDouble file (a macOS ._* sidecar)
# the frame headers SOF0 to SOF15, which hold the size; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC) are other segments
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})    # markers with no length field: TEM, RSTn, SOI
SAMPLES = "0 (R, red), 1 (G, green), 2 (B, blue)"   # what a JPEG of three components offers params.channels
T = TypeVar("T")

Size = tuple[int, int]  # (height, width)


class _Member(NamedTuple):
    name: str           # as the tar spells it, a leading ./ aside
    header: int         # byte of the member's first header record (its pax or GNU long-name record, if it has one)
    offset: int         # byte of the member's data
    size: int
    h: int = 0          # from the JPEG's frame header; 0 for a file whose header was not read (a listing)
    w: int = 0
    components: int = 0     # 3 (colour) or 1 (grey)


class _Walk(NamedTuple):
    """What one walk over the tar's headers found."""
    files: list[_Member]    # every regular file the walk passed, in archive order
    found: list[_Member]    # the images whose names match the glob, in archive order, with their sizes
    sidecars: int           # matches left out: macOS AppleDouble ._* members
    end: int                # byte the walk stopped at: the next header, or the tar's end
    whole: bool             # the walk reached the tar's end
    size: int               # of the tar


class _Window(stdio.RawIOBase):
    """The tar as the walk reads it: a header and the first bytes of its member here, the next header a member
    further on. A read less than NEAR behind the last one is read on to: it takes 1 MiB from the start of its
    block, then 2, 4, ... up to AHEAD at a time (several requests side by side), since the blocks between two
    such reads hold headers too. A read further on is a hop over a long member: it takes the rest of its block
    and no more, and the blocks the hop passed are never asked for."""

    def __init__(self, raw: BinaryIO):
        self._raw, self.size = raw, raw.seek(0, 2)
        self._pos, self._at, self._data = 0, 0, b""
        self._read_to: int | None = None        # where the last read ended
        self._ahead = BLOCK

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
            self._ahead = min(2 * self._ahead, AHEAD) if near else BLOCK
            stop = min(self.size, max(end, self._pos // BLOCK * BLOCK + (self._ahead if near else BLOCK)))
            self._raw.seek(self._pos)
            self._at, self._data = self._pos, self._raw.read(stop - self._pos)
            if len(self._data) != stop - self._pos:
                raise OSError(f"bytes {self._pos}..{stop} of the tar read back as {len(self._data)} bytes")
        data = self._data[self._pos - self._at:end - self._at]
        self._pos = self._read_to = end
        return data

    def readall(self) -> bytes:
        return self.read()

    def readinto(self, b: Any) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)


def _archive(io: IO, url: str, work: Callable[[BinaryIO], T]) -> T:
    """`work` on the tar opened by range; on the whole file, staged once, when the server has no Range or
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
        raise ValueError(f"{name} is not a JPEG (" + (f"it starts {head[:8]!r}" if head else "it is empty")
                         + "); params.members must match JPEG images only")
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


def _walk_tar(io: IO, url: str, pattern: str | None, count: int | None) -> _Walk:
    """One walk over the tar's headers: the regular files it passes and, of those whose names match `pattern`,
    the images (AppleDouble sidecars left out) with the size their JPEG frame header states; up to the
    `count`-th image or, when it is None, the tar's end. With no pattern the walk is a listing: it reads no
    member and stops after `count` files."""
    def walk(base: BinaryIO) -> _Walk:
        raw = _Window(base)
        first = raw.read(RECORD)
        try:    # tarfile takes bytes that are no header for the tar's end, unless they are its first: say so here
            tarfile.TarInfo.frombuf(first, tarfile.ENCODING, "surrogateescape")
        except tarfile.HeaderError as e:
            raise ValueError(f"{url} does not start with a tar header ({e}; its first bytes are {first[:8]!r}). "
                             f"{NAME} reads a plain, uncompressed tar: a tar.gz, tar.bz2 or zip needs another "
                             "snippet") from None
        raw.seek(0)
        files: list[_Member] = []
        found: list[_Member] = []
        sidecars = 0
        whole = True
        try:
            with tarfile.open(fileobj=raw, mode="r:") as tar:
                for info in tar:
                    if not info.isreg() or info.issparse():
                        continue
                    m = _Member(info.name.removeprefix("./"), info.offset, info.offset_data, info.size)
                    files.append(m)
                    if pattern is None:
                        if len(files) == count:
                            whole = False
                            break
                        continue
                    if not fnmatchcase(m.name, pattern):
                        continue
                    raw.seek(m.offset)
                    head = raw.read(min(HEAD, m.size))
                    if m.name.rpartition("/")[2].startswith("._") and head[:4] == APPLEDOUBLE:
                        sidecars += 1       # macOS metadata under the image's name, not an image
                        continue
                    where = f"{url}: {m.name}"
                    frame = _frame(head, where)
                    while frame is None and len(head) < m.size:     # behind an EXIF block or a colour profile
                        head += raw.read(min(max(len(head), 1 << 16), m.size - len(head)))
                        frame = _frame(head, where)
                    if frame is None:
                        raise ValueError(f"{where}: the JPEG ends after {m.size} bytes, before a frame header (SOF)")
                    found.append(m._replace(h=frame[0], w=frame[1], components=frame[2]))
                    if len(found) == count:
                        whole = False
                        break
                end = tar.offset
        except tarfile.TarError as e:
            raise ValueError(f"{url} is not read as a plain tar: {e}") from None
        if whole and end < raw.size:
            raw.seek(end)
            if any(raw.read(RECORD)):       # the end of a tar is a record of zeros, or the end of the file
                raise ValueError(f"{url}: byte {end} is neither a tar header nor the tar's end; the archive is "
                                 "damaged")
        return _Walk(files, found, sidecars, min(end, raw.size), whole, raw.size)

    return _archive(io, url, walk)


_WALKS: "weakref.WeakKeyDictionary[Any, dict[tuple[str, str | None, int | None], _Walk]]" = weakref.WeakKeyDictionary()


def _walked(io: IO, url: str, pattern: str | None, count: int | None) -> _Walk:
    """The walk, made once for the arrays of one job (one `io`) that name the same url, members and count: the
    sizes of one tar, and the raw and its label. An `io` that cannot be a weak key is walked for each array,
    from the blocks the job holds."""
    key = (url, pattern, count)
    try:
        known = _WALKS.setdefault(io, {})
    except TypeError:
        return _walk_tar(io, url, pattern, count)
    if key not in known:
        known[key] = _walk_tar(io, url, pattern, count)
    return known[key]


def _folder(name: str) -> str:
    """The folder a member lies in, the last one of its path; '' for a member at the tar's top level."""
    return name.rpartition("/")[0].rpartition("/")[2]


def _folders(walk: _Walk, limit: str) -> str:
    """What the tar offers a glob and a count: the folders the walk passed, in archive order, each with its files
    by extension, and where the walk stopped (`limit`: what stopped it before the tar's end)."""
    folders: dict[str, Counter] = {}
    for m in walk.files:
        path, _, base = m.name.rpartition("/")
        ext = "." + base.rpartition(".")[2] if "." in base[1:] else "no extension"
        folders.setdefault(path + "/" if path else "(top level)", Counter())[ext] += 1
    if not folders:
        return "the tar holds no file"
    shown = [f"{folder!r} ({sum(exts.values())} files: {', '.join(f'{n} {ext}' for ext, n in sorted(exts.items()))})"
             for folder, exts in folders.items()]
    span = ("that is every file of the tar" if walk.whole else
            f"the walk stopped after {len(walk.files)} files, at byte {walk.end} of {walk.size}, where {limit}: "
            "the tar goes on behind it and the last folder listed may hold more files")
    return (f"the tar's folders, in archive order: {'; '.join(shown[:FOLDERS_SHOWN])}"
            + (f"; ... ({len(shown)} folders)" if len(shown) > FOLDERS_SHOWN else "") + f"; {span}")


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
    is read by range and decoded when a region of its plane is read; the last one decoded is kept, so the channels
    and the patches of one image cost one decoding."""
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

    def _bytes(self, m: _Member) -> bytes:
        def take(raw: BinaryIO) -> bytes:
            raw.seek(m.offset)
            return raw.read(m.size)

        data = _archive(self._io, self._url, take)
        if len(data) != m.size:
            raise OSError(f"{self._url}: {m.name}: its {m.size} bytes read back as {len(data)}")
        return data

    def _decoded(self, k: int) -> np.ndarray:
        """Member k decoded, as (c, height, width): the samples `channels` names of a three-component JPEG's R, G
        and B, or a grey JPEG's one sample for each of them."""
        if self._last is None or self._last[0] != k:
            self._last = None                   # the image kept is let go before the next is decoded
            m = self._members[k]
            name = f"{self._url}: {m.name}"
            data = self._bytes(m)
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


class _Classes:
    """One member per z plane, the plane filled with its folder's class id. The members and their size are the
    walk's, which read every frame header at open: a read of the label reads no byte."""
    axes = "zyx"
    dtype = np.dtype("uint8")
    access = "plane"            # one member per z plane, as the raw it pairs with
    voxel_size_nm = None

    def __init__(self, ids: list[int], size: Size):
        self._ids = np.array(ids, self.dtype)       # the class id of each plane
        self._size = size
        self.shape = (len(ids), *size)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise KeyError(f"the region names {sorted(set(region) - set(self.axes))}; the axes are {self.axes}")
        # the shape that y and x cut out of a plane, by numpy's own rules (an IndexError when out of range)
        cut = np.broadcast_to(self.dtype.type(0), self._size)[region.get("y", slice(None)),
                                                              region.get("x", slice(None))].shape
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return np.full(cut, self._ids[range(len(self._ids))[z]], self.dtype)    # IndexError when out of range
        ids = self._ids[z]
        out = np.empty((len(ids), *cut), self.dtype)
        out[...] = ids.reshape(-1, *(1,) * len(cut))
        return out


def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def _whole(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def _class_ids(value: object) -> dict[str, int]:
    """params.classes as folder name -> id. YAML reads a folder named 0 or 12 as a number: it is taken as the
    name '0' or '12'."""
    if not (isinstance(value, dict) and value and all(
            (isinstance(k, str) or _whole(k, 0)) and _whole(v, 1) and v <= 255 for k, v in value.items())):
        raise ValueError("params.classes must map folder names to class ids from 1 to 255 (0 is 'no class'), such "
                         f"as {{Biological: 1, Fibres: 2}}, got {value!r}")
    classes = {str(k): v for k, v in value.items()}
    if len(classes) != len(value):
        raise ValueError(f"params.classes names a folder twice, as a number and as text: {value!r}")
    return classes


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    pattern, count, size, planes = p.get("members"), p.get("count"), p.get("size"), p.get("planes")
    channels = p.get("channels", [0, 1, 2])
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the members of one tar, got {len(src.urls)} urls; bind one array per tar")
    url = src.urls[0]
    if pattern is not None and (not isinstance(pattern, str) or not pattern):
        raise ValueError("params.members must be a member name or a glob over member names such as "
                         f"'Fibres/*.jpg', got {pattern!r}")
    for key, value in (("count", count), ("planes", planes)):
        if value is not None and not _whole(value, 1):
            raise ValueError(f"params.{key} must be a positive whole number, got {value!r}")
    if size is not None and not _size(size):
        raise ValueError(f"params.size must be [height, width], two positive whole numbers, got {size!r}")
    if not (isinstance(channels, list) and channels and len(set(channels)) == len(channels)
            and all(_whole(ch, 0) and ch <= 2 for ch in channels)):
        raise ValueError("params.channels must be a list of different samples of the JPEG's three, in the order "
                         f"the c axis is to have them, e.g. [0]; a file offers {SAMPLES}; got {channels!r}")
    classes = _class_ids(p["classes"]) if "classes" in p else None
    if classes is not None and "channels" in p:
        raise ValueError("params.channels is for the images; with params.classes the array is their class label, "
                         "which has no c axis: leave channels out")
    if pattern is None:     # nothing to read: say what the tar offers, from a walk that is bounded
        walk = _walk_tar(io, url, None, count or LISTED)
        limit = "params.count ended it" if count else f"a listing ends without params.count ({LISTED} files)"
        raise ValueError("params.members is needed: a glob over the member names of the images, such as "
                         f"'<folder>/*.jpg'; {url}: {_folders(walk, limit)}")
    if count is None and not any(ch in pattern for ch in GLOB_CHARS):
        count = 1               # a plain name is one member: the walk stops at it

    walk = _walked(io, url, pattern, count)
    stopped = "params.count ended it"
    found = walk.found
    skipped = (f" ({walk.sidecars} more members match it and are macOS AppleDouble ._* sidecars, never images)"
               if walk.sidecars else "")
    if not found:
        raise ValueError(f"no image of {url} matches params.members {pattern!r}{skipped}; "
                         f"{_folders(walk, stopped)}")
    if count is not None and len(found) < count:
        raise ValueError(f"{url}: {len(found)} images match params.members {pattern!r}{skipped}, params.count says "
                         f"{count}; {_folders(walk, stopped)}")
    by_name: dict[str, _Member] = {}
    for m in found:
        if m.name in by_name:
            raise ValueError(f"{url} holds the member {m.name!r} twice; the plane order would be arbitrary")
        by_name[m.name] = m
    found = [by_name[name] for name in sorted(by_name)]

    part = "" if walk.whole else (f" (the first {len(found)} matches in archive order, where params.count ended "
                                  "the walk, not the whole tar)")
    offers = f"{_sizes(found)}{part}. {url}: {_folders(walk, stopped)}"
    if size is None and len({(m.h, m.w) for m in found}) > 1:
        raise ValueError(f"the images that params.members {pattern!r} matches differ in size and an array has one "
                         "shape: give params.size [height, width] and bind one array per size, all with the same "
                         f"url, members and count (they share one walk of the tar); {offers}")
    chosen = found if size is None else [m for m in found if (m.h, m.w) == tuple(size)]
    if not chosen:
        raise ValueError(f"no image that params.members {pattern!r} matches is params.size {size}; {offers}")
    if planes is not None and planes != len(chosen):
        raise ValueError(f"params.planes is {planes}, but params.members, count and size choose {len(chosen)} "
                         f"images; {offers}")
    shape = (chosen[0].h, chosen[0].w)
    if classes is None:
        return _Planes(io, url, chosen, shape, channels)
    held = Counter(_folder(m.name) for m in chosen)
    missing = sorted(set(held) - set(classes))
    if missing:
        folders = ", ".join(f"{folder or '(the top level of the tar)'!r} ({n} images)" for folder, n in held.items())
        raise ValueError(f"params.classes gives no id to {missing}: the {len(chosen)} images that params.members "
                         f"{pattern!r}, count and size choose in {url} lie in the folders {folders}, and "
                         f"params.classes names {sorted(classes)}. The folder an image lies in (the last of its "
                         "path) is its class: give each of these folders an id from 1 to 255")
    return _Classes([classes[_folder(m.name)] for m in chosen], shape)
