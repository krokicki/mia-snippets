"""One PGM image (netpbm grey map: binary `P5` or plain `P2`) per member of a gzip-compressed tar archive, the
members chosen by a glob over their names and stacked along z in name order.

A tar.gz has no index and cannot be read by range, so the archive is inflated from its first byte once, at
open, to learn the member names: the compressed bytes come through `io.open` (range requests, cached in
blocks, counted against the job's cap) up to the last member wanted (`count`) or the archive's end. That pass
reads the PGM header of every matched member (width, height, maxval, where the raster starts) and keeps no
pixels. It keeps, for each matched member, a copy of the inflater's state at the 1 MiB step of the archive the
member starts in; `read` re-enters the stream there and inflates on to the last row it is asked for, so a
region costs at most 1 MiB of compressed bytes before its member plus the member's rows down to the region's
last, from the block cache, not the archive again."""
import re
import tarfile
import zlib
from fnmatch import fnmatchcase
from typing import Any, BinaryIO, Callable, NamedTuple, TypeVar

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

STEP = 1 << 20          # compressed bytes inflated at a time; the stream can be re-entered at each: io's cache block
SCAN_READ = 32 << 20    # the most compressed bytes asked of io at a time during the scan: four 8 MiB range requests
                        # side by side. The scan asks for 1 MiB first and doubles, so an early member stays cheap
HEADER_MAX = 1 << 16    # a matched member's first bytes, in which its PGM header must end
GLOB_CHARS = "*?["
LISTED = 20             # the most folders (or names) an error lists
# magic, width, height, maxval, each after white space or comments (# to the end of the line), then one white
# space character; the raster follows it
_GAP = rb"(?:\s|#[^\r\n]*[\r\n])+"
HEADER = re.compile(rb"P([25])" + _GAP + rb"(\d{1,10})" + _GAP + rb"(\d{1,10})" + _GAP + rb"(\d{1,10})\s")
NETPBM = {b"P1": "plain PBM (bitmap)", b"P3": "plain PPM (colour)", b"P4": "binary PBM (bitmap)",
          b"P6": "binary PPM (colour)", b"P7": "PAM"}
T = TypeVar("T")


class _Point(NamedTuple):
    """Where the gzip stream can be re-entered: `state` is the inflater before compressed byte `at`, with `out`
    bytes of the tar produced so far."""
    at: int
    out: int
    state: Any          # a zlib decompressobj; never fed, only copied


class _Header(NamedTuple):
    plain: bool         # P2: the samples are decimal text; P5: raw bytes
    width: int
    height: int
    maxval: int
    length: int         # bytes of the header; the raster follows

    @property
    def dtype(self) -> np.dtype:
        return np.dtype(np.uint8 if self.maxval < 256 else np.uint16)

    def describe(self) -> str:
        return f"{self.height}x{self.width} (y, x) {self.dtype}"


class _Member(NamedTuple):
    name: str
    header: _Header
    raster: int         # offset of the member's raster in the tar (the inflated stream)
    size: int           # bytes of the member behind its header
    point: _Point       # the last re-entry point at or before the member's first byte


class _Gunzip:
    """The inflated stream of a gzip file, read forward from its start or from a re-entry point. It inflates one
    STEP only when everything inflated so far has been handed out, so `point`, the state before the last step,
    never lies behind a byte the reader has not been given yet."""

    def __init__(self, raw: BinaryIO, point: _Point | None = None, most: int = STEP):
        self._raw, self._ask, self._most = raw, STEP, most      # compressed bytes asked of io next, and at most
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
        self.point = _Point(self._at, self._out, self._d.copy())
        data = memoryview(self._block)[self._used:self._used + STEP]
        self._used, self._at = self._used + len(data), self._at + len(data)
        got = self._d.decompress(data)
        while self._d.eof:                              # a gzip file may be several streams, one after another
            rest = self._d.unused_data.lstrip(b"\0")    # zero padding behind a stream is skipped, as gzip does
            if not rest:
                break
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
                raise ValueError(f"the archive ends {skip + n - len(out)} bytes before the member does")
            if skip:
                skip -= len(data)
            else:
                out += data
        return bytes(out)


def _is_pgm(head: bytes) -> bool:
    return head[:2] in (b"P2", b"P5") and (head[2:3].isspace() or head[2:3] == b"#")


