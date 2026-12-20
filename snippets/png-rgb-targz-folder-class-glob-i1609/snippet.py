"""PNG images of one height and width but of mixed kinds, members of a gzip-compressed tar archive chosen by a
glob over their names, one image per z plane as 8 bit colour with red, green and blue as the c axis (`zcyx`,
uint8); and, with `params.classes`, the class of each of those images as a label: the same planes in the same
order, each filled with the id that `classes` gives the folder the image lies in (`zyx`, uint8).

A deposit of image patches written by one tool can hold several PNG kinds under one glob, because the tool stores
each image in the smallest kind that holds it: RGB with alpha, RGB, a palette PNG for a patch of few colours, a
grey PNG for one without colour. They are the same thing, a colour per pixel, so every kind is brought to the
three samples red, green and blue: an RGB PNG's samples as stored, a palette PNG's indices as the colours its
table (PLTE) gives them, a grey PNG's value as red, green and blue alike, and an alpha sample left out. Alpha is
left out only where it is 255 on every pixel of the image read, which `read` checks on each image it decodes: an
image with another alpha raises and is named, unless the binding says `alpha: ignore`.

A tar.gz has no index and cannot be read by range, so the archive is inflated from its first byte once, at open:
the compressed bytes come through `io.open` (range requests, cached in blocks, counted against the job's cap) up
to the last member wanted (`start` + `count` matches) or the archive's end. That pass reads the PNG header (IHDR)
of every member taken, so the heights, widths and kinds are known before any pixel is, and it skips members that
are not regular files (a symbolic or hard link has no bytes of its own). The pass keeps no pixels. It keeps, for
each member, a copy of the inflater's state at the 1 MiB step of the archive the member starts in; `read`
re-enters the stream there, so a plane costs its own member and at most 1 MiB of compressed bytes before it, from
the block cache, not the archive again. A label's `read` reads nothing.

The label is opened with the raw's url, `members`, `start` and `count`: both forms choose and order the images in
the same code and share one pass over the archive, so plane k of the label is the class of plane k of the raw."""
import struct
import tarfile
import weakref
import zlib
from collections import Counter
from fnmatch import fnmatchcase
from typing import Any, BinaryIO, Callable, NamedTuple, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, BudgetExceeded, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "png-rgb-targz-folder-class-glob-i1609"
STEP = 1 << 20          # compressed bytes inflated at a time; the stream can be re-entered at each: io's cache block
SCAN_READ = 32 << 20    # the most compressed bytes asked of io at a time during the scan: four 8 MiB range requests
                        # side by side. The scan asks for 1 MiB first and doubles, so an early member stays cheap
TAR_READ = 16 << 10     # tarfile's stream buffer: it copies what is left of it at every read, and an archive of
                        # small members is read some five times a member, so a large one costs the scan its time
GLOB_CHARS = "*?["
GZIP = b"\x1f\x8b"
PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 29               # a PNG's signature (8) and its IHDR chunk up to the interlace byte
# IHDR colour type -> (what it is, colour samples a pixel decodes to: 1 is grey, 3 is red, green, blue)
KINDS = {0: ("grey", 1), 2: ("RGB", 3), 3: ("palette", 3), 4: ("grey with alpha", 1), 6: ("RGB with alpha", 3)}
ALPHA = ("opaque", "ignore")
LISTED = 256            # the files a listing passes when no glob is given and no count ends it
SHOWN = 12              # sizes, kinds or names shown in an error
FOLDERS_SHOWN = 120
T = TypeVar("T")
Size = tuple[int, int]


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
    members: list[_Member]      # the regular members that match the glob, after the first `start`, in archive order
    folders: dict[str, int]     # every folder the pass saw, in archive order, with the regular files directly in it
    files: int                  # the regular files the pass saw
    links: int                  # the links whose names match the glob: left out, they hold no bytes
    whole: bool                 # the pass read the archive to its end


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

    def through(self, n: int) -> bytes:
        """What the stream produces from here in whole steps, as many as hold the next n bytes."""
        out = bytearray()
        while len(out) < n:
            if not self._buf and not self._step():
                raise ValueError(f"{self._url}: the archive ends {n - len(out)} bytes before the member does")
            out += self._buf
            self._buf.clear()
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


