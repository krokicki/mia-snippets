"""One HDF5 dataset, named by its key, of an `.h5` file that is a member of a gzip-compressed tar archive
(`basil.tar.gz` holding `basil/basil_vol001.h5`, whose `volumes/image` is the EM volume and `volumes/segmentation`
its neuron ids), as `zyx`, for a member of any size: neither the archive nor the member is held in memory or
written anywhere by the snippet.

A gzip stream has no index and starts only at its first byte, and HDF5 is read by offset: its headers lie between
its datasets, wherever the writer put them. So the index is built while the stream is read. The inflated bytes are
cut into spans of 8 MiB, and at each span's first byte the inflater's state is kept (zlib's `copy()`, about 40 kB:
the 32 kB window and the bit position) with the archive offset it stands at. Any byte met before is then reached
again by inflating one span from its state, and a byte ahead of every state extends the index up to it and no
further. The compressed bytes come through `io.open` (range requests, cached by `io`, counted against the job's
cap), in reads that run at most 32 MiB ahead of the furthest byte asked for.

h5py reads the member through a file object over that stream, so every layout h5py reads (contiguous, chunked,
with HDF5's own filters) is read as it is. The arrays of one binding that name the same archive share its index,
its walk of the tar and the open HDF5 file.
"""
import atexit
import posixpath
import tarfile
import weakref
import zlib
from collections import OrderedDict
from contextlib import contextmanager
from fnmatch import fnmatchcase
from itertools import product
from typing import Any, BinaryIO, Iterator

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "hdf5-targz-member-i799"
GZIP = b"\x1f\x8b"
HDF5 = b"\x89HDF\r\n\x1a\n"
WBITS = 31                      # zlib: a gzip header and trailer around the deflate stream
SPAN = 8 << 20                  # inflated bytes between two kept inflater states
HELD = 6                        # inflated spans kept in memory, the last ones used (48 MiB)
FED = 1 << 16                   # compressed bytes handed to the inflater at a time
FIRST_READ = 1 << 20            # compressed bytes asked of io at first: one of its cache blocks
MAX_READ = 32 << 20             # ... doubling to four 8 MiB range requests side by side while the stream is read on
SUFFIXES = (".h5", ".hdf5", ".hdf")     # what the default member (no params.member) ends in
MEMBERS_MAX = 60                # member names an error lists
KEYS_MAX = 60                   # datasets an error lists


class _Ahead:
    """The archive's compressed bytes from an offset on, in reads that double from FIRST_READ to MAX_READ while
    they follow one another: a look at the archive's start costs one block, a pass over it is several range
    requests at once. A read somewhere else starts small again (its bytes are in io's cache by then)."""

    def __init__(self, io: IO, url: str) -> None:
        self._io, self._url = io, url
        try:
            self._raw: BinaryIO = io.open(url)
        except NeedsFetch:      # a server without Range or Content-Length: the archive is staged whole
            self._raw = self._whole()
        self._buf, self._start, self._next = b"", 0, FIRST_READ
        self._last = False      # the buffer ends where the archive ends

    def _whole(self) -> BinaryIO:
        return open(self._io.fetch(self._url), "rb")

    def read(self, at: int, n: int) -> bytes:
        """Archive bytes [at, at + n), fewer only at the archive's end."""
        end = self._start + len(self._buf)
        if not (self._start <= at and (at + n <= end or self._last and at <= end)):
            if not self._start <= at <= end:
                self._next = FIRST_READ
            want = max(n, self._next)
            self._raw.seek(at)
            try:
                data = self._raw.read(want)
            except NeedsFetch:  # a server that answers a range request with the whole file: staged whole, once
                self._raw = self._whole()
                self._raw.seek(at)
                data = self._raw.read(want)
            self._buf, self._start, self._last = data, at, len(data) < want
            self._next = min(2 * self._next, MAX_READ)
        return self._buf[at - self._start:at - self._start + n]


class _Cursor:
    """A place in the gzip stream: the inflater there, the archive offset of the first compressed byte it has not
    taken, and what it has inflated of the span it stands in."""

    def __init__(self, z: Any, at: int) -> None:
        self.z, self.at, self.data = z, at, bytearray()


