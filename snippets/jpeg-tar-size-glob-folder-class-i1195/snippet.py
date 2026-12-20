"""Colour 8 bit JPEG images of one height and width, members of a plain, uncompressed tar archive chosen by a
glob over their names, one image per z plane in name order with red, green and blue as the c axis (`zcyx`,
uint8); or, with `classes`, the class of each of those images as a label: the plane filled with the id of the
folder the member lies in (`zyx`, uint8).

A folder of a tar may hold images of several sizes under names that no glob can tell apart. An array has one
shape, so `params.size` (height, width) chooses the images of one size and the binding has one array per size:
every plane is a file's pixels as decoded, and nothing is padded, cropped or resampled.

The url is the tar's own, and the tar is never fetched whole. A tar has no index: its members lie one after
another, each behind a 512-byte header that states its name and size. `open_array` walks those headers by range
reads, from the tar's first byte or from the header at `start`, to the `count`-th match or the tar's end, and
reads the JPEG frame header (SOF) of every member the glob matches as it passes it, so the heights and widths
are known before any pixel is decoded. A member of 4 MiB or more is hopped over: its body is not asked for.
Behind a smaller member the walk reads on, a request of 2 MiB, then 4, up to 32 MiB (four range requests side
by side), so that a request holds many headers and not one. `read` takes one member by range and decodes it.

Where the matched images differ in size and no `size` is given, the error states each size with the number of
images that have it. Without `members`, or when the glob matches nothing, it lists the folders the walk saw:
how many files each holds, of which extensions, and the byte its first header is at."""
import io as stdio
import tarfile
import weakref
from fnmatch import fnmatchcase
from typing import Any, BinaryIO, Callable, NamedTuple, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "jpeg-tar-size-glob-folder-class-i1195"
RECORD = 512            # a tar is a sequence of 512-byte records: headers, and bodies padded to a multiple of it
BLOCK = 1 << 20         # what io asks a host for at least, and keeps: a read is free up to the end of its block
AHEAD = 32 * BLOCK      # the most the walk asks for at a time behind small members: four requests of io's 8 MiB
NEAR = 4 * BLOCK        # a member shorter than this is small: the walk reads on behind it instead of hopping
LISTED = 256            # files a listing walk (no params.members) reads when params.count does not say
SHOWN = 40              # folders, or sizes, quoted in an error that states what the tar offers
HEAD = 2048             # bytes of a member read for its frame header; one that has it later is read further
GLOB_CHARS = "*?["
SOI = b"\xff\xd8"
APPLEDOUBLE = b"\x00\x05\x16\x07"       # the magic number of an AppleDouble file (a macOS ._* sidecar)
# the frame headers SOF0 to SOF15, which hold the size; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC) are other segments
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})    # markers with no length field: TEM, RSTn, SOI
T = TypeVar("T")

Size = tuple[int, int]  # (height, width)


class _Member(NamedTuple):
    name: str           # as the tar spells it, a leading ./ aside
    offset: int         # byte of the member's data in the tar
    size: int
    h: int
    w: int
    components: int     # 3 (colour) or 1 (grey), from the frame header


class _Folder(NamedTuple):
    header: int             # byte of the first header of the folder's first file
    files: dict[str, int]   # extension -> number of files directly in the folder


class _Walk(NamedTuple):
    """What one walk over the tar's headers found."""
    members: list[_Member]          # the images whose names match the glob, in archive order
    folders: dict[str, _Folder]     # every folder the walk saw a file of, in archive order
    files: int                      # regular files the walk passed
    sidecars: int                   # AppleDouble ._* members that the glob matched: never images
    start: int                      # byte of the header the walk began at
    end: int                        # byte the walk stopped at: the next header, or the tar's end
    whole: bool                     # the walk reached the tar's end
    size: int                       # of the tar


