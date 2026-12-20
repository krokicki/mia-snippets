"""One array of a NumPy `.npz` that holds a whole movie (or stack), as ONE array with the axes the binding names
(`tyx` for a movie): every frame in it, frame i being index i along the array's first axis. The `.npz` is a member
of a zip (`<zip url>::<member>`, stored or deflated) or a file at a plain URL.

An `.npz` is itself a zip with one `<key>.npy` member per array, and its directory lies at its end. So:

- a member the outer zip stored, and a file at a plain URL, are read by range: the `.npz`'s directory, the
  array's `.npy` header, then the bytes a read needs;
- a member the outer zip deflated has no byte that can be reached without inflating what lies before it, and the
  directory is the last of them: the member is taken whole with `io.fetch`, which asks the zip for that member's
  packed bytes alone. The zip is never staged.

Inside the `.npz`, an array `np.savez` stored is read by the rows asked for. An array `np.savez_compressed`
deflated is one deflate stream, inflated from its start: a read inflates up to its plane and keeps the state of
the inflation at planes it passes (at most 128, evenly spaced), so a later read of a plane behind them inflates
from the nearest one: its plane and at most one before it in a movie of 241 frames. The pass that reaches the
array's last plane checks the stream's CRC against the `.npz`'s directory.

An `.npz` names no axes, so the binding does (`axes`); of several arrays it names one (`key`). Values are
returned as stored, in the file's own dtype. Nothing is unpickled.
"""
import io as stdio
import struct
import zipfile
import zlib
from itertools import permutations, product
from pathlib import Path
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "npz-movie-zip-member-i1594"
BLOCK = 1 << 20                           # `io` reads, and keeps, a file in blocks of this size
FEED = 1 << 16                            # compressed bytes handed to the inflation at a time
RUN_MAX = 8 * BLOCK                       # the longest stretch of a deflate stream asked for in one request
MARKS = 128                               # states of the inflation kept for one array, at most (40 KB each)
LISTED = 16                               # arrays of an .npz that an error describes with dtype and shape
SHOWN = 40                                # names an error lists beyond those
LEADING = "tzc"                           # what the numbers before y and x of an array's shape may be
SUFFIX = ".npy"
LOCAL_HEADER = 30                         # bytes of a zip local file header before its name and extra field