class _Inflated:
    """The bytes a gzip file inflates to, readable at any offset.

    The inflated bytes are cut into spans of SPAN bytes. `_states[i]` is what it takes to inflate span i: the zlib
    object as it stood at the span's first byte and the archive offset of the first compressed byte it has not
    taken. `_tip` stands in the last span known, which is inflated only as far as a read has asked; when it is
    full, the state of the next span is kept. A span behind the tip is inflated whole from a copy of its state
    (its compressed bytes were read before). Several gzip members one after another are one stream."""

    def __init__(self, io: IO, url: str) -> None:
        self._ahead, self._where = _Ahead(io, url), url
        head = self._ahead.read(0, 8)
        if head[:2] != GZIP:
            raise ValueError(f"{url}: not a gzip file: its first bytes are {head!r}, a gzip file starts with "
                             f"{GZIP!r}; {NAME} reads an HDF5 member of a tar.gz")
        self._tip = _Cursor(zlib.decompressobj(WBITS), 0)
        self._states: list[tuple[Any, int]] = [(self._tip.z.copy(), 0)]
        self._spans: OrderedDict[int, bytes] = OrderedDict()    # whole spans behind the tip, the last ones used
        self.size: int | None = None        # the inflated length, known once the stream's end was reached
        # what a read raised last: h5py reports a failed read of its file as an error of its own, and the caller
        # raises this one in its place (`_raising`), so that a byte cap stays a byte cap
        self.failure: BaseException | None = None

    def _pump(self, cur: _Cursor, upto: int) -> bool:
        """Inflate on at `cur` until its span holds `upto` bytes. True when the stream ended before that."""
        while len(cur.data) < upto:
            if cur.z.eof:                   # a gzip member ended: another may follow
                if self._ahead.read(cur.at, 2) != GZIP:     # the end of the file, or padding behind the last one
                    return True
                cur.z = zlib.decompressobj(WBITS)
            data = self._ahead.read(cur.at, FED)
            try:
                out = cur.z.decompress(data, upto - len(cur.data))
            except zlib.error as e:
                raise ValueError(f"{self._where}: not a gzip stream that can be inflated ({e}), at byte {cur.at} "
                                 "of the archive") from None
            used = len(data) - len(cur.z.unused_data if cur.z.eof else cur.z.unconsumed_tail)
            if not out and not used and not cur.z.eof:
                raise ValueError(f"{self._where}: the gzip stream is cut short: the archive ends at byte {cur.at}, "
                                 "in the middle of its data")
            cur.data += out
            cur.at += used
        return False

    def _span(self, i: int, need: int) -> bytes | bytearray:
        """Span i: whole, or at the tip at least its first `need` bytes; shorter or empty at and behind the
        stream's end."""
        tip = self._tip
        while self.size is None:
            last = len(self._states) - 1
            if i < last or i == last and len(tip.data) >= need:
                break
            if self._pump(tip, need if i == last else SPAN):
                self.size = last * SPAN + len(tip.data)
            elif len(tip.data) == SPAN:
                self._hold(last, bytes(tip.data))
                tip.data = bytearray()
                self._states.append((tip.z.copy(), tip.at))
        last = len(self._states) - 1
        if i >= last:
            return tip.data if i == last else b""
        if i not in self._spans:
            again = _Cursor(self._states[i][0].copy(), self._states[i][1])  # the kept state stays as it is
            self._pump(again, SPAN)
            self._hold(i, bytes(again.data))
        self._spans.move_to_end(i)
        return self._spans[i]

    def _hold(self, i: int, span: bytes) -> None:
        self._spans[i] = span
        while len(self._spans) > HELD:
            self._spans.popitem(last=False)

    def read(self, start: int, n: int) -> bytes:
        """Inflated bytes [start, start + n), fewer when the stream ends before."""
        parts: list[bytes | bytearray] = []
        try:
            while n > 0:
                first = start % SPAN
                piece = self._span(start // SPAN, min(first + n, SPAN))[first:first + n]
                if not piece:
                    break
                parts.append(piece)
                start, n = start + len(piece), n - len(piece)
        except BaseException as e:
            self.failure = e
            raise
        return b"".join(parts)


@contextmanager
def _raising(stream: _Inflated) -> Iterator[None]:
    """Around what h5py reads: an error of h5py's that a failed read of the stream caused is raised as that
    read's own error (BudgetExceeded, HostNotAllowed, a gzip stream cut short)."""
    stream.failure = None
    try:
        yield
    except Exception as e:
        cause, stream.failure = stream.failure, None
        if cause is not None and cause is not e:
            raise cause from None
        raise


class _View:
    """Bytes [offset, offset + size) of the inflated stream as a seekable file with a position of its own: the
    whole stream for tarfile (`size` None: its end is not known before it is reached), one member for h5py."""

    def __init__(self, stream: _Inflated, offset: int = 0, size: int | None = None) -> None:
        self.stream, self._offset, self._size, self._pos = stream, offset, size, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        if whence == 2 and self._size is None:
            raise OSError("the end of a gzip stream is not known before it is inflated")
        pos += (0, self._pos, self._size or 0)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        if self._size is not None:
            left = max(0, self._size - self._pos)
            n = left if n is None or n < 0 else min(n, left)
        elif n is None or n < 0:
            raise OSError("a gzip stream is read by length, not to its end")
        data = self.stream.read(self._offset + self._pos, n)
        self._pos += len(data)
        return data

    def readinto(self, b: Any) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)