def _header(head: bytes, name: str, size: int) -> _Header:
    """The PGM header a member's first bytes hold (a member's name is not trusted)."""
    narrow = "params.members matches it: narrow the glob to the PGM members"
    found = HEADER.match(head)
    if found is None:
        if head[:2] in NETPBM and head[2:3].isspace():
            raise ValueError(f"{name}: a {NETPBM[head[:2]]} file (magic {head[:2]!r}); this snippet reads PGM "
                             f"only, binary (P5) or plain (P2). {narrow}")
        if _is_pgm(head):
            raise ValueError(f"{name}: starts like a PGM ({head[:2]!r}) but its first {len(head)} bytes hold no "
                             f"width, height and maxval: header={head[:24]!r}")
        raise ValueError(f"{name}: not a PGM file: header={head[:8]!r}. {narrow}")
    h = _Header(found.group(1) == b"2", int(found.group(2)), int(found.group(3)), int(found.group(4)), found.end())
    if h.width < 1 or h.height < 1 or not 1 <= h.maxval <= 65535:
        raise ValueError(f"{name}: PGM header says width {h.width}, height {h.height}, maxval {h.maxval}; a "
                         "PGM has at least one pixel and a maxval of 1..65535")
    need = h.width * h.height * h.dtype.itemsize
    if not h.plain and size - h.length < need:
        raise ValueError(f"{name}: {size - h.length} bytes follow the header, a {h.describe()} raster needs {need}")
    return h


def _folders(names: list[str]) -> str:
    """The names by folder: each folder with its number of names and its first and last, the first LISTED."""
    by: dict[str, list[str]] = {}
    for n in sorted(names):
        by.setdefault(n.rpartition("/")[0], []).append(n.rpartition("/")[2])
    parts = [f"{folder + '/' if folder else ''}{{{files[0]}{' ... ' + files[-1] if len(files) > 1 else ''}}} "
             f"({len(files)})" for folder, files in list(by.items())[:LISTED]]
    return "; ".join(parts) + (f"; and {len(by) - LISTED} more folders" if len(by) > LISTED else "")


