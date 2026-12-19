"""One image per member (TIFF or PNG, told apart by the member's first bytes) of a plain, uncompressed tar
archive whose folders mix images of several sizes and types. The members are chosen by a glob over their names
and, of those, by `size` and `dtype`: one array holds the files of one size and type, one per z plane. The planes
lie in the order of the files' keys, a key being the file's name without its folder and its extension, with
digit runs compared as numbers (`misc-5` before `misc-10`): the same order for a TIFF and a PNG folder.

A label names its raw's files with `pair`: its planes are then the files whose keys are those of the raw's
group (`pair_size`, `pair_dtype`), in the raw's order, and the two folders must hold the same keys. So plane k
of the label is the file named like plane k of the raw, whatever the format, size or type of the label files.

The url is the tar's own, and the tar is never fetched whole. A tar has no index: its members lie one after
another, each behind a 512-byte header that states its name and size. `open_array` walks those headers by range
reads, from the tar's first byte or from the header at `start`, to the `count`-th match or the tar's end. A
member of 4 MiB or more is hopped over, its body not asked for; behind smaller members the walk reads on. As it
passes a matched member it reads what the image says of itself (the TIFF directory, the PNG IHDR chunk), so
every file's size and type is known at open and no pixel is read there. The walk of a folder is kept for the
job: the arrays that bind one folder group by group, and the labels that pair with it, walk it once.

An error for a param that is missing or does not fit lists what the tar offers: its folders with their file
counts and header bytes, or the groups of the matched files, each written as the params that bind it."""
import io as stdio
import re
import tarfile
from fnmatch import fnmatchcase
from typing import BinaryIO, Callable, NamedTuple, TypeVar

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-png-tar-size-pair-krokicki-600"
RECORD = 512            # a tar is a sequence of 512-byte records: headers, and bodies padded to a multiple of it
BLOCK = 1 << 20         # what io asks a host for at least, and keeps: a read is free up to the end of its block
AHEAD = 32 * BLOCK      # the most the walk asks for at a time: four of io's requests (8 MiB each), sent at once
NEAR = 4 * BLOCK        # a member shorter than this is small: the walk reads through it instead of hopping over
LISTED = 256            # files a listing walk (no params.members) reads when params.count does not say
PROBES = 16             # parts the unwalked rest of the tar is cut into by a listing: a member is named at each cut
SCAN = 16 * BLOCK       # bytes read on from a cut in search of the next tar header
SHOWN = 40              # folders, or groups, quoted in an error that lists what the tar offers
KEYS = 8                # keys quoted where two folders do not hold the same ones
KEPT = 16               # walks kept for the job (one per tar, start, glob and count)
PEEK = 32               # first bytes of a member: the magic bytes, and a PNG's IHDR chunk
GLOB_CHARS = "*?["
PNG = b"\x89PNG\r\n\x1a\n"
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")     # little and big endian, classic and BigTIFF
PNG_SAMPLES = {0: 1, 2: 3, 4: 2, 6: 4}      # colour type -> samples: grey, RGB, grey + alpha, RGBA
PHOTOMETRIC = {1: "grey (MINISBLACK)", 2: "RGB"}       # the TIFF photometric values this snippet reads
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
    kinds: list[_Kind]      # what each of `found` says it holds (empty for a listing walk)
    start: int              # byte of the header the walk began at
    end: int                # byte the walk stopped at: the next header, or the tar's end
    whole: bool             # the walk reached the tar's end
    size: int               # of the tar


class _Folder(NamedTuple):
    """The files one glob matches, by key."""
    said: str                               # how an error names them
    members: dict[str, _Member]             # key -> file
    kinds: dict[str, _Kind]                 # key -> what the file holds
    groups: dict[_Kind, list[str]]          # the keys of each size and type, in plane order


_WALKS: dict[tuple, tuple[IO, _Walk]] = {}      # (id of the job's io, url, start, glob, count) -> that io, its walk


# -- the tar

