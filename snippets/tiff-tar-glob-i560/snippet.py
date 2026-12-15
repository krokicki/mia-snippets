"""One TIFF per member of a plain, uncompressed tar archive, the members chosen by a glob over their names and
stacked along z in the order of their names, digit runs read as numbers (`2.tif` before `10.tif`). A grey member
is a `zyx` plane; a colour member's samples are a `c` axis (`zcyx`), or, with `params.foreground`, one binary
plane: 1 where the mean of the pixel's samples reaches that value (`zyx`, uint8).

The url is the tar's own, and the tar is never fetched whole. A tar has no index: its members lie one after
another, each behind a 512-byte header that states its name and size. `open_array` walks those headers by range
reads, from the tar's first byte or from the header at `params.start`, to the `params.count`-th match or the
tar's end, going from one header to the next by the size field. A member of 4 MiB or more is hopped over (its
header costs one request, its body nothing), and where such members are of nearly one size the blocks of the
next headers are asked for ahead, several at once; behind a smaller member the walk reads on, 8 MiB a request.
It then reads the TIFF directory of every matched member, so that members of differing size are found at open;
no pixel is read there. `read` takes the rows asked for of an uncompressed strip of one member, or the strips
and tiles of it that the region meets.

Without `members` the error lists the folders the walk saw, each with its file count and the byte of its first
header, and, where the walk stopped before the tar's end, the member that lies at each of 15 bytes spread over
the rest of the tar, so that a folder deep in a large tar is found without walking to it."""
import io as stdio
import re
import tarfile
from concurrent.futures import Future, ThreadPoolExecutor
from fnmatch import fnmatchcase
from typing import BinaryIO, Callable, NamedTuple, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-tar-glob-i560"
RECORD = 512            # a tar is a sequence of 512-byte records: headers, and bodies padded to a multiple of it
BLOCK = 1 << 20         # what io asks a host for at least, and keeps: a read is free up to the end of its block
AHEAD = 8 * BLOCK       # what the walk asks for at a time behind a small member: the most io puts in one request
NEAR = AHEAD // 2       # a member shorter than this is small: a request of AHEAD then holds two headers or more
PARALLEL = 4            # requests in flight at once: what io allows a job
RECENT = 8              # large members whose distances tell where the headers behind the next one are looked for
LOOK = 12               # headers behind the next one that are asked for ahead, where their place is that certain
WINDOW = 3 * BLOCK      # the most that is asked for to hold one header whose place is guessed
LISTED = 256            # files a listing walk (no params.members) reads when params.count does not say
PROBES = 16             # parts the unwalked rest of the tar is cut into by a listing: a member is named at each cut
SCAN = 16 * BLOCK       # bytes read on from a cut in search of the next tar header
SHOWN = 40              # folders, or sizes, quoted in an error that lists what the tar offers
GLOB_CHARS = "*?["
PHOTOMETRIC = {1: "grey (MINISBLACK)", 2: "RGB"}       # the TIFF photometric values this snippet reads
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
    shape: tuple[int, ...]  # (Y, X) or (C, Y, X), as the file stores it
    dtype: np.dtype


# -- the tar

class _Window(stdio.RawIOBase):
    """The tar as the walk reads it: a header here, the next one a member further on. A read behind a hop of
    NEAR bytes or more takes the rest of its block, which is what `io` fetches for it; a read behind a shorter
    hop takes AHEAD bytes from the start of its block, one request, and the headers in them cost no more. A read
    waits for what `ahead` is fetching of its bytes, which io has kept by then."""

    def __init__(self, raw: BinaryIO, pos: int = 0, ahead: "_Ahead | None" = None):
        self._raw, self.size, self._ahead = raw, raw.seek(0, 2), ahead
        self._pos, self._at, self._data = pos, 0, b""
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
            if self._ahead is not None:
                self._ahead.settle(self._pos, stop)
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