def _name(name: str) -> str:
    """A member name as it is compared: `./a/vol.h5` and `a/vol.h5` are one member."""
    return posixpath.normpath(name)


def _listed(items: list[str], limit: int) -> str:
    return ", ".join(items[:limit]) + (f", ... ({len(items)} in all)" if len(items) > limit else "") or "none"


class _Archive:
    """One tar.gz: its inflated stream, the members met so far and the HDF5 files opened in it. The tar is walked
    one header at a time and only as far as a member is looked for; a header lies behind the member before it."""

    def __init__(self, io: IO, url: str) -> None:
        self.io, self.where = io, url
        self.stream = _Inflated(io, url)
        try:
            self._tar = tarfile.open(fileobj=_View(self.stream), mode="r:")
        except tarfile.TarError as e:
            raise ValueError(f"{url}: the gzip stream does not hold a tar archive ({e}); {NAME} reads an HDF5 "
                             "member of a tar.gz") from None
        self._members: list[tarfile.TarInfo] = []       # in archive order, as far as walked
        self._walked = False                            # the archive's end was reached
        self._files: dict[str, h5py.File] = {}

    def _next(self) -> tarfile.TarInfo | None:
        if self._walked:
            return None
        try:
            info = self._tar.next()
        except tarfile.TarError as e:
            last = self._members[-1].name if self._members else None
            raise ValueError(f"{self.where}: the tar archive cannot be read on behind member {last!r} ({e})") from None
        if info is None:
            self._walked = True
        else:
            self._members.append(info)
        return info

    def _each(self) -> Iterator[tarfile.TarInfo]:
        """Every member, in archive order: those met before, then the walk on from there."""
        i = 0
        while True:
            if i < len(self._members):
                yield self._members[i]
                i += 1
            elif self._next() is None:
                return

    def member(self, member: str | None) -> tarfile.TarInfo:
        """The tar header of the member to read: the first regular member that `member` names (its name, or an
        fnmatch pattern), or without it the first one ending in SUFFIXES. Only an archive without such a member
        is walked to its end, and the error then lists what it holds."""
        want = None if member is None else _name(member)
        for info in self._each():
            name = _name(info.name)
            plain = info.isreg() and not info.issparse()
            if name == want and not plain:
                raise ValueError(f"{self.where}: member {info.name!r} is not a regular file stored in one piece "
                                 f"(tar type {info.type!r}{', sparse' if info.issparse() else ''}"
                                 f"{', a link to ' + repr(info.linkname) if info.linkname else ''})")
            # `._<name>` beside a file is the AppleDouble record macOS tar adds for it, not the file: only its
            # exact name reads it
            real = not posixpath.basename(name).startswith("._")
            if plain and (name == want or real and (
                    name.lower().endswith(SUFFIXES) if want is None else fnmatchcase(name, want))):
                return info
        files = [f"{_name(m.name)} ({m.size} bytes)" for m in self._members if m.isreg()]
        asked = f"no member {member!r}" if member is not None else f"no member ending in {SUFFIXES}"
        raise ValueError(f"{self.where} has {asked}; set params.member to one of its {len(files)} files: "
                         f"{_listed(files, MEMBERS_MAX)}")

    def file(self, info: tarfile.TarInfo) -> h5py.File:
        """The member as an open HDF5 file, opened once."""
        f = self._files.get(info.name)
        if f is None:
            where = f"{self.where} member {info.name}"
            try:
                with _raising(self.stream):
                    f = h5py.File(_View(self.stream, info.offset_data, info.size), "r")
            except (OSError, RuntimeError) as e:    # h5py's errors for a file HDF5 does not open
                head = self.stream.read(info.offset_data, 8)
                raise ValueError(f"{where}: h5py cannot open the member as HDF5 ({e}); its {info.size} bytes "
                                 f"start with {head!r}, an HDF5 file with {HDF5!r}") from None
            self._files[info.name] = f
        return f

    def close(self) -> None:
        for f in self._files.values():
            try:
                f.close()
            except Exception:       # closed before, or h5py is no longer there to close it
                pass
        self._files.clear()