def _split(url: str) -> tuple[str, str | None]:
    """(file url, zip member or None), as `io` splits: "::" in the path, not in an IPv6 host."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return (url, None) if at < 0 else (url[:at], url[at + 2:])


class _File:
    """The `.npz` file's bytes. By range where `io.open` reads it (a plain URL, a member its zip stored);
    otherwise the file whole, from `io.fetch` (a member its zip deflated: the member alone; a file on a server
    without Range)."""

    def __init__(self, io: IO, url: str) -> None:
        self._io, self.url = io, url
        self._ranged: BinaryIO | None = None        # `io`'s range file: no descriptor, kept for the array's life
        self._path: Path | None = None              # the file as `io.fetch` staged it
        self.whole = False                          # whether `io` holds the file whole, so that a read costs none
        self._held: tuple[int, bytes] = (0, b"")    # the bytes last read, and where they start
        zip_url, member = _split(url)
        try:
            try:
                fh = io.open(url)
            except NeedsFetch:
                self._stage()
            else:
                self.size: int = fh.seek(0, 2)
                if isinstance(fh, stdio.RawIOBase):
                    self._ranged = fh
                else:       # a local file: the cache holds the file whole (fetched before, or dropped by hand)
                    fh.close()
                    self.whole = True
        except KeyError:
            if member is None:
                raise
            names = [n for n in io.list(zip_url) if not n.endswith("/")]
            offered = [n for n in names if n.lower().endswith(".npz")]
            more = f", and {len(offered) - SHOWN} more" if len(offered) > SHOWN else ""
            raise ValueError(f"{zip_url} has no member {member!r}; its .npz members are: {offered[:SHOWN]}{more} "
                             f"({len(names) - len(offered)} other files)") from None

    def _stage(self) -> None:
        self._ranged, self._path, self.whole = None, self._io.fetch(self.url), True
        self.size = self._path.stat().st_size

    def _handle(self) -> BinaryIO:
        return self._path.open("rb") if self._path is not None else self._io.open(self.url)

    def span(self, start: int, end: int) -> bytes:
        """Bytes [start, end), as one read of `io`: one request where the blocks are not held."""
        if start < 0 or end > self.size or end < start:
            raise ValueError(f"{self.url}: the file points at its bytes {start} to {end} and is {self.size} bytes "
                             "long: it is cut short, or not what its first bytes say")
        body = None
        if self._ranged is not None:
            try:
                self._ranged.seek(start)
                body = self._ranged.read(end - start)
            except NeedsFetch:          # a host that ignores Range says so at the first request
                self._stage()
        if body is None:
            with self._handle() as fh:
                fh.seek(start)
                parts, left = [], end - start
                while left:             # a read may return fewer bytes than asked for
                    part = fh.read(left)
                    if not part:
                        break
                    parts.append(part)
                    left -= len(part)
                body = b"".join(parts)
        if len(body) != end - start:
            raise ValueError(f"{self.url}: {len(body)} of the {end - start} bytes at offset {start} came, of a "
                             f"file of {self.size} bytes")
        return body

    def read(self, start: int, count: int) -> bytes:
        """`count` bytes at `start`, from what was last read where that holds them, else the blocks they lie in."""
        if count <= 0:
            return b""
        at, held = self._held
        if not (at <= start and start + count <= at + len(held)):
            if start < 0 or start + count > self.size:
                self.span(start, start + count)   # raises: outside the file
            at = start - start % BLOCK
            held = self.span(at, min(self.size, -(-(start + count) // BLOCK) * BLOCK))
            self._held = (at, held)
        return held[start - at:start - at + count]

    def drop(self) -> None:
        self._held = (0, b"")


class _Tail:
    """What `zipfile` needs of a file to read a zip's directory: seek, tell and read, over `_File`."""

    def __init__(self, f: _File) -> None:
        self._f, self._at = f, 0

    def seek(self, offset: int, whence: int = 0) -> int:
        self._at = offset + (0, self._at, self._f.size)[whence]
        return self._at

    def tell(self) -> int:
        return self._at

    def read(self, count: int | None = -1) -> bytes:
        end = self._f.size if count is None or count < 0 else min(self._f.size, self._at + count)
        data = self._f.read(self._at, end - self._at) if end > self._at else b""
        self._at += len(data)
        return data

    def seekable(self) -> bool:
        return True


class _Member:
    """One `<key>.npy` member of the `.npz`: where its bytes lie, whether they are deflated, and what its `.npy`
    header says."""

    def __init__(self, start: int, end: int, deflated: bool, shape: tuple[int, ...], stored: np.dtype, head: int,
                 crc: int) -> None:
        self.start, self.end, self.deflated = start, end, deflated      # the member's bytes in the .npz
        self.shape, self.stored, self.head, self.crc = shape, stored, head, crc


class _Mark:
    """The inflation of an array at the start of a plane: zlib's state (its window and its place in the stream),
    the offset in the `.npz` its next byte comes from, and the CRC of what was inflated so far."""

    def __init__(self, state: "zlib._Decompress", at: int, crc: int) -> None:
        self.state, self.at, self.crc = state, at, crc