class _Ahead:
    """Requests made before the walk needs them. The walk goes from header to header, a request each, and where
    the next header lies only the one before says. Behind large members of nearly one size it can be guessed:
    the blocks the next few headers are expected in are fetched on threads, several at once, and `io` keeps
    them. The walk still reads every header at the byte the one before gives; a guess that was wrong costs its
    blocks, and the walk a request of its own."""

    def __init__(self, reopen: Callable[[], BinaryIO], size: int):
        self._reopen, self._size = reopen, size
        self._pool = ThreadPoolExecutor(PARALLEL)
        self._pending: list[tuple[int, int, Future]] = []
        self._strides: list[int] = []       # header to header, of the last large members
        self._done = 0                      # the byte up to which headers have been guessed

    def _fetch(self, lo: int, hi: int) -> None:
        with self._reopen() as fh:
            fh.seek(lo)
            fh.read(hi - lo)

    def settle(self, lo: int, hi: int) -> None:
        """Waits for the requests under way that hold bytes of lo..hi. One that failed is not raised here: the
        read that follows asks again and raises what it meets."""
        for a, b, job in [p for p in self._pending if p[0] < hi and lo < p[1]]:
            try:
                job.result()
            except Exception:       # noqa: BLE001
                pass
        self._pending = [p for p in self._pending if not p[2].done()]

    def passed(self, header: int, following: int, more: int | None) -> None:
        """The walk read the header at byte `header` of a large member, and the next header is at `following`.
        Asks for where the `more` headers behind that one are expected, LOOK of them at most: more than are in
        flight at once, so that a request the host is slow to answer does not hold up the others. A header whose
        place is known only to within more than WINDOW is left to the walk."""
        self._strides = (self._strides + [following - header])[-RECENT:]
        if len(self._strides) < 2:
            return
        stride, spread = self._strides[-1], max(self._strides) - min(self._strides)
        for k in range(1, LOOK + 1 if more is None else min(LOOK, more) + 1):
            lo = (following + k * stride - k * spread) // BLOCK * BLOCK
            hi = min(self._size, -(-(following + k * (stride + spread) + RECORD) // BLOCK) * BLOCK)
            if lo >= hi or hi - lo > WINDOW:
                break
            if lo < self._done:
                continue
            self._done = hi
            self._pending.append((lo, hi, self._pool.submit(self._fetch, lo, hi)))

    def close(self) -> None:
        self._pool.shutdown(wait=True, cancel_futures=True)


def _is_header(record: bytes) -> bool:
    """Whether 512 bytes are a tar header: the ustar magic, and a checksum that fits."""
    if len(record) != RECORD or record[257:262] != b"ustar":
        return False
    try:
        tarfile.TarInfo.frombuf(record, tarfile.ENCODING, "surrogateescape")
    except tarfile.TarError:
        return False
    return True


def _walk(base: BinaryIO, reopen: Callable[[], BinaryIO] | None, url: str, start: int,
          wanted: Callable[[str], bool], count: int | None) -> _Walk:
    """The regular files of the tar from the header at byte `start`, header by header, up to the `count`-th one
    `wanted` takes, or to the tar's end when `count` is None or is not reached."""
    ahead = _Ahead(reopen, base.seek(0, 2)) if reopen is not None else None
    try:
        return _walked(_Window(base, start, ahead), ahead, url, start, wanted, count)
    finally:
        if ahead is not None:
            ahead.close()


def _walked(raw: _Window, ahead: _Ahead | None, url: str, start: int, wanted: Callable[[str], bool],
            count: int | None) -> _Walk:
    size = raw.size
    if start >= size:
        raise ValueError(f"params.start {start} lies behind the end of {url} ({size} bytes)")
    try:        # tarfile takes bytes that are no header for the tar's end, unless they are its first: say so here
        tarfile.TarInfo.frombuf(raw.read(RECORD), tarfile.ENCODING, "surrogateescape")
    except tarfile.TarError as e:
        raise ValueError(f"{url}: byte {start} is not the start of a tar header ({e}). " + (
            "The file is not a plain tar: a tar.gz, tar.bz2 or zip needs another snippet" if start == 0 else
            "params.start must be the byte of a member's header, as this snippet's listing gives it (bind the "
            "tar without params.members)")) from None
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
                if ahead is not None and m.size >= NEAR:
                    ahead.passed(m.header, tar.offset, None if count is None else count - len(found) - 1)
            end = tar.offset
    except tarfile.TarError as e:
        raise ValueError(f"{url} is not read as a plain tar from byte {start}: {e}") from None
    if whole and end < size:
        raw.seek(end)
        if any(raw.read(RECORD)):       # the end of a tar is a record of zeros, or the end of the file
            raise ValueError(f"{url}: byte {end} is neither a tar header nor the tar's end; the archive is damaged")
    return _Walk(files, found, start, min(end, size), whole, size)


def _probe(base: BinaryIO, at: int, size: int) -> tuple[int, str, int] | None:
    """The first member whose header lies at or behind byte `at`: (byte of its header, name, size), or None when
    the SCAN bytes from `at` hold no header (a larger file lies there, or the tar's end). The block `at` lies in
    is read first, which holds the next header where the files are small, then AHEAD bytes a request."""
    pos, stop = at // RECORD * RECORD, min(size, at + SCAN)
    while pos + RECORD <= stop:
        base.seek(pos)
        data = base.read(min(stop, (pos // BLOCK + 1) * BLOCK if pos < at + BLOCK else pos + AHEAD) - pos)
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


def _further(base: BinaryIO, reopen: Callable[[], BinaryIO] | None, walk: _Walk) -> str:
    """For the error of a listing that stopped before the tar's end: the member whose header is the first behind
    each of PROBES - 1 bytes spread evenly over the rest of the tar."""
    step = (walk.size - walk.end) // PROBES
    if step < BLOCK:
        return ""

    def probe(at: int) -> tuple[int, str, int] | None:
        if reopen is None:
            return _probe(base, at, walk.size)
        with reopen() as fh:
            return _probe(fh, at, walk.size)

    with ThreadPoolExecutor(PARALLEL if reopen is not None else 1) as pool:
        hits = list(pool.map(probe, [walk.end + k * step for k in range(1, PROBES)]))
    seen = {hit[0]: f"byte {hit[0]}: {hit[1]!r} ({hit[2]} bytes)" for hit in hits if hit is not None}
    blank = sum(hit is None for hit in hits)
    return (f". Further in, the file whose header is the first behind each of {PROBES - 1} bytes spread over the "
            f"rest of the tar (each of these bytes is a header, fit for params.start; the walk from one reaches a "
            f"folder that begins behind it): {'; '.join(seen.values()) or 'none found'}"
            + (f"; {blank} of them have no header in the next {SCAN // BLOCK} MiB" if blank else ""))


def _archive(io: IO, url: str, work: Callable[[BinaryIO, Callable[[], BinaryIO] | None], T]) -> T:
    """`work` on the tar opened by range, with a way to open it again for a request made beside the first; on
    the whole file, staged once, when the server has no Range or Content-Length (NeedsFetch, which a server
    that ignores Range raises at the first read)."""
    try:
        with io.open(url) as raw:
            return work(raw, lambda: io.open(url))
    except NeedsFetch:
        with open(io.fetch(url), "rb") as raw:
            return work(raw, None)


def _natural(name: str) -> tuple[str | int, ...]:
    """A name as text and numbers in turn, so that names sort with their digit runs as numbers."""
    return tuple(int(part) if k % 2 else part for k, part in enumerate(re.split(r"(\d+)", name)))


def _ordered(members: list[_Member]) -> list[_Member]:
    by_name: dict[str, _Member] = {}
    for m in members:
        if m.name in by_name:
            raise ValueError(f"the tar holds two files named {m.name!r} (headers at bytes {by_name[m.name].header} "
                             f"and {m.header}); which of them is the plane is not decided here")
        by_name[m.name] = m
    return sorted(members, key=lambda m: (_natural(m.name), m.name))


# -- the TIFF members

def _tiff(raw: BinaryIO, m: _Member) -> tifffile.TiffFile:
    try:
        return tifffile.TiffFile(raw, offset=m.offset, size=m.size, name=m.name.rpartition("/")[2])
    except tifffile.TiffFileError as e:
        raw.seek(m.offset)
        raise ValueError(f"{m.name}: not a TIFF file ({e}): header={raw.read(min(8, m.size))!r}") from None


def _kind(tif: tifffile.TiffFile, m: _Member) -> _Kind:
    """The plane shape and dtype of a member, from its TIFF directory; no pixel is read."""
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
    def __init__(self, io: IO, url: str, members: list[_Member], foreground: int | float | None):
        self._io, self._url, self._members, self._foreground = io, url, members, foreground
        def kinds_of(raw: BinaryIO, reopen: Callable[[], BinaryIO] | None) -> list[_Kind]:
            if reopen is None:
                return [_kind(_tiff(raw, m), m) for m in members]

            def kind_of(m: _Member) -> _Kind:
                with reopen() as fh:
                    return _kind(_tiff(fh, m), m)

            with ThreadPoolExecutor(PARALLEL) as pool:      # a directory the walk did not pass is a request
                return list(pool.map(kind_of, members))

        kinds = _archive(io, url, kinds_of)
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
        stored = self._kind.shape
        if foreground is not None:
            limits = np.iinfo(self._kind.dtype) if self._kind.dtype.kind in "ui" else np.finfo(self._kind.dtype)
            if not limits.min < foreground <= limits.max:
                raise ValueError(f"params.foreground {foreground!r} does not fit the files, whose samples are "
                                 f"{self._kind.dtype} ({limits.min}..{limits.max}): a pixel is 1 where the mean of "
                                 f"its {stored[0] if len(stored) == 3 else 1} samples is at least params.foreground, "
                                 f"so give a value above {limits.min} and up to {limits.max}")
        binary = foreground is not None
        n = len(members)
        self._plane_shape = stored[-2:] if binary else stored
        self.dtype = np.dtype(np.uint8) if binary else self._kind.dtype
        self.axes = ("z" if n > 1 else "") + ("cyx" if len(self._plane_shape) == 3 else "yx")
        self.shape = ((n,) if n > 1 else ()) + self._plane_shape
        self.access = "plane"           # a z plane is one member
        self.voxel_size_nm = None       # TIFF resolution tags are not taken for a pixel size (README)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = set(region) - set(self.axes)
        if unknown:
            raise ValueError(f"the region names {sorted(unknown)}, the array's axes are {self.axes!r}")
        height, width = self._plane_shape[-2:]
        y0, y1, pick_y = _span(region.get("y", slice(None)), height)
        x0, x1, pick_x = _span(region.get("x", slice(None)), width)
        picks: list[int | slice | np.ndarray] = [pick_y, pick_x]
        if "c" in self.axes:            # every sample of the box is read: the region's own index takes its part
            c = region.get("c", slice(None))
            picks.insert(0, c if isinstance(c, slice) else range(self._plane_shape[0])[c])

        def cut(a: np.ndarray) -> np.ndarray:
            for axis in reversed(range(a.ndim)):        # from the last axis: an integer leaves the others in place
                a = a[(slice(None),) * axis + (picks[axis],)]
            return a

        if "z" not in self.axes:
            return cut(self._part(0, y0, y1, x0, x1))
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return cut(self._part(range(len(self._members))[sel], y0, y1, x0, x1))  # IndexError when out of range
        planes = [cut(self._part(k, y0, y1, x0, x1)) for k in range(len(self._members))[sel]]
        if not planes:
            return np.empty((0,) + cut(np.empty(self._plane_shape[:-2] + (y1 - y0, x1 - x0), self.dtype)).shape,
                            self.dtype)
        return np.stack(planes)

    def _part(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0:y1 and columns x0:x1 of member k, as (y, x) or (c, y, x): the file's samples, or the binary
        plane made of them."""
        m = self._members[k]

        def work(raw: BinaryIO, _: Callable[[], BinaryIO] | None) -> np.ndarray:
            tif = _tiff(raw, m)         # its directory again, from the blocks io kept at open
            kind = _kind(tif, m)
            if kind != self._kind:
                raise ValueError(f"{m.name}: now reads as {_describe(kind)}, it was {_describe(self._kind)} "
                                 "when the array was opened")
            return _box(tif.pages[0], y0, y1, x0, x1)

        a = _archive(self._io, self._url, work)
        if self._foreground is not None:        # the mean of the samples, compared without dividing
            total = a.sum(axis=0, dtype=np.float64 if a.dtype.kind == "f" else np.int64)
            return (total >= self._foreground * a.shape[0]).astype(np.uint8)
        return a if len(self._kind.shape) == 3 else a[0]


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the members of one tar, got {len(src.urls)} urls")
    url = src.urls[0]
    pattern, foreground = src.params.get("members"), src.params.get("foreground")
    count, start = src.params.get("count"), src.params.get("start", 0)
    if pattern is not None and (not isinstance(pattern, str) or not pattern):
        raise ValueError(f"params.members must be a member name or a glob over member names, got {pattern!r}")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be a positive integer, got {count!r}")
    if isinstance(start, bool) or not isinstance(start, int) or start < 0 or start % RECORD:
        raise ValueError(f"params.start must be the byte of a tar header, a multiple of {RECORD}, got {start!r}")
    if foreground is not None and (isinstance(foreground, bool) or not isinstance(foreground, (int, float))):
        raise ValueError(f"params.foreground must be a number, the least mean of a pixel's samples that makes the "
                         f"pixel 1, got {foreground!r}")
    if pattern is None:     # nothing to read: say what the tar offers, from a walk that is bounded

        def listing(raw: BinaryIO, reopen: Callable[[], BinaryIO] | None) -> str:
            walk = _walk(raw, reopen, url, start, lambda name: True, count or LISTED)
            return _folders(walk) + ("" if walk.whole else _further(raw, reopen, walk))

        raise ValueError(f"params.members is needed: a glob over the names of the files in {url}, "
                         f"e.g. <folder>/*.tif; {_archive(io, url, listing)}")
    if count is None and not any(ch in pattern for ch in GLOB_CHARS):
        count = 1               # a plain name is one member: the walk stops at it

    def wanted(name: str) -> bool:      # ._<name> is the AppleDouble file macOS tar writes beside <name>: no image
        return fnmatchcase(name, pattern) and not name.rpartition("/")[2].startswith("._")

    walk = _archive(io, url, lambda raw, reopen: _walk(raw, reopen, url, start, wanted, count))
    if not walk.found:
        raise ValueError(f"no file of {url} matches params.members {pattern!r}; {_folders(walk)}")
    if count is not None and len(walk.found) < count:
        raise ValueError(f"{len(walk.found)} files of {url} match params.members {pattern!r}, params.count says "
                         f"{count}; {_folders(walk)}")
    return _Images(io, url, _ordered(walk.found), foreground)