class _Window(stdio.RawIOBase):
    """The tar as the walk reads it: a header here, the next one a member further on. A read behind a hop of
    NEAR bytes or more takes the rest of its block, which is what `io` fetches for it. A read behind a shorter
    hop takes more, from the start of its block: twice what the read before it took, AHEAD at most, so the
    headers of small members come many to a request."""

    def __init__(self, raw: BinaryIO):
        self._raw, self.size = raw, raw.seek(0, 2)
        self._pos, self._at, self._data = 0, 0, b""
        self._read_to: int | None = None        # where the last read ended
        self._ahead = BLOCK                     # what the last request reached for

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
            stop = min(self.size, max(end, self._pos // BLOCK * BLOCK + self._ahead))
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
        raise ValueError(f"{name} is not a JPEG (it starts {head[:8]!r}); params.members must match JPEG images "
                         "only")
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


def _walk_tar(io: IO, url: str, start: int, pattern: str | None, count: int | None) -> _Walk:
    """One walk over the tar's headers from the header at byte `start`: the regular files it passes, by folder,
    and of those whose names match `pattern` (AppleDouble sidecars left out) the size their JPEG frame header
    states; up to the `count`-th match, or to the tar's end when `count` is None or is not reached. Without a
    pattern every file counts as a match and none is opened."""
    def walk(base: BinaryIO) -> _Walk:
        raw = _Window(base)
        size = raw.size
        if start >= size:
            raise ValueError(f"params.start {start} lies behind the end of {url} ({size} bytes)")
        raw.seek(start)
        try:    # tarfile takes bytes that are no header for the tar's end, unless they are its first: say so here
            tarfile.TarInfo.frombuf(raw.read(RECORD), tarfile.ENCODING, "surrogateescape")
        except tarfile.HeaderError as e:
            raise ValueError(f"{url}: byte {start} is not the start of a tar header ({e}). " + (
                f"{NAME} reads a plain, uncompressed tar: a tar.gz, tar.bz2 or zip needs another snippet"
                if start == 0 else
                "params.start must be the byte of a member's header, as this snippet's errors give it")) from None
        raw.seek(start)
        members: list[_Member] = []
        folders: dict[str, _Folder] = {}
        files = sidecars = matched = 0
        whole = True
        try:
            with tarfile.open(fileobj=raw, mode="r:") as tar:
                for info in tar:
                    if not info.isreg() or info.issparse():
                        continue
                    name = info.name.removeprefix("./")
                    folder, _, base_name = name.rpartition("/")
                    ext = "." + base_name.rpartition(".")[2] if "." in base_name[1:] else "no extension"
                    held = folders.setdefault(folder + "/" if folder else "(top level)", _Folder(info.offset, {}))
                    held.files[ext] = held.files.get(ext, 0) + 1
                    files += 1
                    if pattern is None:
                        matched += 1
                    elif fnmatchcase(name, pattern):
                        member = _image(raw, url, name, info.offset_data, info.size)
                        if member is None:
                            sidecars += 1
                            continue
                        members.append(member)
                        matched += 1
                    if matched == count:
                        whole = False       # what lies behind the count-th match was not read
                        break
                end = tar.offset            # the header behind the last member read
        except tarfile.TarError as e:
            raise ValueError(f"{url} is not read as a plain tar from byte {start}: {e}") from None
        if whole and end < size:
            raw.seek(end)
            if any(raw.read(RECORD)):       # the end of a tar is a record of zeros, or the end of the file
                raise ValueError(f"{url}: byte {end} is neither a tar header nor the tar's end; the archive is "
                                 "damaged")
        return _Walk(members, folders, files, sidecars, start, min(end, size), whole, size)

    return _archive(io, url, walk)


def _image(raw: BinaryIO, url: str, name: str, offset: int, size: int) -> _Member | None:
    """The member as an image, from the frame header in its first bytes; None for a macOS AppleDouble sidecar
    (a file named ._*, written beside the image whose name it carries)."""
    where = f"{url}: {name}"
    n = min(HEAD, size)
    while True:
        raw.seek(offset)
        head = raw.read(n)
        if len(head) != n:
            raise OSError(f"{where}: bytes 0..{n} of the member read back as {len(head)} bytes")
        if name.rpartition("/")[2].startswith("._") and head[:4] == APPLEDOUBLE:
            return None
        frame = _frame(head, where)
        if frame is not None:
            return _Member(name, offset, size, *frame)
        if n >= size:
            raise ValueError(f"{where}: the JPEG ends after {size} bytes, before a frame header (SOF)")
        n = min(8 * n, size)                # behind an EXIF block, a thumbnail or a colour profile


_WALKS: "weakref.WeakKeyDictionary[Any, dict[tuple[str, int, str | None, int | None], _Walk]]" = (
    weakref.WeakKeyDictionary())


def _walked(io: IO, url: str, start: int, pattern: str | None, count: int | None) -> _Walk:
    """The walk, made once for the arrays of one job (one `io`) that name the same url, start, members and
    count: the sizes of one glob, and the label of each. An `io` that cannot be a weak key is walked for each
    array."""
    key = (url, start, pattern, count)
    try:
        known = _WALKS.setdefault(io, {})
    except TypeError:
        return _walk_tar(io, url, start, pattern, count)
    if key not in known:
        known[key] = _walk_tar(io, url, start, pattern, count)
    return known[key]


def _span(walk: _Walk) -> str:
    """Where the walk went, and where one that follows it starts."""
    if walk.whole:
        return f"that is every file from byte {walk.start} to the tar's end (byte {walk.size})"
    each = f", about {(walk.end - walk.start) // walk.files} bytes a file" if walk.files else ""
    return (f"the walk stopped where params.count ended it, after {walk.files} files, at byte {walk.end} of "
            f"{walk.size} (it began at byte {walk.start}{each}): the tar goes on behind it, the last folder may "
            f"hold more files, and params.start: {walk.end} walks on from there")


def _folders(walk: _Walk) -> str:
    """What the walk saw, for an error: each folder with its number of files, their extensions and the byte of
    its first file's header, in archive order; and where the walk stopped."""
    listed = [f"{folder!r} ({sum(held.files.values())} files: "
              f"{', '.join(f'{n} {ext}' for ext, n in sorted(held.files.items()))}; first header at byte "
              f"{held.header})" for folder, held in walk.folders.items()]
    if not listed:
        return f"the tar holds no file from byte {walk.start} on"
    more = f", ... ({len(listed)} folders in all)" if len(listed) > SHOWN else ""
    return f"the tar's folders from byte {walk.start}, in its order: {', '.join(listed[:SHOWN])}{more}; {_span(walk)}"


def _sizes(members: list[_Member]) -> str:
    """What the images offer `size`: each [height, width] with the number of images that have it and the first
    of them by name, the most frequent size first."""
    groups: dict[Size, list[_Member]] = {}
    for m in members:
        groups.setdefault((m.h, m.w), []).append(m)
    order = sorted(groups, key=lambda s: (-len(groups[s]), s))
    shown = []
    for h, w in order[:SHOWN]:
        group = groups[(h, w)]
        grey = sum(m.components == 1 for m in group)
        shown.append(f"{len(group)} {'is' if len(group) == 1 else 'are'} [{h}, {w}] (the first by name: "
                     f"{min(m.name for m in group)!r}"
                     + (f"; {grey} of them have one component, grey" if grey else "") + ")")
    return (f"the {len(members)} images have {len(groups)} size{'s' if len(groups) > 1 else ''} as [height, "
            f"width]: {'; '.join(shown)}"
            + (f"; ... ({len(order) - SHOWN} more sizes with {len(groups[order[SHOWN]])} images or fewer each)"
               if len(order) > SHOWN else ""))


def _class_folder(name: str) -> str:
    """The folder a member lies in, the last of its path: its class. '' for a member at the tar's top level."""
    return name.rpartition("/")[0].rpartition("/")[2]


def _read_tail(region: dict[str, int | slice], axes: str) -> tuple[int | slice, ...]:
    """The region's index for the axes behind z, an axis it does not name taken whole."""
    if set(region) - set(axes):
        raise KeyError(f"the region names {sorted(set(region) - set(axes))}; the axes are {axes}")
    return tuple(region.get(axis, slice(None)) for axis in axes[1:])


class _Planes:
    """One member per z plane, red, green and blue along c. A member is read by range and decoded when a region
    of its plane is asked for; the last one decoded is kept, so the channels and the patches of one image cost
    one decoding."""
    axes = "zcyx"
    dtype = np.dtype("uint8")
    access = "plane"            # one member per z plane: any y/x region of it costs decoding the member whole
    voxel_size_nm = None        # a JPEG's JFIF density is a print size, not a pixel size

    def __init__(self, io: IO, url: str, members: list[_Member], size: Size):
        self._io, self._url, self._members = io, url, members
        self.shape = (len(members), 3, *size)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        tail = _read_tail(region, self.axes)
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._decoded(range(len(self._members))[z])[tail].copy()     # IndexError when out of range
        planes = [self._decoded(k)[tail] for k in range(len(self._members))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.uint8(0), self.shape[1:])[tail].shape), self.dtype)
        return np.stack(planes)

    def _decoded(self, k: int) -> np.ndarray:
        """Member k decoded, as (3, height, width): a three-component JPEG's R, G and B, or a grey JPEG's one
        sample for each of them."""
        if self._last is None or self._last[0] != k:
            self._last = None                   # the image kept is let go before the next is decoded
            m = self._members[k]
            name = f"{self._url}: {m.name}"

            def member(raw: BinaryIO) -> bytes:
                raw.seek(m.offset)
                return raw.read(m.size)

            data = _archive(self._io, self._url, member)
            if len(data) != m.size or data[:2] != SOI:
                raise ValueError(f"{name}: {len(data)} of the member's {m.size} bytes were read and they start "
                                 f"{data[:8]!r}, not as the JPEG the walk found there")
            a = np.asarray(imagecodecs.jpeg_decode(data))
            stated = (m.h, m.w) if m.components == 1 else (m.h, m.w, 3)
            if a.dtype != self.dtype or a.shape != stated:
                raise ValueError(f"{name}: decoded as {a.dtype} {a.shape}, but its frame header gives {m.h}x{m.w} "
                                 f"(height x width) with {m.components} components of 8 bits")
            # (y, x, c) as decoded -> (c, y, x); grey: the same value in R, G and B
            self._last = (k, np.broadcast_to(a, (3, *a.shape)) if a.ndim == 2
                          else np.ascontiguousarray(np.moveaxis(a, 2, 0)))
        return self._last[1]