def _folder(name: str) -> str:
    """The folder a member lies in, as its path with a trailing /."""
    return name.rpartition("/")[0] + "/" if "/" in name else "(top level)"


def _class(name: str) -> str:
    """The name of the folder that holds a member directly: 'til-positive' for 'set/til-positive/a.png'."""
    return name.rpartition("/")[0].rpartition("/")[2]


def _scan_archive(io: IO, url: str, pattern: str | None, start: int, count: int | None, listed: int) -> _Scan:
    """One pass over the archive: the regular members whose names match `pattern` with what their PNG header
    states, those after the first `start` matches, `count` of them or, when it is None, all (which reads the
    archive to its end). Without a pattern it passes `listed` files and takes none."""
    def scan(raw: BinaryIO) -> _Scan:
        members: list[_Member] = []
        folders: dict[str, int] = {}
        files = matches = links = 0
        whole = True
        gz = _Gunzip(raw, url, most=SCAN_READ)
        try:
            with tarfile.open(fileobj=gz, mode="r|", bufsize=TAR_READ) as tar:
                for info in tar:
                    name = info.name.removeprefix("./")
                    if not info.isreg():        # a folder, or a link, which has no bytes of its own
                        links += bool(pattern and (info.issym() or info.islnk()) and fnmatchcase(name, pattern))
                        continue
                    files += 1
                    folders[_folder(name)] = folders.get(_folder(name), 0) + 1
                    if pattern is None:
                        if files == listed:
                            whole = False
                            break
                        continue
                    if not fnmatchcase(name, pattern):
                        continue
                    matches += 1
                    if matches <= start:
                        continue
                    point = gz.point    # before the member's first bytes are read, which may inflate a step more
                    if point.out > info.offset_data:
                        raise RuntimeError(f"{name}: the stream was inflated past the member's start")
                    head = tar.extractfile(info).read(HEAD) if info.size else b""
                    members.append(_Member(name, info.offset_data, info.size, point, *_ihdr(head, f"{url}: {name}")))
                    if len(members) == count:
                        whole = False
                        break
        except tarfile.TarError as e:
            raise ValueError(f"{url}: the gzip stream does not hold a tar that can be read ({e}), after {files} "
                             "files") from None
        except BudgetExceeded as e:
            wanted = (f"it was to end at match {start + count}: a smaller params.start + params.count ends it "
                      "earlier" if count else
                      "without params.count a glob is looked for to the archive's end: give params.count (and "
                      "params.start) to bind a part of the archive that the cap allows")
            raise BudgetExceeded(f"{e}. {NAME} inflates {url} from its first byte, and the job's byte cap ended "
                                 f"that pass after {files} files, {matches} of which match params.members "
                                 f"{pattern!r}; {wanted}; {_folders(folders, 'so far')}") from e
        return _Scan(members, folders, files, links, whole)

    return _archive(io, url, scan)


_SCANS: "weakref.WeakKeyDictionary[Any, dict[tuple[str, str, int, int | None], _Scan]]" = weakref.WeakKeyDictionary()


def _scanned(io: IO, url: str, pattern: str, start: int, count: int | None) -> _Scan:
    """The pass over the archive, made once for the arrays of one job (one `io`) that name the same url, members,
    start and count: a raw and its label. An `io` that cannot be a weak key is scanned for each array."""
    key = (url, pattern, start, count)
    try:
        known = _SCANS.setdefault(io, {})
    except TypeError:
        return _scan_archive(io, url, pattern, start, count, 0)
    if key not in known:
        known[key] = _scan_archive(io, url, pattern, start, count, 0)
    return known[key]