class _Images:
    def __init__(self, io: IO, url: str, pattern: str, count: int | None):
        self._io, self._url = io, url
        self._members = self._ordered(self._scan(pattern, count))
        first, n = self._members[0].header, len(self._members)
        kinds: dict[str, list[str]] = {}
        for m in self._members:
            kinds.setdefault(m.header.describe(), []).append(m.name)
        if len(kinds) > 1:
            raise ValueError(f"the {n} members {pattern!r} matches in {url} are not one array, they are "
                             + "; ".join(f"{kind}: {_folders(names)}" for kind, names in kinds.items())
                             + ". Narrow params.members to members of one shape and dtype")
        self._plane_shape, self.dtype = (first.height, first.width), first.dtype
        self.axes = "zyx" if n > 1 else "yx"
        self.shape = ((n,) if n > 1 else ()) + self._plane_shape
        self.access = "plane"           # one member per z plane; a region is inflated from the member's start
        self.voxel_size_nm = None       # a PGM header holds no pixel size
        self._last: tuple[int, np.ndarray] | None = None    # the last plain (P2) member decoded

    def _archive(self, work: Callable[[BinaryIO], T]) -> T:
        """`work` on the archive opened by range; on the whole file, staged once, when the server has no Range
        or Content-Length (NeedsFetch, which a server that ignores Range raises at the first read)."""
        try:
            with self._io.open(self._url) as raw:
                return work(raw)
        except NeedsFetch:
            with open(self._io.fetch(self._url), "rb") as raw:
                return work(raw)

    def _scan(self, pattern: str, count: int | None) -> list[_Member]:
        """The regular members whose names match `pattern`, in archive order, with their PGM headers: the first
        `count`, or all of them when it is None, which reads the archive to its end."""
        pgms: list[str] = []            # every regular member seen that starts like a PGM, for the errors
        others: list[str] = []          # the first LISTED other regular members

        def scan(raw: BinaryIO) -> list[_Member]:
            found: list[_Member] = []
            del pgms[:], others[:]      # a scan started again on the staged file (NeedsFetch) starts empty
            gz = _Gunzip(raw, most=SCAN_READ)
            with tarfile.open(fileobj=gz, mode="r|", bufsize=STEP) as tar:
                for info in tar:
                    if not info.isreg():
                        continue
                    point = gz.point    # before the member's bytes are read, which may inflate a further step
                    if point.out > info.offset_data:
                        raise RuntimeError(f"{info.name}: the stream was inflated past the member's start")
                    wanted = fnmatchcase(info.name, pattern)
                    data = tar.extractfile(info)
                    head = data.read(HEADER_MAX if wanted else 3) if data is not None else b""
                    if _is_pgm(head):
                        pgms.append(info.name)
                    elif len(others) < LISTED:
                        others.append(info.name)
                    if not wanted:
                        continue
                    h = _header(head, f"{self._url} member {info.name}", info.size)
                    found.append(_Member(info.name, h, info.offset_data + h.length, info.size - h.length, point))
                    if len(found) == count:
                        break
            return found

        found = self._archive(scan)
        if count is not None and 0 < len(found) < count:
            raise ValueError(f"{self._url}: {len(found)} members match {pattern!r}, params.count says {count}; "
                             f"the archive's PGM members are {_folders(pgms)}")
        if not found:
            offers = (f"its PGM members (P2 or P5 magic) are {_folders(pgms)}" if pgms else
                      f"it holds no PGM member (none starts with P2 or P5); its first members are {others}")
            raise ValueError(f"no member of {self._url} matches params.members {pattern!r}; {offers}")
        return found

    def _ordered(self, members: list[_Member]) -> list[_Member]:
        """The members sorted by name; a name stored twice raises."""
        by_name: dict[str, _Member] = {}
        for m in members:
            if m.name in by_name:
                raise ValueError(f"{self._url} holds the member {m.name!r} twice; which one is the plane is "
                                 "not said")
            by_name[m.name] = m
        return [by_name[name] for name in sorted(by_name)]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        n = len(self._members)
        if "z" not in self.axes:
            return self._plane(0, y, x)
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(n)[sel], y, x)         # IndexError when out of range, like numpy
        planes = [self._plane(k, y, x) for k in range(n)[sel]]
        if not planes:
            return np.empty((0,) + np.empty(self._plane_shape, self.dtype)[y, x].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """Region (y, x) of member k."""
        m = self._members[k]
        ny, nx = self._plane_shape
        if m.header.plain:
            return self._plain(k)[y, x]
        rows = range(ny)[y] if isinstance(y, slice) else range(range(ny)[y], range(ny)[y] + 1)
        if len(rows) == 0:
            return np.empty((ny, nx), self.dtype)[y, x]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        stored = np.dtype(">u2" if self.dtype.itemsize == 2 else "u1")      # 2-byte samples are most significant first
        row = nx * stored.itemsize
        buf = self._archive(lambda raw: _Gunzip(raw, m.point).take(m.raster + lo * row - m.point.out, (hi - lo) * row))
        block = np.frombuffer(buf, stored).reshape(hi - lo, nx).astype(self.dtype, copy=False)
        if not isinstance(y, slice):
            return block[0, x]
        picked = block if rows.step == 1 else block[np.arange(rows.start, rows.stop, rows.step) - lo]
        return picked[:, x]

    def _plain(self, k: int) -> np.ndarray:
        """Member k, a plain (P2) PGM, decoded whole: its samples are decimal numbers of any width, so a row
        has no place of its own in the file."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        m = self._members[k]
        ny, nx = self._plane_shape
        text = self._archive(lambda raw: _Gunzip(raw, m.point).take(m.raster - m.point.out, m.size))
        if b"#" in text:
            text = re.sub(rb"#[^\r\n]*", b" ", text)
        tokens = text.split()[:ny * nx]
        if len(tokens) < ny * nx or not all(t.isdigit() for t in tokens):
            bad = next((t for t in tokens if not t.isdigit()), None)
            raise ValueError(f"{self._url} member {m.name}: a plain PGM of {ny}x{nx} holds {ny * nx} numbers; "
                             + (f"{bad[:16]!r} is not one" if bad is not None else f"this one holds {len(tokens)}"))
        values = np.array(tokens, dtype=bytes).astype(np.int64)
        if int(values.max()) > m.header.maxval:
            raise ValueError(f"{self._url} member {m.name}: the sample {int(values.max())} is above the "
                             f"header's maxval {m.header.maxval}")
        a = values.astype(self.dtype).reshape(ny, nx)
        self._last = (k, a)
        return a


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"pgm-targz-glob-krokicki-31 reads the members of one archive, got {len(src.urls)} urls")
    pattern, count = src.params.get("members"), src.params.get("count")
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"params.members must be a member name or a glob over member names, got {pattern!r}")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be a positive integer, got {count!r}")
    if count is None and not any(ch in pattern for ch in GLOB_CHARS):
        count = 1               # a plain name is one member: the scan stops at it
    return _Images(io, src.urls[0], pattern, count)