class _Window(stdio.RawIOBase):
    """The tar as the walk reads it: a header here, the next one a member further on. A read that is not in the
    bytes it holds takes `reach` bytes from the start of its 1 MiB block, which the walk sets: one block behind a
    long member, whose body is thus not asked for, and up to AHEAD behind small ones, whose headers then cost no
    request of their own."""

    def __init__(self, raw: BinaryIO, pos: int = 0):
        self._raw, self.size = raw, raw.seek(0, 2)
        self._pos, self._at, self._data = pos, 0, b""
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


def _walk(base: BinaryIO, url: str, start: int, wanted: Callable[[str], bool], count: int | None,
          probe: bool) -> _Walk:
    """The regular files of the tar from the header at byte `start`, header by header, up to the `count`-th one
    `wanted` takes, or to the tar's end when `count` is None or is not reached; with `probe`, what each wanted
    file says it holds, read as the walk passes it."""
    raw = _Window(base)
    size = raw.size
    if start >= size:
        raise ValueError(f"the walk's first byte, {start}, lies behind the end of {url} ({size} bytes)")
    raw.seek(start)
    try:        # tarfile takes bytes that are no header for the tar's end, unless they are its first: say so here
        tarfile.TarInfo.frombuf(raw.read(RECORD), tarfile.ENCODING, "surrogateescape")
    except tarfile.TarError as e:
        raise ValueError(f"{url}: byte {start} is not the start of a tar header ({e}). " + (
            "The file is not a plain tar: a tar.gz, tar.bz2 or zip needs another snippet" if start == 0 else
            "params.start and params.pair_start must be the byte of a member's header, as this snippet's listing "
            "gives it (bind the tar without params.members)")) from None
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


def _archive(io: IO, url: str, work: Callable[[BinaryIO], T]) -> T:
    """`work` on the tar opened by range; on the whole file, staged once, when the server has no Range or
    Content-Length (NeedsFetch, which a server that ignores Range raises at the first read)."""
    try:
        with io.open(url) as raw:
            return work(raw)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as raw:
            return work(raw)


def _is_header(record: bytes) -> bool:
    """Whether 512 bytes are a tar header: the ustar magic, and a checksum that fits."""
    if len(record) != RECORD or record[257:262] != b"ustar":
        return False
    try:
        tarfile.TarInfo.frombuf(record, tarfile.ENCODING, "surrogateescape")
    except tarfile.TarError:
        return False
    return True