def _folders(folders: dict[str, int], passed: str) -> str:
    """What the archive offers a glob: the folders the pass saw, in archive order, with the files directly in
    each. `passed` says how much of the archive that is."""
    shown = [f"{folder!r} ({n} files)" for folder, n in folders.items()]
    return (f"the folders of the archive ({passed}), in its order: " + (", ".join(shown[:FOLDERS_SHOWN]) or "none")
            + (f", ... ({len(shown)} folders)" if len(shown) > FOLDERS_SHOWN else ""))


def _passed(scan: _Scan, stopped: str) -> str:
    return (f"all of its {scan.files} files" if scan.whole
            else f"its first {scan.files} files, where {stopped} ended the pass")


def _what(m: _Member) -> str:
    return f"{m.depth} bit {KINDS[m.kind][0] if m.kind in KINDS else f'colour type {m.kind}'}"


def _kinds(members: list[_Member]) -> str:
    """The kinds of the images with the number of images of each, the most frequent first."""
    shown = Counter(_what(m) for m in members).most_common()
    return (", ".join(f"{n} {'is' if n == 1 else 'are'} {what}" for what, n in shown[:SHOWN])
            + (f", ... ({len(shown)} kinds)" if len(shown) > SHOWN else ""))


def _sizes(members: list[_Member]) -> str:
    """The sizes of the images with the number of images of each and the first by name, the most frequent first."""
    first: dict[Size, str] = {}
    for m in members:
        first.setdefault((m.height, m.width), m.name)
    shown = Counter((m.height, m.width) for m in members).most_common()
    return (", ".join(f"{n} {'is' if n == 1 else 'are'} {h}x{w} (e.g. {first[h, w]})" for (h, w), n in shown[:SHOWN])
            + (f", ... ({len(shown)} sizes)" if len(shown) > SHOWN else "") + " (height x width)")


def _opaque(alpha: np.ndarray, name: str) -> None:
    """Raise where a pixel's alpha is not 255: alpha is left out only where it says nothing."""
    rows, columns = np.nonzero(alpha != 255)
    if rows.size:
        values = np.unique(alpha[rows, columns])
        raise ValueError(f"{name}: alpha is left out where it is 255 on every pixel, and {rows.size} of this "
                         f"image's {alpha.size} pixels have another alpha ({values.size} values from "
                         f"{int(values[0])} to {int(values[-1])}), in rows {int(rows.min())}..{int(rows.max())} and "
                         f"columns {int(columns.min())}..{int(columns.max())}: the colour stored under a pixel "
                         "that is not opaque is not what the image shows there. Narrow params.members to leave "
                         "the image out, or bind with alpha: ignore to read the stored colours whatever alpha says")