_ARCHIVES: dict[str, _Archive] = {}     # by url: the arrays of one binding share one index, walk and open file
_OPENED: weakref.WeakSet = weakref.WeakSet()    # every archive still in use, whatever holds it


def _archive(io: IO, url: str) -> _Archive:
    known = _ARCHIVES.get(url)
    if known is None or known.io is not io:
        known = _ARCHIVES[url] = _Archive(io, url)
        _OPENED.add(known)
    return known


@atexit.register
def _close() -> None:
    """Close every HDF5 file still open when the interpreter exits. One left open is closed by the HDF5 library's
    own exit handler, which runs after the interpreter is gone and calls back into it for the file object h5py
    reads through: the process then ends with a segmentation fault, after its work is done and reported."""
    for archive in list(_OPENED):
        archive.close()


def _datasets(f: h5py.File) -> list[tuple[str, h5py.Dataset]]:
    """Every dataset of the file with its path, in the file's own (name) order."""
    found: list[tuple[str, h5py.Dataset]] = []

    def visit(name: str, obj: Any) -> None:
        if isinstance(obj, h5py.Dataset):
            found.append((name, obj))

    f.visititems(visit)
    return found


def _readable(ds: h5py.Dataset) -> bool:
    """A dataset this snippet presents: numbers or booleans, of two dimensions or more."""
    return ds.ndim >= 2 and ds.dtype.kind in "biuf" and all(n > 0 for n in ds.shape)


def _shown(name: str, ds: h5py.Dataset) -> str:
    """A dataset as an error lists it: `volumes/image (uint8, 72 x 2560 x 2560)`."""
    try:
        kind = ds.dtype.name
    except Exception:       # a type numpy has no name for
        kind = str(ds.dtype)
    return f"{name} ({kind}, {' x '.join(str(n) for n in ds.shape) or 'scalar'})"


def _resolution(ds: h5py.Dataset) -> list[float] | None:
    """The dataset's `resolution` attribute as numbers, None when it has none or it is not numbers."""
    if "resolution" not in ds.attrs:
        return None
    try:
        values = np.asarray(ds.attrs["resolution"], dtype=float).reshape(-1)
    except Exception:       # text, a compound, or a type h5py does not read
        return None
    return [float(v) for v in values]