class _Classes:
    """The class of each member as a label: plane k filled with the id of the folder member k lies in. The
    members, their order and their size are those of the raw array with the same url and params; no image is
    read or decoded."""
    axes = "zyx"
    dtype = np.dtype("uint8")
    access = "chunk"            # a read costs nothing: the ids are known at open
    voxel_size_nm = None

    def __init__(self, ids: list[int], size: Size):
        self._ids = np.asarray(ids, self.dtype)
        self.shape = (len(ids), *size)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        tail = _read_tail(region, self.axes)
        cut = np.broadcast_to(np.uint8(0), self.shape[1:])[tail].shape
        ids = np.asarray(self._ids[region.get("z", slice(None))])      # IndexError when out of range, like numpy
        out = np.empty(ids.shape + cut, self.dtype)
        out[...] = ids.reshape(ids.shape + (1,) * len(cut))
        return out


def _whole(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def _classes(value: object) -> dict[str, int]:
    """params.classes as folder name -> id. YAML reads a folder named 0 or 12 as a number: it is taken as the
    name '0' or '12'."""
    if not (isinstance(value, dict) and value and all(
            (isinstance(k, str) or _whole(k, 0)) and _whole(v, 1) and v <= 255 for k, v in value.items())):
        raise ValueError("params.classes must map folder names to class ids from 1 to 255, such as "
                         f"{{Fibres: 1, Powder: 2, Tips: 3}}, got {value!r}")
    classes = {str(k): v for k, v in value.items()}
    if len(classes) != len(value):
        raise ValueError(f"params.classes names a folder twice, as a number and as text: {value!r}")
    return classes


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    pattern, size, count, start = p.get("members"), p.get("size"), p.get("count"), p.get("start", 0)
    classes = _classes(p["classes"]) if p.get("classes") is not None else None
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the members of one tar, got {len(src.urls)} urls; bind one array per tar")
    url = src.urls[0]
    if pattern is not None and (not isinstance(pattern, str) or not pattern):
        raise ValueError("params.members must be a member name or a glob over member names such as "
                         f"'Fibres/*.jpg', got {pattern!r}")
    if count is not None and not _whole(count, 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if not _whole(start, 0) or start % RECORD:
        raise ValueError(f"params.start must be the byte of a tar header, a multiple of {RECORD}, got {start!r}")
    if size is not None and not (isinstance(size, list) and len(size) == 2 and all(_whole(v, 1) for v in size)):
        raise ValueError(f"params.size must be [height, width], two positive whole numbers, got {size!r}")
    if pattern is None:     # nothing to read: say what the tar offers, from a walk that is bounded
        walk = _walked(io, url, start, None, count or LISTED)
        raise ValueError(f"params.members is needed: a glob over the names of the JPEG files in {url}, e.g. "
                         f"'<folder>/*.jpg'; {_folders(walk)}")
    if count is None and not any(ch in pattern for ch in GLOB_CHARS):
        count = 1               # a plain name is one member: the walk stops at it

    walk = _walked(io, url, start, pattern, count)
    found = walk.members
    skipped = (f" ({walk.sidecars} more files match it and are macOS AppleDouble ._* sidecars, never images)"
               if walk.sidecars else "")
    if not found:
        raise ValueError(f"no image of {url} matches params.members {pattern!r}{skipped}; {_folders(walk)}")
    if count is not None and len(found) < count:
        raise ValueError(f"{url}: {len(found)} images match params.members {pattern!r}{skipped}, params.count "
                         f"says {count}; {_folders(walk)}")
    by_name: dict[str, _Member] = {}
    for m in found:
        if m.name in by_name:
            raise ValueError(f"{url} holds the member {m.name!r} twice; the plane order would be arbitrary")
        by_name[m.name] = m
    found = [by_name[name] for name in sorted(by_name)]

    offers = f"{_sizes(found)}. They are the matches of params.members {pattern!r} in {url}; {_span(walk)}"
    if size is None and len({(m.h, m.w) for m in found}) > 1:
        raise ValueError("the images that params.members matches differ in size and an array has one shape: give "
                         "params.size [height, width] and bind one array per size, all with the same url, "
                         f"members, start and count (they share one walk over the tar); {offers}")
    chosen = found if size is None else [m for m in found if (m.h, m.w) == tuple(size)]
    if not chosen:
        raise ValueError(f"no image that params.members matches is params.size {size}; {offers}")
    plane = (chosen[0].h, chosen[0].w)
    if classes is None:
        return _Planes(io, url, chosen, plane)
    held: dict[str, int] = {}
    for m in chosen:
        held[_class_folder(m.name)] = held.get(_class_folder(m.name), 0) + 1
    missing = sorted(set(held) - set(classes))
    if missing:
        lie_in = ", ".join(f"{folder or '(the top level of the tar)'!r} ({n} images)"
                           for folder, n in sorted(held.items()))
        raise ValueError(f"params.classes gives no id to {missing}: the {len(chosen)} images that params.members "
                         f"{pattern!r} and params.size choose in {url} lie in the folders {lie_in}, and "
                         f"params.classes names {sorted(classes)}. The folder a member lies in (the last of its "
                         "path) is its class: give each of these folders an id from 1 to 255, or narrow "
                         "params.members to the folders that are classes")
    return _Classes([classes[_class_folder(m.name)] for m in chosen], plane)