def _probe(base: BinaryIO, at: int, size: int) -> tuple[int, str, int] | None:
    """The first member whose header lies at or behind byte `at`: (byte of its header, name, size), or None when
    the SCAN bytes from `at` hold no header (a larger file lies there, or the tar's end)."""
    pos, stop = at // RECORD * RECORD, min(size, at + SCAN)
    while pos + RECORD <= stop:
        base.seek(pos)
        data = base.read(min(stop, (pos // BLOCK + 1) * BLOCK if pos < at + BLOCK else pos + 8 * BLOCK) - pos)
        for i in range(0, len(data) - RECORD + 1, RECORD):
            if _is_header(data[i:i + RECORD]):
                try:
                    with tarfile.open(fileobj=_Window(base, pos + i), mode="r:") as tar:
                        info = tar.next()
                except tarfile.TarError:
                    continue
                if info is not None:
                    return pos + i, info.name.removeprefix("./"), info.size
        if len(data) < RECORD:
            break
        pos += len(data) // RECORD * RECORD
    return None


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
    if len(listed) > SHOWN:     # the first and the last: what lies deep in a tar is often what is looked for
        listed[SHOWN // 2:-(SHOWN // 2)] = [f"... ({len(listed) - SHOWN} more folders) ..."]
    span = (f"that is every file from byte {walk.start} to the tar's end" if walk.whole else
            f"the walk stopped after {len(walk.files)} files, at byte {walk.end} of {walk.size}: the last folder "
            f"may hold more, and params.start: {walk.end} walks on from there")
    if not listed:
        return f"the tar holds no file from byte {walk.start} on"
    return f"the tar's folders from byte {walk.start}, in its order: {', '.join(listed)}; {span}"


def _further(base: BinaryIO, walk: _Walk) -> str:
    """For the error of a listing that stopped before the tar's end: the member whose header is the first behind
    each of PROBES - 1 bytes spread evenly over the rest of the tar."""
    step = (walk.size - walk.end) // PROBES
    if step < BLOCK:
        return ""
    hits = [_probe(base, walk.end + k * step, walk.size) for k in range(1, PROBES)]
    seen = {hit[0]: f"byte {hit[0]}: {hit[1]!r} ({hit[2]} bytes)" for hit in hits if hit is not None}
    blank = sum(hit is None for hit in hits)
    return (f". Further in, the file whose header is the first behind each of {PROBES - 1} bytes spread over the "
            f"rest of the tar (each of these bytes is a header, fit for params.start; a listing from one gives "
            f"the first header of every folder behind it): {'; '.join(seen.values()) or 'none found'}"
            + (f"; {blank} of them have no header in the next {SCAN // BLOCK} MiB" if blank else ""))


# -- what a member holds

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


def _tiff(raw: BinaryIO, m: _Member) -> tifffile.TiffFile:
    try:
        return tifffile.TiffFile(raw, offset=m.offset, size=m.size, name=m.name.rpartition("/")[2])
    except tifffile.TiffFileError as e:
        raise ValueError(f"{m.name}: not read as a TIFF file ({e})") from None


def _tiff_kind(tif: tifffile.TiffFile, m: _Member) -> _Kind:
    """The plane shape and dtype of a TIFF member, from its directory; no pixel is read."""
    page = tif.pages[0]
    dtype = np.dtype(page.dtype) if page.dtype is not None else None
    samples, photometric = page.samplesperpixel, int(page.photometric)
    said = (f"{len(tif.pages)} page{'s' if len(tif.pages) != 1 else ''}, the first of {page.imagelength} x "
            f"{page.imagewidth} (height x width) with {samples} sample{'s' if samples != 1 else ''} per pixel, "
            f"{dtype}, photometric {getattr(page.photometric, 'name', photometric)}")
    if (len(tif.pages) != 1 or dtype is None or dtype.kind not in "uif" or photometric not in PHOTOMETRIC
            or page.imagedepth != 1 or (photometric == 1 and samples != 1)):
        raise ValueError(f"{m.name} holds {said}; this snippet reads TIFF files of one page, grey or RGB (with or "
                         "without further samples), of integer or float samples. Narrow params.members to such "
                         "files")
    shape = (page.imagelength, page.imagewidth)
    return _Kind(shape if samples == 1 else (samples,) + shape, dtype.newbyteorder("="))


def _kind(raw: BinaryIO, m: _Member) -> _Kind:
    """The plane shape and dtype of a member, from what its first bytes say it is; no pixel is decoded."""
    head = _part(raw, m, 0, PEEK)
    if head[:8] == PNG:
        return _png_kind(head, m.name)
    if head[:4] in TIFF:
        return _tiff_kind(_tiff(raw, m), m)
    raise ValueError(f"{m.name}: not a TIFF or PNG file (it starts {head[:8]!r}); params.members and params.pair "
                     "are to match the images only")


def _box(page: tifffile.TiffPage, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """Rows y0:y1 and columns x0:x1 of a page as (samples, rows, columns). Of an uncompressed strip only the bytes
    of the rows asked for are read; of any other strip or tile that meets the box, all, which are decoded."""
    dtype = np.dtype(page.dtype)
    out = np.zeros((page.samplesperpixel, y1 - y0, x1 - x0), dtype.newbyteorder("="))
    fh = page.parent.filehandle
    plain = (int(page.compression) == 1 and not page.is_tiled and int(page.predictor) == 1
             and int(page.fillorder) == 1 and page.bitspersample == 8 * dtype.itemsize)
    for i, (offset, count) in enumerate(zip(page.dataoffsets, page.databytecounts)):
        _, (s, _, y, x, _), (_, h, w, n) = page.decode(None, i)     # where segment i lies; nothing is decoded
        ya, yb, xa, xb = max(y, y0), min(y + h, y1), max(x, x0), min(x + w, x1)
        if ya >= yb or xa >= xb or not count:
            continue
        row = w * n * dtype.itemsize
        if plain and count >= h * row:      # the rows of an uncompressed strip lie at bytes the directory gives
            fh.seek(offset + (ya - y) * row)
            data = fh.read((yb - ya) * row)
            if len(data) != (yb - ya) * row:
                raise ValueError(f"{fh.name}: the TIFF ends inside strip {i}")
            seg = np.frombuffer(data, dtype.newbyteorder(page.parent.byteorder)).reshape(yb - ya, w, n)
            seg = seg[:, xa - x:xb - x]
        else:
            fh.seek(offset)
            seg = page.decode(fh.read(count), i, jpegtables=page.jpegtables)[0]     # (1, rows, columns, samples)
            if seg is None:
                raise ValueError(f"{fh.name}: strip or tile {i} of the TIFF could not be decoded")
            seg = seg[0, ya - y:yb - y, xa - x:xb - x]
        out[s:s + n, ya - y0:yb - y0, xa - x0:xb - x0] = np.moveaxis(seg, 2, 0)
    return out


# -- keys, groups and what an error says of them

def _key(name: str) -> str:
    """What pairs a file with the one named like it in another folder: its name without folder and extension."""
    base = name.rpartition("/")[2]
    return base.rpartition(".")[0] if "." in base[1:] else base


def _natural(key: str) -> tuple:
    """A key as text and numbers in turn, so that keys sort with their digit runs as numbers; the key itself
    decides between two that differ only in how a number is written (`a01`, `a1`)."""
    return tuple(int(part) if k % 2 else part for k, part in enumerate(re.split(r"(\d+)", key))) + (key,)


def _samples(kind: _Kind) -> int:
    return kind.shape[0] if len(kind.shape) == 3 else 1


def _groups_said(folder: _Folder, prefix: str, kinds: list[_Kind] | None = None) -> str:
    """The groups of a folder's files, for an error: the largest first, each as the params that bind it (`size`
    as [height, width], or [samples, height, width] where files of one height, width and type differ in samples;
    `dtype`; `planes`, its number of files) with its first and last key in plane order."""
    groups = {kind: keys for kind, keys in folder.groups.items() if kinds is None or kind in kinds}
    shared: dict[tuple, int] = {}
    for kind in folder.groups:
        shared[(kind.shape[-2:], kind.dtype)] = shared.get((kind.shape[-2:], kind.dtype), 0) + 1
    listed = []
    for kind, keys in sorted(groups.items(), key=lambda item: (-len(item[1]), item[0].shape, str(item[0].dtype))):
        size = [*kind.shape[-2:]] if shared[(kind.shape[-2:], kind.dtype)] == 1 else [_samples(kind), *kind.shape[-2:]]
        names = repr(keys[0]) if len(keys) == 1 else f"{keys[0]!r} to {keys[-1]!r}"
        listed.append(f"{prefix}size: {size}, {prefix}dtype: {kind.dtype}, planes: {len(keys)} "
                      f"({'c, y, x' if len(kind.shape) == 3 else 'y, x'}; {names})")
    more = f"; ... ({len(listed)} groups in all)" if len(listed) > SHOWN else ""
    return "; ".join(listed[:SHOWN]) + more


def _choose(folder: _Folder, size: list | None, dtype: str | None, prefix: str) -> _Kind:
    """The one group of the folder's files that `size` and `dtype` name; an error that lists the groups when they
    name none, or more than one."""
    fits = [kind for kind in folder.groups
            if (size is None or ([*kind.shape[-2:]] == [*size[-2:]] and (len(size) == 2 or _samples(kind) == size[0])))
            and (dtype is None or str(kind.dtype) == dtype)]
    if len(fits) == 1:
        return fits[0]
    asked = ", ".join(f"params.{prefix}{name} {value!r}" for name, value in (("size", size), ("dtype", dtype))
                      if value is not None)
    if not fits:
        raise ValueError(f"none of {folder.said} is of {asked}; they are: {_groups_said(folder, prefix)}")
    if not asked:
        raise ValueError(f"{folder.said} are not of one size and type, and one array holds files of one size and "
                         f"type, unpadded; give params.{prefix}size and params.{prefix}dtype (and params.planes), "
                         f"one array per group: {_groups_said(folder, prefix)}")
    raise ValueError(f"{asked} names {len(fits)} groups of {folder.said}: {_groups_said(folder, prefix, fits)}; "
                     f"give params.{prefix}size and params.{prefix}dtype as one of them states them")


def _indexed(io: IO, url: str, start: int, pattern: str, count: int | None) -> _Walk:
    """The walk for these params with what every matched file holds: made once in a job, so the arrays that bind
    one folder group by group, and the labels that pair with it, share it."""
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


def _folder(io: IO, url: str, param: str, pattern: str, start: int, count: int | None) -> _Folder:
    """The files `pattern` matches from `start`, by key and by size and type."""
    if count is None and not any(ch in pattern for ch in GLOB_CHARS):
        count = 1               # a plain name is one member: the walk stops at it
    walk = _indexed(io, url, start, pattern, count)
    if not walk.found:
        raise ValueError(f"no file of {url} matches params.{param} {pattern!r}; {_folders(walk)}")
    if count is not None and len(walk.found) < count:
        raise ValueError(f"{len(walk.found)} files of {url} match params.{param} {pattern!r}, its count says "
                         f"{count}; {_folders(walk)}")
    members: dict[str, _Member] = {}
    kinds: dict[str, _Kind] = {}
    for m, kind in zip(walk.found, walk.kinds):
        key = _key(m.name)
        if key in members:
            raise ValueError(f"params.{param} {pattern!r} matches two files of the key {key!r} in {url}: "
                             f"{members[key].name!r} and {m.name!r} (a key is a file's name without its folder "
                             "and its extension, and orders and pairs the planes); narrow the glob to one folder "
                             "and one file per key")
        members[key], kinds[key] = m, kind
    groups: dict[_Kind, list[str]] = {}
    for key in sorted(members, key=_natural):
        groups.setdefault(kinds[key], []).append(key)
    said = f"the {len(members)} files params.{param} {pattern!r} matches in {url}"
    return _Folder(said, members, kinds, groups)


# -- the array

def _span(sel: int | slice, n: int) -> tuple[int, int, int | slice | np.ndarray]:
    """What a region says of an axis of length n: the run lo:hi that holds what it asks for, and the index that
    takes it from that run."""
    if not isinstance(sel, slice):
        k = range(n)[sel]           # IndexError when out of range, like numpy
        return k, k + 1, 0
    r = range(n)[sel]
    if not len(r):
        return 0, 0, slice(0, 0)
    lo, hi = min(r[0], r[-1]), max(r[0], r[-1]) + 1
    return lo, hi, slice(None) if r.step == 1 else np.arange(r.start - lo, r.stop - lo, r.step)


def _describe(kind: _Kind) -> str:
    return f"{kind.dtype} {' x '.join(map(str, kind.shape))} ({'c, y, x' if len(kind.shape) == 3 else 'y, x'})"


class _Images:
    def __init__(self, io: IO, url: str, members: list[_Member], kind: _Kind, stacked: bool):
        self._io, self._url, self._members, self._kind = io, url, members, kind
        self.dtype = kind.dtype
        self.axes = ("z" if stacked else "") + ("cyx" if len(kind.shape) == 3 else "yx")
        self.shape = ((len(members),) if stacked else ()) + kind.shape
        self.access = "plane"           # a z plane is one member
        self.voxel_size_nm = None       # TIFF and PNG resolution fields are not taken for a pixel size (README)
        self._last: tuple[int, np.ndarray] | None = None    # the last PNG decoded: boxes of one plane follow another

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = set(region) - set(self.axes)
        if unknown:
            raise ValueError(f"the region names {sorted(unknown)}, the array's axes are {self.axes!r}")
        height, width = self._kind.shape[-2:]
        y0, y1, pick_y = _span(region.get("y", slice(None)), height)
        x0, x1, pick_x = _span(region.get("x", slice(None)), width)
        picks: list[int | slice | np.ndarray] = [pick_y, pick_x]
        if "c" in self.axes:            # every sample of the box is read: the region's own index takes its part
            c = region.get("c", slice(None))
            picks.insert(0, c if isinstance(c, slice) else range(self._kind.shape[0])[c])

        def cut(a: np.ndarray) -> np.ndarray:
            for axis in reversed(range(a.ndim)):        # from the last axis: an integer leaves the others in place
                a = a[(slice(None),) * axis + (picks[axis],)]
            return a

        if "z" not in self.axes:
            return cut(self._plane(0, y0, y1, x0, x1))
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return cut(self._plane(range(len(self._members))[sel], y0, y1, x0, x1))  # IndexError when out of range
        planes = [cut(self._plane(k, y0, y1, x0, x1)) for k in range(len(self._members))[sel]]
        if not planes:
            return np.empty((0,) + cut(np.empty(self._kind.shape[:-2] + (y1 - y0, x1 - x0), self.dtype)).shape,
                            self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0:y1 and columns x0:x1 of member k, as (y, x) or (c, y, x). A TIFF is read by its strips and
        tiles; a PNG is one stream, taken and decoded whole."""
        m = self._members[k]
        if self._last is not None and self._last[0] == k:
            return self._last[1][..., y0:y1, x0:x1]

        def work(raw: BinaryIO) -> tuple[bool, np.ndarray]:
            head = _part(raw, m, 0, PEEK)
            if head[:8] == PNG:
                a = np.asarray(imagecodecs.png_decode(_part(raw, m, 0, m.size)))
                return True, np.ascontiguousarray(np.moveaxis(a, 2, 0)) if a.ndim == 3 else a
            if head[:4] not in TIFF:    # the walk saw an image here: the bytes at the url are no longer those
                raise ValueError(f"{m.name}: not a TIFF or PNG file (it starts {head[:8]!r})")
            tif = _tiff(raw, m)         # its directory again, from the blocks io kept at open
            kind = _tiff_kind(tif, m)
            if kind != self._kind:
                raise ValueError(f"{m.name}: now reads as {_describe(kind)}, it was {_describe(self._kind)} "
                                 "when the array was opened")
            a = _box(tif.pages[0], y0, y1, x0, x1)
            return False, a if len(kind.shape) == 3 else a[0]

        whole, a = _archive(self._io, self._url, work)
        if not whole:
            return a
        if a.shape != self._kind.shape or a.dtype != self.dtype:
            raise ValueError(f"{m.name}: decoded to {a.dtype} {a.shape}, its header said {_describe(self._kind)}; "
                             "a PNG whose transparency chunk makes the decoder add a sample is not read by this "
                             "snippet")
        self._last = (k, a)
        return a[..., y0:y1, x0:x1]


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _checked(params: dict, prefix: str) -> tuple[str | None, int, int | None, list | None, str | None]:
    """The five params that name a folder's files and one group of them, `prefix` being '' or 'pair_'."""
    name = "pair" if prefix else "members"
    pattern = params.get(name)
    start, count = params.get(prefix + "start", 0), params.get(prefix + "count")
    size, dtype = params.get(prefix + "size"), params.get(prefix + "dtype")
    if pattern is not None and (not isinstance(pattern, str) or not pattern):
        raise ValueError(f"params.{name} must be a member name or a glob over member names, got {pattern!r}")
    if count is not None and (not _whole(count) or count < 1):
        raise ValueError(f"params.{prefix}count must be a positive integer, got {count!r}")
    if not _whole(start) or start < 0 or start % RECORD:
        raise ValueError(f"params.{prefix}start must be the byte of a tar header, a multiple of {RECORD}, "
                         f"got {start!r}")
    if size is not None and not (isinstance(size, (list, tuple)) and len(size) in (2, 3)
                                 and all(_whole(n) and n > 0 for n in size)):
        raise ValueError(f"params.{prefix}size must be [height, width] or [samples, height, width] in pixels, "
                         f"got {size!r}")
    if dtype is not None and (not isinstance(dtype, str) or not dtype):
        raise ValueError(f"params.{prefix}dtype must be the name of a sample type, e.g. uint16, got {dtype!r}")
    return pattern, start, count, size, dtype


def _named(folder: _Folder, keys: list[str]) -> str:
    """Files of a folder, for an error: the first KEYS of them by name."""
    return ", ".join(repr(folder.members[k].name) for k in keys[:KEYS]) + (", ..." if len(keys) > KEYS else "")


def _differ(mine: _Folder, theirs: _Folder) -> str:
    """Why two folders do not pair: the files whose key only one of them holds."""
    said = []
    for a, b, a_param, b_param in ((mine, theirs, "members", "pair"), (theirs, mine, "pair", "members")):
        keys = sorted(set(a.members) - set(b.members), key=_natural)
        if keys:
            said.append(f"{len(keys)} of the files of params.{a_param} have no file of their key under "
                        f"params.{b_param} ({_named(a, keys)})")
    return "; ".join(said)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the members of one tar, got {len(src.urls)} urls")
    url = src.urls[0]
    pattern, start, count, size, dtype = _checked(src.params, "")
    pair, pair_start, pair_count, pair_size, pair_dtype = _checked(src.params, "pair_")
    planes = src.params.get("planes")
    if planes is not None and (not _whole(planes) or planes < 1):
        raise ValueError(f"params.planes must be a positive integer, got {planes!r}")
    if pattern is None:     # nothing to read: say what the tar offers, from a walk that is bounded

        def listing(raw: BinaryIO) -> str:
            walk = _walk(raw, url, start, lambda name: True, count or LISTED, False)
            return _folders(walk) + ("" if walk.whole else _further(raw, walk))

        raise ValueError(f"params.members is needed: a glob over the names of the files in {url}, "
                         f"e.g. <folder>/*.tif; {_archive(io, url, listing)}")
    if pair is None:
        given = [name for name in ("pair_start", "pair_count", "pair_size", "pair_dtype") if name in src.params]
        if given:
            raise ValueError(f"params.{', params.'.join(given)} say which files params.pair matches and which "
                             "group of them the array follows; without params.pair they say nothing")
        folder = _folder(io, url, "members", pattern, start, count)
        kind = _choose(folder, size, dtype, "")
        keys, described = folder.groups[kind], f"{_describe(kind)} among {folder.said}"
    else:
        if size is not None or dtype is not None:
            raise ValueError("with params.pair the array's files are those named like the files of one group of "
                             "the pair's, which params.pair_size and params.pair_dtype name; params.size and "
                             "params.dtype choose among an array's own files and are not given beside params.pair")
        folder = _folder(io, url, "members", pattern, start, count)
        other = _folder(io, url, "pair", pair, pair_start, pair_count)
        if set(folder.members) != set(other.members):
            raise ValueError(f"{folder.said} and {other.said} do not hold the same keys (a key is a file's name "
                             f"without its folder and its extension), so they do not pair file for file: "
                             f"{_differ(folder, other)}. Give both globs, with their start and count, the files "
                             "of one folder each")
        theirs = _choose(other, pair_size, pair_dtype, "pair_")
        keys = other.groups[theirs]
        mine: dict[_Kind, list[str]] = {}
        for key in keys:
            mine.setdefault(folder.kinds[key], []).append(key)
        described = (f"named like the {len(keys)} files of {_describe(theirs)} among {other.said}")
        if len(mine) > 1:
            listed = "; ".join(f"{_describe(k)}: {len(ks)} files ({_named(folder, ks)})"
                               for k, ks in sorted(mine.items(), key=lambda item: -len(item[1])))
            raise ValueError(f"the files of params.members {pattern!r} {described} are not of one size and type, "
                             f"and one array holds files of one size and type: {listed}. Bind the files of each "
                             "kind as arrays of their own: narrow params.members and params.pair, here and in the "
                             "array this one pairs with, to globs (or plain names) that match the files of one "
                             "kind")
        kind = next(iter(mine))
        if kind.shape[-2:] != theirs.shape[-2:]:
            raise ValueError(f"the files of params.members {pattern!r} {described} are {_describe(kind)}: not the "
                             f"height and width of the files they are named like, so not on their pixel grid "
                             f"(e.g. {folder.members[keys[0]].name!r} and {other.members[keys[0]].name!r})")
    if planes is not None and len(keys) != planes:
        raise ValueError(f"{len(keys)} files are {described}, params.planes says {planes}; the groups are: "
                         f"{_groups_said(folder if pair is None else other, '' if pair is None else 'pair_')}")
    stacked = any(ch in pattern for ch in GLOB_CHARS)
    return _Images(io, url, [folder.members[key] for key in keys], kind, stacked)