class _Dataset:
    def __init__(self, archive: _Archive, member: str | None, key: str | None, axes: str | None) -> None:
        info = archive.member(member)
        self._stream = archive.stream
        with _raising(self._stream):
            self._open(archive.file(info), f"{archive.where} member {info.name}", key, axes)

    def _open(self, f: h5py.File, where: str, key: str | None, axes: str | None) -> None:
        ds = None
        if key is not None and key.strip("/"):
            try:
                ds = f.get(key)
            except Exception:           # a link that does not resolve
                ds = None
        if not isinstance(ds, h5py.Dataset):
            every = _datasets(f)
            fit = [name for name, d in every if _readable(d)]
            if key is None and len(fit) == 1:
                key, ds = fit[0], f[fit[0]]
            else:
                asked = ("has several datasets and params.key names none" if key is None and fit else
                         "has no dataset of numbers with two dimensions or more" if key is None else
                         f"has no dataset {key!r}" + (" (it is a group)" if isinstance(ds, h5py.Group) else ""))
                raise ValueError(f"{where} {asked}; set params.key to one of its {len(every)} datasets: "
                                 f"{_listed([_shown(n, d) for n, d in every], KEYS_MAX)}")
        self._where = f"{where} dataset {key}"
        if not _readable(ds):
            raise ValueError(f"{self._where}: {_shown(str(key), ds)} is not an array of numbers with two dimensions "
                             "or more, which is what this snippet presents (a list of ids is not an image)")
        if axes is None:
            if ds.ndim not in (2, 3):
                raise ValueError(f"{self._where}: the dataset has {ds.ndim} dimensions {ds.shape}; set params.axes "
                                 f"to its axes in stored order, {ds.ndim} letters from czyx (zyx and yx are the "
                                 "defaults for 3 and 2 dimensions)")
            axes = "zyx"[3 - ds.ndim:]
        elif len(axes) != ds.ndim:
            raise ValueError(f"{self._where}: params.axes {axes!r} names {len(axes)} axes, the dataset has "
                             f"{ds.ndim} dimensions {ds.shape}")
        self._ds = ds
        self.axes: str = axes
        self.shape: tuple[int, ...] = tuple(int(n) for n in ds.shape)
        self.dtype: np.dtype = np.dtype(ds.dtype).newbyteorder("=")
        # `resolution` is nm per voxel, one number per dimension in the dataset's own order (40, 4, 4 for zyx);
        # one number per spatial axis where the dataset has a channel axis is read the same way
        res, spatial = _resolution(ds), [a for a in axes if a != "c"]
        if res is not None and len(res) == len(axes):
            res = [r for r, a in zip(res, axes) if a != "c"]
        self.voxel_size_nm: dict[str, float] | None = (
            dict(zip(spatial, res)) if res is not None and len(res) == len(spatial)
            and all(np.isfinite(r) and r > 0 for r in res) else None)
        # a contiguous dataset is its planes one after another, and a box costs the inflated bytes from its first
        # row to its last: the plane is the unit. A chunked one is read by its chunks.
        self.access = "chunk" if ds.chunks is not None else "plane"

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = set(region) - set(self.axes)
        if unknown:
            raise ValueError(f"{self._where}: the region names {sorted(unknown)}, the array's axes are {self.axes}")
        # each axis as the indices asked for: an int or a slice, checked against the shape as numpy checks them
        asked = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        lists = [np.atleast_1d(i) for i in asked]
        out = np.empty(tuple(i.size for i in lists), self.dtype)
        if out.size:
            # the last two dimensions as one box per step of the others, in rising order of the offsets in the
            # file, so that one read is one pass over the stream; the box is cut to the rows and columns asked for
            outer, (rows, cols) = lists[:-2], lists[-2:]
            box = tuple(slice(int(i.min()), int(i.max()) + 1) for i in (rows, cols))
            cut = np.ix_(rows - box[0].start, cols - box[1].start)
            rising = [np.argsort(i, kind="stable") for i in outer]
            with _raising(self._stream):
                for ranks in product(*(range(i.size) for i in outer)):
                    at = tuple(int(r[k]) for r, k in zip(rising, ranks))
                    planes = tuple(int(i[k]) for i, k in zip(outer, at))
                    out[at] = np.asarray(self._ds[planes + box])[cut]
        return out[tuple(slice(None) if i.ndim else 0 for i in asked)]


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one dataset of one member of one archive, got {len(src.urls)} urls")
    url = src.urls[0]
    member, key, axes = (src.params.get(k) for k in ("member", "key", "axes"))
    if "::" in url[url.find("/", url.find("://") + 3):]:
        raise ValueError(f"{url}: the url is the archive's own; name the member with params.member "
                         "(io reads `::` as a zip member)")
    for what, value in (("member", member), ("key", key), ("axes", axes)):
        if value is not None and not (isinstance(value, str) and value):
            raise ValueError(f"params.{what} must be text, got {value!r}")
    if axes is not None and not (set(axes) <= set("czyx") and len(set(axes)) == len(axes) and {"y", "x"} <= set(axes)):
        raise ValueError(f"params.axes must be the dataset's axes in stored order, letters from czyx with y and x "
                         f"and none twice, got {axes!r}")
    return _Dataset(_archive(io, url), member, key, axes)