class _Planes:
    """One member per z plane, as red, green and blue. A member is inflated and decoded when a region of its
    plane is read; the last one decoded is kept, so the patches of one image cost one decoding, and so is what
    the last re-entry of the stream inflated, so the images that start in one step of the archive cost one."""
    axes = "zcyx"
    dtype = np.dtype("uint8")
    access = "plane"            # one member per z plane: any y/x region of it costs decoding the member whole
    voxel_size_nm = None        # nothing in the files is read as a pixel size (a PNG's pHYs is a print size)

    def __init__(self, io: IO, url: str, members: list[_Member], size: Size, opaque: bool):
        self._io, self._url, self._members, self._opaque = io, url, members, opaque
        self.shape = (len(members), 3, *size)
        self._span: tuple[_Point, bytes] | None = None      # the tar's bytes from a re-entry point on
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
        """The member's bytes: the stream is re-entered at the member's point and inflated in whole steps to the
        member's end, unless the last re-entry was there and reached it."""
        need = m.offset + m.size - m.point.out
        if self._span is None or self._span[0] is not m.point or len(self._span[1]) < need:
            self._span = (m.point, _archive(self._io, self._url,
                                            lambda raw: _Gunzip(raw, self._url, m.point).through(need)))
        return self._span[1][need - m.size:need]

    def _decoded(self, k: int) -> np.ndarray:
        """Member k as (3, height, width): red, green and blue, checked against what its header said at open."""
        if self._last is None or self._last[0] != k:
            m = self._members[k]
            name = f"{self._url}: {m.name}"
            data = self._bytes(m)
            if data[:8] != PNG:
                raise ValueError(f"{name} is not a PNG (it starts {data[:8]!r})")
            a = np.asarray(imagecodecs.png_decode(data))
            if a.ndim == 2:
                a = a[:, :, None]
            if a.dtype != np.uint8 or a.ndim != 3 or a.shape[:2] != (m.height, m.width) or not 1 <= a.shape[2] <= 4:
                raise ValueError(f"{name} decodes to {a.dtype} {a.shape}, but its header says {m.height}x{m.width} "
                                 f"(height x width), {_what(m)}")
            if a.shape[2] in (2, 4):    # the last sample is alpha: stored, or made of a transparent colour (tRNS)
                if self._opaque:
                    _opaque(a[:, :, -1], name)
                a = a[:, :, :-1]
            if a.shape[2] != KINDS[m.kind][1]:
                raise ValueError(f"{name} decodes to {a.shape[2]} colour samples per pixel, but its header says "
                                 f"{_what(m)}, which has {KINDS[m.kind][1]}")
            # (y, x, samples) as decoded -> (c, y, x); grey: the same value as red, green and blue
            rgb = np.broadcast_to(a, (*a.shape[:2], 3)) if a.shape[2] == 1 else a
            self._last = (k, np.ascontiguousarray(np.moveaxis(rgb, 2, 0)))
        return self._last[1]


class _Classes:
    """One member per z plane, the plane filled with its folder's class id. The members and their size are the
    scan's, which read every PNG header at open: a read of the label reads no byte."""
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