class _Npz:
    """An array of the `.npz` whose planes of y x lie one behind the other (C order): the axes before y and x
    count them, the last one fastest."""

    voxel_size_nm: dict[str, float] | None = None       # an .npz carries no metadata

    def __init__(self, f: _File, key: str | None, axes: str | None) -> None:
        self._f, self.url = f, f.url
        self._run: tuple[int, bytes] = (0, b"")     # the stretch of a deflate stream last asked for, and where
        self._window = BLOCK
        infos = self._directory()
        arrays = {m.filename[:-len(SUFFIX)]: m for m in infos if m.filename.endswith(SUFFIX)}
        if not arrays:
            raise ValueError(f"{self.url}: a zip that holds no .npy member, so not an .npz; its members: "
                             f"{[m.filename for m in infos][:SHOWN]}")
        if key is not None and key.endswith(SUFFIX) and key not in arrays:      # numpy takes 'arr_0.npy' too
            key = key[:-len(SUFFIX)]
        if key is None and len(arrays) > 1 or key is not None and key not in arrays:
            said = "is needed, the name of the array to read, since the .npz holds several" if key is None \
                else f"is {key!r}, and the .npz has no array of that name"
            raise ValueError(f"{self.url}: params.key {said}; arrays of the .npz (dtype, stored shape): "
                             f"{self._listing(arrays)}")
        self._name = key if key is not None else next(iter(arrays))
        m = self._m = self._member(arrays[self._name])
        self.dtype: np.dtype = m.stored.newbyteorder("=")       # values unchanged; a big-endian file is swapped
        has = f"array {self._name!r} is {self.dtype} {list(m.shape)}"
        if len(m.shape) < 2 or len(m.shape) > 2 + len(LEADING) or not all(m.shape):
            raise ValueError(f"{self.url}: {has}: {NAME} reads an array of 2 to {2 + len(LEADING)} dimensions that "
                             f"ends in y and x, with no empty axis; arrays of the .npz: {self._listing(arrays)}")
        self.axes: str = _axes(self.url, axes, m.shape, has)
        self._lead: tuple[int, ...] = (*m.shape[:-2], *(1,) * (len(self.axes) - len(m.shape)))
        self.shape: tuple[int, ...] = (*self._lead, *m.shape[-2:])
        self._count = int(np.prod(self._lead, dtype=np.int64)) if self._lead else 1
        self._plane = m.shape[-2] * m.shape[-1] * m.stored.itemsize
        # deflated: the inflation at the start of every `_stride`-th plane passed so far, by plane; the first is
        # made by the first read
        self._stride = -(-self._count // MARKS)
        self._marks: dict[int, _Mark] = {}
        self._last: tuple[int, np.ndarray | None] = (-1, None)      # the plane last inflated
        self._run = (0, b"")    # nothing is held between the open and a read: a binding opens many
        f.drop()

    @property
    def access(self) -> str:
        """What a read costs: the file where it had to be taken whole; else the plane of a deflated array (once
        the planes before it were passed), and the rows of a stored one."""
        return "file" if self._f.whole else "plane" if self._m.deflated else "chunk"

    # -- structure

    def _directory(self) -> list[zipfile.ZipInfo]:
        """The `.npz`'s own directory, read from the file's end."""
        f = self._f
        head = f.read(0, min(8, f.size))
        if head[:6] == b"\x93NUMPY":
            raise ValueError(f"{f.url}: a bare .npy file, not an .npz archive: {NAME} reads an array of an .npz")
        if head[:4] not in (b"PK\x03\x04", b"PK\x05\x06"):
            raise ValueError(f"{f.url}: not an .npz (a zip of .npy members): it starts with {head!r}")
        try:
            with zipfile.ZipFile(_Tail(f)) as z:
                return [m for m in z.infolist() if not m.is_dir()]
        except zipfile.BadZipFile as error:
            raise ValueError(f"{f.url}: starts like a zip and its directory cannot be read ({error}): an .npz cut "
                             "short?") from None

    def _member(self, info: zipfile.ZipInfo) -> _Member:
        """Where a member's bytes lie and what its .npy header says. Raises for an array that is not read."""
        f, name = self._f, info.filename
        if info.flag_bits & 1 or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise ValueError(f"{f.url}: member {name!r} is encrypted or compressed with method "
                             f"{info.compress_type}; np.savez stores and np.savez_compressed deflates")
        local = f.read(info.header_offset, LOCAL_HEADER)
        if len(local) != LOCAL_HEADER or local[:4] != b"PK\x03\x04":
            raise ValueError(f"{f.url}: no zip member header at offset {info.header_offset} for {name!r}")
        start = info.header_offset + LOCAL_HEADER + sum(struct.unpack("<HH", local[26:30]))
        end = start + info.compress_size
        if end > f.size:
            raise ValueError(f"{f.url}: member {name!r} ends at byte {end} of a file of {f.size}: cut short")
        deflated = info.compress_type == zipfile.ZIP_DEFLATED

        def first(count: int) -> bytes:
            count = min(count, info.file_size)
            if not deflated:
                return f.read(start, count)
            return self._inflate(zlib.decompressobj(-15), start, end, count)[0]

        head = first(12)
        if head[:6] != b"\x93NUMPY" or len(head) < 12:
            raise ValueError(f"{f.url}: member {name!r} is no .npy file: it starts with {head[:8]!r}")
        version = (head[6], head[7])
        if version not in ((1, 0), (2, 0)):
            raise ValueError(f"{f.url}: member {name!r} is an .npy of format version {version[0]}.{version[1]}; "
                             f"{NAME} reads 1.0 and 2.0")
        length = 10 + struct.unpack("<H", head[8:10])[0] if version == (1, 0) \
            else 12 + struct.unpack("<I", head[8:12])[0]
        if length > BLOCK:
            raise ValueError(f"{f.url}: member {name!r} states a header of {length} bytes")
        text = stdio.BytesIO(first(length))
        try:
            np.lib.format.read_magic(text)
            read = np.lib.format.read_array_header_1_0 if version == (1, 0) else np.lib.format.read_array_header_2_0
            shape, fortran, dtype = read(text)
        except ValueError as error:
            raise ValueError(f"{f.url}: the .npy header of member {name!r} cannot be read: {error}") from None
        shape = tuple(int(v) for v in shape)
        if dtype.kind not in "biuf" or dtype.hasobject or dtype.fields is not None:
            raise ValueError(f"{f.url}: array {name[:-len(SUFFIX)]!r} is of dtype {dtype} {list(shape)}: {NAME} "
                             "reads bool, integer and float arrays (an object array is pickled, and is never "
                             "unpickled)")
        if fortran and len(shape) > 1:
            raise ValueError(f"{f.url}: array {name[:-len(SUFFIX)]!r} ({dtype} {list(shape)}) is stored in Fortran "
                             "order, its first axis fastest: its planes of y x do not lie one behind the other. "
                             f"{NAME} reads C order")
        takes = length + int(np.prod(shape, dtype=np.int64)) * dtype.itemsize
        if info.file_size != takes:
            raise ValueError(f"{f.url}: member {name!r} is {info.file_size} bytes long and its header's {dtype} "
                             f"{list(shape)} takes {takes}")
        return _Member(start, end, deflated, shape, dtype, length, info.CRC)

    def _listing(self, arrays: dict[str, zipfile.ZipInfo]) -> str:
        said = []
        for name, info in list(arrays.items())[:LISTED]:
            try:
                m = self._member(info)
                said.append(f"{name} ({m.stored.newbyteorder('=')} {list(m.shape)})")
            except ValueError as error:
                said.append(f"{name} (not read: {str(error)[:160]})")
        more = len(arrays) - len(said)
        return ", ".join(said) + (f", and {more} more: {list(arrays)[LISTED:LISTED + SHOWN]}" if more else "")

    # -- pixels

    def _fed(self, at: int, end: int) -> bytes:
        """Up to FEED bytes of the stream at `at`. The stream is asked for in stretches that double while a read
        goes on through it, from a block to 8 MiB: a host takes seconds to answer a request of any length."""
        if at >= end:
            return b""
        start, held = self._run
        if not start <= at < start + len(held):
            self._window = min(2 * self._window, RUN_MAX) if at == start + len(held) and held else BLOCK
            start = at - at % BLOCK
            held = self._f.span(start, min(-(-end // BLOCK) * BLOCK, self._f.size, start + self._window))
            self._run = (start, held)
        return held[at - start:min(at - start + FEED, end - start)]

    def _inflate(self, state: "zlib._Decompress", at: int, end: int, count: int) -> tuple[bytes, int]:
        """The next `count` bytes that `state` inflates from the stream at `at`, and where the stream goes on."""
        out, left = [], count
        while left:
            fed = b"" if state.eof else self._fed(at, end)
            try:
                piece = state.decompress(fed, left)     # with nothing fed: what zlib still holds of its output
            except zlib.error as error:
                raise ValueError(f"{self.url}: the array does not inflate at byte {at} of the .npz: "
                                 f"{error}") from None
            if not piece and not fed:
                raise ValueError(f"{self.url}: the deflate stream of the array ends {left} bytes before the "
                                 f"{count} asked of it: the member is cut short")
            at += len(fed) - len(state.unconsumed_tail)
            left -= len(piece)
            out.append(piece)
        return b"".join(out), at

    def _inflated(self, plane: int) -> np.ndarray:
        """Plane `plane` of a deflated array: inflated from the nearest state kept before it."""
        if self._last[0] == plane:
            return self._last[1]
        m = self._m
        self._last = (-1, None)
        if not self._marks:     # the stream's start, behind the .npy header
            state = zlib.decompressobj(-15)
            head, at = self._inflate(state, m.start, m.end, m.head)
            self._marks[0] = _Mark(state, at, zlib.crc32(head))
        begin = min(plane - plane % self._stride, max(self._marks))
        mark = self._marks[begin]
        state, at, crc, data = mark.state.copy(), mark.at, mark.crc, b""
        for i in range(begin, plane + 1):
            if i % self._stride == 0 and i not in self._marks:
                self._marks[i] = _Mark(state.copy(), at, crc)
            data, at = self._inflate(state, at, m.end, self._plane)
            crc = zlib.crc32(data, crc)
        if plane + 1 == self._count:
            if crc != m.crc:        # every byte of the array went through this pass or the ones it resumed
                raise ValueError(f"{self.url}: array {self._name!r} inflates to CRC {crc:08x} and the .npz's "
                                 f"directory says {m.crc:08x}: the file is damaged")
        elif (plane + 1) % self._stride == 0 and plane + 1 not in self._marks:
            self._marks[plane + 1] = _Mark(state.copy(), at, crc)
        self._run = (0, b"")
        self._last = (plane, np.frombuffer(data, m.stored).reshape(self.shape[-2:]))
        return self._last[1]

    def _rows(self, plane: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of plane `plane`, every column, in the native byte order."""
        m = self._m
        if m.deflated:
            return self._inflated(plane)[lo:hi].astype(self.dtype, copy=False)
        nx = self.shape[-1]
        row = nx * m.stored.itemsize
        at = m.start + m.head + plane * self._plane + lo * row
        data = self._f.span(at, at + (hi - lo) * row)
        return np.frombuffer(data, m.stored).reshape(hi - lo, nx).astype(self.dtype, copy=False)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"{self.url}: the region names {unknown} and the array's axes are {self.axes!r}")
        picks, kept = [], []            # per axis: the indices asked for; the lengths of the axes that stay
        for axis, n in zip(self.axes, self.shape):
            chosen = region.get(axis, slice(None))
            if isinstance(chosen, slice):
                picks.append(range(n)[chosen])
                kept.append(len(picks[-1]))
                continue
            i = int(chosen) + (n if int(chosen) < 0 else 0)
            if not 0 <= i < n:
                raise IndexError(f"{self.url}: {axis} = {chosen} is outside the array's {n} along {axis} "
                                 f"(axes {self.axes!r}, shape {list(self.shape)})")
            picks.append(range(i, i + 1))
        *lead, rows, cols = picks
        out = np.empty((*(len(p) for p in lead), len(rows), len(cols)), self.dtype)
        if out.size:
            lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
            take = np.ix_(np.asarray(rows) - lo, np.asarray(cols))
            for where in product(*(range(len(p)) for p in lead)):
                index = [p[i] for p, i in zip(lead, where)]
                plane = int(np.ravel_multi_index(index, self._lead)) if index else 0
                out[where] = self._rows(plane, lo, hi)[take]
        return out.reshape(kept)


def _fits(axes: str, numbers: int) -> bool:
    """Whether `axes` can name a shape of `numbers` numbers: y and x last, t, z or c before, each once; a shape
    of [y, x] alone also takes axes of length 1 before it."""
    lead = axes[:-2]
    return (axes.endswith("yx") and set(lead) <= set(LEADING) and len(set(lead)) == len(lead)
            and (len(axes) == numbers or (numbers == 2 and len(axes) > 2)))


def _axes(url: str, asked: object, shape: tuple[int, ...], has: str) -> str:
    if asked is None and len(shape) == 2:
        return "yx"
    if isinstance(asked, str) and _fits(asked, len(shape)):
        return asked
    fit = ["".join(p) + "yx" for p in permutations(LEADING, len(shape) - 2)]
    if len(shape) == 2:
        fit += ["tyx"]
    choices = " or ".join(repr(a) for a in fit)
    problem = "is needed" if asked is None else f"is {asked!r}, which does not fit"
    raise ValueError(f"{url}: params.axes {problem}: {has}, and an .npz names no axes. It takes one letter of "
                     f"'tczyx' for each of the {len(shape)} numbers, each once, with y and x last: {choices}. "
                     "Which it is comes from the record: an array whose planes are the frames of a movie is t")


def open_array(src: Source, io: IO) -> Array:
    urls = [u for url in src.urls for u in io.expand(url)]
    params = dict(src.params)
    if len(urls) != 1:
        raise ValueError(f"{NAME} reads one .npz file, one array a file, and the urls name {len(urls)}: "
                         f"{urls[:4]}. A movie is one array of one file here; a movie kept in several files is "
                         "another snippet's")
    key, axes = params.get("key"), params.get("axes")
    return _Npz(_File(io, urls[0]), None if key is None else str(key), None if axes is None else str(axes))