def _whole(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def _class_ids(value: object) -> dict[str, int]:
    """params.classes as folder name -> id. YAML reads a folder named 0 or 12 as a number: it is taken as the
    name '0' or '12'. An empty mapping is taken, and open then says which folders the images lie in."""
    if not (isinstance(value, dict) and all(
            (isinstance(k, str) or _whole(k, 0)) and _whole(v, 1) and v <= 255 for k, v in value.items())):
        raise ValueError("params.classes must map folder names to class ids from 1 to 255 (0 is 'no class'), such "
                         f"as {{til-negative: 1, til-positive: 2}}, got {value!r}")
    classes = {str(k): v for k, v in value.items()}
    if len(classes) != len(value):
        raise ValueError(f"params.classes names a folder twice, as a number and as text: {value!r}")
    return classes


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    pattern, count, start, planes = p.get("members"), p.get("count"), p.get("start", 0), p.get("planes")
    alpha = p.get("alpha", ALPHA[0])
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the members of one archive, got {len(src.urls)} urls; bind one array per "
                         "archive")
    url = src.urls[0]
    if pattern is not None and (not isinstance(pattern, str) or not pattern):
        raise ValueError("params.members must be a member name or a glob over member names such as "
                         f"'images/*/*.png', got {pattern!r}")
    for key, value in (("count", count), ("planes", planes)):
        if value is not None and not _whole(value, 1):
            raise ValueError(f"params.{key} must be a positive whole number, got {value!r}")
    if not _whole(start, 0):
        raise ValueError(f"params.start must be a whole number, 0 or more: the matches left out before the first "
                         f"one taken, got {start!r}")
    if alpha not in ALPHA:
        raise ValueError(f"params.alpha must be one of {list(ALPHA)} or left out ({ALPHA[0]!r}), got {alpha!r}")
    classes = _class_ids(p["classes"]) if "classes" in p else None
    if classes is not None and "alpha" in p:
        raise ValueError("params.alpha is for the images; with params.classes the array is their class label, "
                         "which decodes no image: leave alpha out")
    if pattern is None:     # nothing to read: say what the archive offers, from a pass that is bounded
        scan = _scan_archive(io, url, None, 0, None, count or LISTED)
        limit = "params.count" if count else f"a listing without params.count ({LISTED} files)"
        raise ValueError("params.members is needed: a glob over the member names of the images, such as "
                         f"'<folder>/*.png' or '*/til-*/*.png'; {url}: {_folders(scan.folders, _passed(scan, limit))}")
    if not any(ch in pattern for ch in GLOB_CHARS):
        if start:
            raise ValueError(f"params.start leaves out the first matches of a glob, but params.members {pattern!r} "
                             "is one member's name: leave start out")
        count = count or 1      # a plain name is one member: the scan stops at it

    scan = _scanned(io, url, pattern, start, count)
    found = scan.members
    links = (f" ({scan.links} more members match it and are links, which hold no bytes of their own and are left "
             "out)" if scan.links else "")
    offered = _folders(scan.folders, _passed(scan, "params.count"))
    if not found:
        after = f" after the first {start} matches that params.start leaves out" if start else ""
        raise ValueError(f"no regular file of {url} matches params.members {pattern!r}{after}{links}; {offered}")
    if count is not None and len(found) < count:
        raise ValueError(f"{url}: {start + len(found)} regular files match params.members {pattern!r}{links}, and "
                         f"params.start {start} + params.count {count} asks for {start + count}; {offered}")
    by_name: dict[str, _Member] = {}
    for m in found:
        if m.name in by_name:
            raise ValueError(f"{url} holds the member {m.name!r} twice; the plane order would be arbitrary")
        by_name[m.name] = m
    found = [by_name[name] for name in sorted(by_name)]

    part = "" if scan.whole else (f" (the matches {start + 1} to {start + len(found)} in archive order, where "
                                  "params.count ended the pass, not the whole archive)")
    unread = [m for m in found if m.kind not in KINDS or m.depth > 8]
    if unread:
        raise ValueError(f"{url}: {unread[0].name} is a {_what(unread[0])} PNG, one of {len(unread)} that {NAME} "
                         "does not read: it presents 8 bit colour, from grey, grey with alpha, RGB, RGB with alpha "
                         "and palette PNGs of up to 8 bits, and does not reduce 16 bit samples. Of the "
                         f"{len(found)} images{part}, {_kinds(found)}; narrow params.members to the ones it reads")
    size = (found[0].height, found[0].width)
    if any((m.height, m.width) != size for m in found):
        raise ValueError(f"the images that params.members {pattern!r} matches differ in size and an array has one "
                         f"shape: of the {len(found)} images{part}, {_sizes(found)}. Nothing is padded, cropped or "
                         "resampled: narrow params.members to the images of one size and bind one array per size")
    if planes is not None and planes != len(found):
        raise ValueError(f"params.planes is {planes}, but params.members, start and count choose {len(found)} "
                         f"images{part}{links}; {offered}")
    if classes is None:
        return _Planes(io, url, found, size, alpha == ALPHA[0])
    held = Counter(_class(m.name) for m in found)
    missing = sorted(set(held) - set(classes))
    if missing:
        folders = ", ".join(f"{folder or '(the top level of the archive)'!r} ({n} images)"
                            for folder, n in sorted(held.items()))
        raise ValueError(f"params.classes gives no id to {missing}: the {len(found)} images that params.members "
                         f"{pattern!r}, start and count choose in {url}{part} lie in the folders {folders}, and "
                         f"params.classes names {sorted(classes)}. The folder that holds an image directly (the "
                         "last of its path) is its class: give each of these folders an id from 1 to 255")
    return _Classes([classes[_class(m.name)] for m in found], size)
