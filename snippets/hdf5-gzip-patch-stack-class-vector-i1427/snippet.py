"""A stack of image patches in an HDF5 file that is served gzip-compressed as a whole, and the per-patch class
vector that annotates it, which may lie in a second such file: `camelyonpatch_level_2_split_valid_x.h5.gz` of
Zenodo 2546921 (PatchCamelyon) is a gzip stream of 806 MB around one HDF5 file whose dataset `x`, uint8 stored
[32768, 96, 96, 3], is 32768 RGB patches, and `camelyonpatch_level_2_split_valid_y.h5.gz` holds `y`, uint8 stored
[32768, 1, 1, 1], one class number per patch.

The snippet is two readers, chosen by the params:

- without `classes` and `patches` it reads the stack `key` of one file, with the patch as z: czyx
  [3, 32768, 96, 96] for a stack stored zyxc;
- with them it is the label of that stack: zyx [32768, 96, 96], plane k filled with the class id of patch k. The
  vector `key` and the stack `patches` are looked for by name in the one or two files of `urls`; the stack is
  asked for its shape only.

A gzip stream has no index and starts only at its first byte, and HDF5 is read by offset. So the index is built
while the stream is read: the inflated bytes are cut into spans of 8 MiB, and at each span's first byte the
inflater's state is kept (zlib's `copy()`, some tens of kB) with the offset of the compressed byte it stands at. A
byte met before is reached again by inflating one span from its state; a byte ahead of every state is reached by
inflating on up to it and no further. Patch k therefore costs the compressed bytes from the file's start up to
what HDF5 reads for it, once in a job, and what lies before is then free. The compressed bytes come through
`io.open` (range requests, cached by `io`, counted against the job's cap); nothing is staged whole and nothing is
written.

h5py reads the inflated file through a file object over that stream, so every layout h5py reads is read as it
is. The arrays of one binding that name the same url share its stream, its index and the open file. See README.md.
"""
import atexit
import weakref
import zlib
from collections import OrderedDict
from contextlib import contextmanager
from typing import Any, BinaryIO, Iterator

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "hdf5-gzip-patch-stack-class-vector-i1427"
GZIP = b"\x1f\x8b"
HDF5 = b"\x89HDF\r\n\x1a\n"
WBITS = 31                      # zlib: a gzip header and trailer around the deflate stream
SPAN = 8 << 20                  # inflated bytes between two kept inflater states
HELD = 6                        # inflated spans kept in memory, the last ones used (48 MiB)
FED = 1 << 16                   # compressed bytes handed to the inflater at a time
FIRST_READ = 1 << 20            # compressed bytes asked of io at first: one of its cache blocks
MAX_READ = 32 << 20             # ... doubling to four 8 MiB range requests side by side while the stream is read on
USERBLOCK_MAX = 8 << 20         # how far a superblock behind a user block is looked for (at 512, 1024, 2048, ...)
CHUNK_CACHE = 16 << 20          # HDF5's chunk cache per dataset: a chunk up to this size is read in one piece
CANONICAL = "czyx"              # the order a stack is presented in; z is the patch
DEFAULT_AXES = "zyx"            # the storage order of a rank 3 stack, unless params.axes says otherwise
DESCRIBED = 12                  # members of a group opened for an error (dtype and stored shape); the rest by name
NAMED = 40                      # member names, or class numbers, in an error before it is cut
MAX_PATCHES = 1 << 26           # a vector longer than this is not a per-patch class list read whole
MAX_WHOLE = 2 ** 53             # beyond it a float64 no longer tells whole numbers apart


class _Ahead:
    """The file's compressed bytes from an offset on, in reads that double from FIRST_READ to MAX_READ while
    they follow one another: a look at the file's start costs one block, a pass over it is several range
    requests at once. A read somewhere else starts small again (its bytes are in io's cache by then)."""

    def __init__(self, io: IO, url: str) -> None:
        self._io, self._url = io, url
        try:
            self._raw: BinaryIO = io.open(url)
        except NeedsFetch:      # a deflated zip member, or a server without Range: the file is staged whole
            self._raw = self._whole()
        self._buf, self._start, self._next = b"", 0, FIRST_READ
        self._last = False      # the buffer ends where the file ends

    def _whole(self) -> BinaryIO:
        return open(self._io.fetch(self._url), "rb")

    def read(self, at: int, n: int) -> bytes:
        """Compressed bytes [at, at + n), fewer only at the file's end."""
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
    """A place in the gzip stream: the inflater there, the offset of the first compressed byte it has not taken,
    and what it has inflated of the span it stands in."""

    def __init__(self, z: Any, at: int) -> None:
        self.z, self.at, self.data = z, at, bytearray()


class _Inflated:
    """The bytes a gzip file inflates to, readable at any offset.

    The inflated bytes are cut into spans of SPAN bytes. `_states[i]` is what it takes to inflate span i: the zlib
    object as it stood at the span's first byte and the offset of the first compressed byte it has not taken.
    `_tip` stands in the last span known, which is inflated only as far as a read has asked; when it is full, the
    state of the next span is kept. A span behind the tip is inflated whole from a copy of its state (its
    compressed bytes were read before). Several gzip members one after another are one stream."""

    def __init__(self, io: IO, url: str) -> None:
        self._ahead, self._where = _Ahead(io, url), url
        head = self._ahead.read(0, 8)
        if head[:2] != GZIP:
            what = ("an HDF5 file as it is, which a reader of plain HDF5 opens by range" if head == HDF5
                    else "not a gzip file")
            raise ValueError(f"{url}: its first bytes are {head!r}, {what}; a gzip file starts with {GZIP!r} and "
                             f"{NAME} reads an HDF5 file inside a gzip stream (.h5.gz)")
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
                                 "of the file") from None
            used = len(data) - len(cur.z.unused_data if cur.z.eof else cur.z.unconsumed_tail)
            if not out and not used and not cur.z.eof:
                raise ValueError(f"{self._where}: the gzip stream is cut short: the file ends at byte {cur.at}, "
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
def _raising(*streams: _Inflated) -> Iterator[None]:
    """Around what h5py reads: an error of h5py's that a failed read of a stream caused is raised as that
    read's own error (BudgetExceeded, HostNotAllowed, a gzip stream cut short)."""
    for stream in streams:
        stream.failure = None
    try:
        yield
    except Exception as e:
        causes = [stream.failure for stream in streams if stream.failure is not None]
        for stream in streams:
            stream.failure = None
        if causes and causes[0] is not e:
            raise causes[0] from None
        raise


class _View:
    """The first `size` bytes of the inflated stream as the seekable file h5py reads. The size is the HDF5
    file's own statement of its length (`_length`): the stream's end is not known before all of it is inflated,
    and h5py asks for the end of its file when it opens it."""

    def __init__(self, stream: _Inflated, size: int, where: str) -> None:
        self._stream, self._size, self._where, self._pos = stream, size, where, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self._size)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        left = max(0, self._size - self._pos)
        n = left if n is None or n < 0 else min(n, left)
        data = self._stream.read(self._pos, n)
        if len(data) < n:       # the gzip stream ended inside what the HDF5 file says it is
            self._stream.failure = ValueError(
                f"{self._where}: the gzip stream ends at inflated byte {self._stream.size}, and the HDF5 file "
                f"in it says it is {self._size} bytes long: the file is cut short")
            raise self._stream.failure
        self._pos += len(data)
        return data

    def readinto(self, b: Any) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)


def _length(stream: _Inflated, url: str) -> int:
    """The length of the HDF5 file the stream inflates to, from its superblock: the end-of-file address, the
    first byte behind everything HDF5 allocated. The superblock lies at byte 0, or behind a user block at 512,
    1024, 2048, ... as HDF5 itself looks for it. A stream that holds none is refused with what it starts with."""
    at = 0
    while at <= USERBLOCK_MAX:
        block = stream.read(at, 64)
        if block[:8] == HDF5:
            break
        if len(block) < 64:
            at = USERBLOCK_MAX
        at = max(512, 2 * at)
    else:
        raise ValueError(f"{url}: the gzip stream does not inflate to an HDF5 file: its bytes start with "
                         f"{stream.read(0, 16)!r}, an HDF5 file with {HDF5!r}; {NAME} reads an HDF5 file "
                         "that is gzip-compressed as a whole (.h5.gz), not an archive of files")
    version = block[8]
    if version in (0, 1):       # sizes of offsets at byte 13; the addresses follow 24 (28 in version 1) bytes
        width, first = block[13], 24 if version == 0 else 28
    elif version in (2, 3):     # sizes of offsets at byte 9; the addresses follow 12 bytes
        width, first = block[9], 12
    else:
        raise ValueError(f"{url}: the HDF5 file in the gzip stream has superblock version {version}, and {NAME} "
                         "knows versions 0 to 3")
    if width not in (2, 4, 8) or len(block) < first + 3 * width:
        raise ValueError(f"{url}: the HDF5 superblock in the gzip stream states addresses of {width} bytes, "
                         "which is not an HDF5 file h5py reads")
    # base address, then the free-space (version 0, 1) or superblock-extension (2, 3) address, then the end of file
    base = int.from_bytes(block[first:first + width], "little")
    end = int.from_bytes(block[first + 2 * width:first + 3 * width], "little")
    # the address counts from the file's first byte where the superblock lies at the base address it states (a
    # user block included); HDF5 moves both by the difference where it does not
    return end - (base - at) if base != at else end


class _File:
    """One .h5.gz: its inflated stream and the HDF5 file h5py opened over it."""

    def __init__(self, io: IO, url: str) -> None:
        self.io, self.where = io, url
        self.stream = _Inflated(io, url)
        size = _length(self.stream, url)
        try:
            with _raising(self.stream):
                self.h5: h5py.File = h5py.File(_View(self.stream, size, url), "r", rdcc_nbytes=CHUNK_CACHE)
        except (OSError, RuntimeError) as e:    # h5py's errors for a file HDF5 does not open
            raise ValueError(f"{url}: h5py cannot open what the gzip stream inflates to as HDF5 ({e})") from None

    def close(self) -> None:
        try:
            self.h5.close()
        except Exception:       # closed before, or h5py is no longer there to close it
            pass


_FILES: dict[str, _File] = {}                   # by url: the arrays of one binding share one stream and open file
_OPENED: weakref.WeakSet = weakref.WeakSet()    # every file still in use, whatever holds it


def _file(io: IO, url: str) -> _File:
    known = _FILES.get(url)
    if known is None or known.io is not io:
        known = _FILES[url] = _File(io, url)
        _OPENED.add(known)
    return known


@atexit.register
def _close() -> None:
    """Close every HDF5 file still open when the interpreter exits. One left open is closed by the HDF5 library's
    own exit handler, which runs after the interpreter is gone and calls back into it for the file object h5py
    reads through: the process then ends with a segmentation fault, after its work is done and reported."""
    for file in list(_OPENED):
        file.close()


def _what(node: object) -> str:
    if isinstance(node, h5py.Dataset):
        try:
            layout = f"chunks {[int(n) for n in node.chunks]}" if node.chunks else "contiguous"
            return f"{node.dtype} {[int(n) for n in node.shape]}, {layout}"
        except Exception:       # a type numpy has no name for
            return "a dataset of a type h5py does not read"
    return "a group" if isinstance(node, h5py.Group) else "not a dataset or a group"


def _offers(group: h5py.Group, walked: str) -> str:
    """What a group holds, for an error: its members' names (link names, no member's header read), and for the
    first DESCRIBED of them what each is, a group or a dataset with its dtype, stored shape and layout. Nothing
    below the group is visited."""
    names = sorted(group.keys())
    where = f"group {walked!r}" if walked else "the root"
    if not names:
        return f"{where} holds nothing"
    rows = [f"{name} ({_what(group.get(name))})" for name in names[:DESCRIBED]]
    rows += names[DESCRIBED:NAMED]
    more = f", ... ({len(names)} in all, the last {names[-1]})" if len(names) > NAMED else ""
    described = "" if len(names) <= DESCRIBED else f"; the first {DESCRIBED} with what they are"
    return (f"{where} holds {len(names)} member{'s' if len(names) != 1 else ''} (a dataset with its dtype, "
            f"stored shape and layout{described}): {', '.join(rows)}{more}")


def _walk(f: h5py.File, key: str) -> tuple[h5py.Dataset | None, str]:
    """The dataset of numbers at `key`, reached one path component at a time, or None with why it is none and
    what the last group reached holds."""
    node: h5py.Group | h5py.Dataset = f
    walked = ""
    for part in [p for p in key.split("/") if p]:
        if not isinstance(node, h5py.Group):
            return None, f"{walked!r} is a dataset ({_what(node)}), not a group; it is the one to name"
        if part not in node:
            return None, f"there is no member {part!r}; {_offers(node, walked)}"
        node = node.get(part)
        walked = f"{walked}/{part}".lstrip("/")
    if isinstance(node, h5py.Group):
        return None, f"it is a group, not a dataset; {_offers(node, walked)}. Name one of its datasets"
    if not isinstance(node, h5py.Dataset):
        return None, "it is not a dataset (a committed datatype or a link that leads nowhere)"
    if node.dtype.kind not in "biuf":
        return None, (f"it is {node.dtype} {[int(n) for n in node.shape]} (text, references or a compound), not "
                      "an array of numbers")
    return node, walked


def _held(files: list[_File]) -> str:
    """What every file of the binding holds at its root, for an error."""
    return "; ".join(f"{file.where}: {_offers(file.h5, '')}" for file in files)


def _find(files: list[_File], name: object, param: str, role: str) -> tuple[_File, h5py.Dataset, str]:
    """The dataset `name` and the file that holds it. It is looked for in every file of `urls`; refused, with
    what the files hold, when the name is missing, in none of them, or in more than one."""
    if not isinstance(name, str) or not name.strip("/"):
        raise ValueError(f"params.{param} is needed, the HDF5 path of {role} (got {name!r}). {_held(files)}. A "
                         f"group's members are listed by naming the group as {param}")
    hits: list[tuple[_File, h5py.Dataset, str]] = []
    misses: list[str] = []
    for file in files:
        ds, said = _walk(file.h5, name)     # its path where it is a dataset, why it is none where it is not
        if ds is not None:
            hits.append((file, ds, said))
        else:
            misses.append(f"{file.where}: {said}")
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise ValueError(f"params.{param} {name!r}, {role}, names no dataset of numbers. {'; '.join(misses)}")
    raise ValueError(f"params.{param} {name!r}, {role}, is a dataset of {len(hits)} of the files in urls, and "
                     f"{NAME} cannot tell which is meant: give the one file that holds it, and one other file "
                     f"at most. {_held(files)}")


def _stored_axes(ds: h5py.Dataset, key: str, axes: object, param: str) -> str:
    """The axis letter of every stored dimension of the stack: z the patch, y and x its rows and columns, c its
    channels."""
    shape = [int(n) for n in ds.shape]
    takes = (f"one letter of {CANONICAL!r} per stored dimension, in storage order, none twice: z for the "
             "dimension that counts the patches, y and x for a patch's rows and columns, c for its channels, "
             "e.g. 'zyxc' for a stack stored [patches, height, width, channels]")
    if axes is None:
        if ds.ndim != 3:
            raise ValueError(f"params.axes is needed: params.{param} {key!r} is stored as {shape}, rank {ds.ndim}, "
                             f"and only a rank 3 stack has a default order ({DEFAULT_AXES!r}). It takes {takes}")
        axes = DEFAULT_AXES
    if (not isinstance(axes, str) or len(axes) != ds.ndim or len(set(axes)) != len(axes)
            or not set(axes) <= set(CANONICAL) or not {"z", "y", "x"} <= set(axes)):
        raise ValueError(f"params.axes {axes!r} does not fit params.{param} {key!r}, stored as {shape}: it takes "
                         f"{takes}; {ds.ndim} letters here, with z, y and x among them. A dataset that is not a "
                         "stack of patches is not for this snippet")
    if 0 in shape:
        raise ValueError(f"params.{param} {key!r} is stored as {shape}: it holds nothing")
    return axes


def _selection(sel: int | slice, n: int) -> tuple[int | slice, bool]:
    """One axis selection as h5py takes it (a non-negative int, or a slice with a positive step), and whether
    the rows it reads come out in the opposite order to the one asked for."""
    if not isinstance(sel, slice):
        return range(n)[sel], False     # IndexError when out of range, like numpy
    r = range(n)[sel]
    if len(r) == 0:
        return slice(0, 0), False
    if r.step > 0:
        return slice(r[0], r[-1] + 1, r.step), False
    return slice(r[-1], r[0] + 1, -r.step), True


class _Stack:
    """The stack of patches `ds`, in czyx order with the patch as z."""

    def __init__(self, file: _File, ds: h5py.Dataset, stored: str) -> None:
        self._file, self._ds, self._stored = file, ds, stored
        sizes = dict(zip(stored, (int(n) for n in ds.shape)))
        self.axes: str = "".join(a for a in CANONICAL if a in stored)
        self.shape: tuple[int, ...] = tuple(sizes[a] for a in self.axes)
        self.dtype: np.dtype = np.dtype(ds.dtype).newbyteorder("=")
        # z counts patches and is no length; the file is not asked for the size of a pixel (README)
        self.voxel_size_nm: dict[str, float] | None = None
        # a contiguous dataset is its patches one after another, and a box costs the stream up to its last row:
        # the plane is the unit. A chunked one is read by its chunks.
        self.access: str = "chunk" if ds.chunks else "plane"

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise KeyError(f"region names {unknown}, and the array's axes are {self.axes!r}")
        index: list[int | slice] = []
        kept: list[str] = []            # the axes the block keeps, in storage order
        undo: list[slice] = []          # per kept axis: reverse what was read forwards
        for a, n in zip(self._stored, self._ds.shape):
            sel, backwards = _selection(region.get(a, slice(None)), int(n))
            index.append(sel)
            if isinstance(sel, slice):
                kept.append(a)
                undo.append(slice(None, None, -1) if backwards else slice(None))
        with _raising(self._file.stream):
            block = np.asarray(self._ds[tuple(index)])      # h5py reads the hyperslab: only what lies under it
        block = block[tuple(undo)].transpose([kept.index(a) for a in CANONICAL if a in kept])
        return np.array(block, dtype=self.dtype, order="C")


class _ClassPlanes:
    """The label: zyx, one plane per patch, every pixel of plane k the class id of patch k."""

    def __init__(self, ids: np.ndarray, height: int, width: int) -> None:
        self._ids = ids                         # one unsigned integer per patch
        self.axes: str = "zyx"
        self.shape: tuple[int, ...] = (int(ids.size), height, width)
        self.dtype: np.dtype = ids.dtype
        self.voxel_size_nm: dict[str, float] | None = None
        self.access: str = "chunk"              # a read touches no file: the vector was read when it was opened

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise KeyError(f"region names {unknown}, and the array's axes are {self.axes!r}")
        picked = self._ids[region.get("z", slice(None))]        # IndexError for a plane that is not there
        sides: list[int] = []                                   # the lengths of y and x that the block keeps
        for a, n in zip("yx", self.shape[1:]):
            sel = region.get(a, slice(None))
            if isinstance(sel, slice):
                sides.append(len(range(n)[sel]))
            else:
                range(n)[sel]                                   # IndexError, as numpy raises it
        if picked.ndim == 0:
            return np.full(sides, picked, dtype=self.dtype)
        column = picked.reshape((picked.size,) + (1,) * len(sides))
        return np.array(np.broadcast_to(column, (picked.size, *sides)), order="C")


def _vector(ds: h5py.Dataset, key: str) -> np.ndarray:
    """The dataset `key` as stored, flat: one number per patch."""
    stored = [int(n) for n in ds.shape]
    if ds.size == 0 or ds.size != max(stored) or ds.size > MAX_PATCHES:
        raise ValueError(f"params.key {key!r} is stored as {stored}: not a vector with one number per patch (one "
                         f"dimension of at most {MAX_PATCHES} that counts the patches, every other one 1). With "
                         "params.classes and params.patches this snippet reads a label, and params.key is then "
                         "the class vector; the stack of patches is read without them")
    return np.asarray(ds[()]).ravel()


def _holds(numbers: np.ndarray) -> str:
    """The distinct numbers of the vector, each with the patches that have it, as an error names them."""
    found, counts = np.unique(numbers, return_counts=True)      # NaNs come last, as one entry
    rows = [f"{v:g} (x{n})" for v, n in zip(found.tolist(), counts.tolist())]
    more = f" and {len(rows) - NAMED} more" if len(rows) > NAMED else ""
    return f"{len(rows)} distinct numbers, each with the patches that have it: {', '.join(rows[:NAMED])}{more}"


def _ids(numbers: np.ndarray, key: str, classes: object) -> np.ndarray:
    """The vector as class ids: for each patch the 1-based position of its number in `classes`, in the smallest
    of uint8, uint16 and uint32 that holds the last. Refused: a number that is not whole, and a `classes` that
    is not exactly the numbers the vector holds."""
    holds = _holds(numbers)
    as_float = numbers.astype(np.float64)
    if not bool(np.all(np.isfinite(as_float) & (np.abs(as_float) <= MAX_WHOLE) & (as_float == np.floor(as_float)))):
        raise ValueError(f"dataset {key!r} holds numbers that are not class numbers (whole numbers): {holds}. It "
                         "is not a per-patch class vector this snippet can present as a label")
    whole = as_float.astype(np.int64)
    present, position = np.unique(whole, return_inverse=True)
    stored = [int(v) for v in present]
    listed = classes if isinstance(classes, (list, tuple)) else [classes]
    named = [int(v) if isinstance(v, float) and v.is_integer() else v for v in listed]   # 3.0, through JSON
    zero = (" The file numbers a class 0 and 0 is 'no class' to the harness, which is why ids are positions in "
            "this list, from 1: stored 0 is not id 0" if 0 in stored else "")
    if (classes is None or not named or len(set(named)) != len(named)
            or not all(isinstance(v, int) and not isinstance(v, bool) for v in named)):
        raise ValueError(f"params.classes is needed, the numbers that dataset {key!r} holds, each once, in class "
                         f"id order, as a list of whole numbers (got {classes!r}): a plane holds the 1-based "
                         f"position of its patch's number in the list. The dataset holds {holds}. Name exactly "
                         f"these, {stored} in the file's order (stored {stored[0]} is then id 1), with the source "
                         f"of what each number means in the binding's reasons: the file names no class.{zero}")
    if sorted(named) != stored:
        unnamed = sorted(set(stored) - set(named))
        absent = sorted(set(named) - set(stored))
        raise ValueError(f"params.classes {named} is not what dataset {key!r} holds, {holds}"
                         f"{f'; in the file and not named: {unnamed}' if unnamed else ''}"
                         f"{f'; named and on no patch: {absent}' if absent else ''}. Name exactly {stored}, in "
                         "class id order; a class list that differs from the file's numbers is not confirmed by "
                         f"the file.{zero}")
    id_of = np.array([named.index(v) + 1 for v in stored], dtype=np.uint32)     # per stored number, its id
    ids = id_of[position.ravel()]
    for dtype in (np.uint8, np.uint16):
        if len(named) <= np.iinfo(dtype).max:
            return ids.astype(dtype)
    return ids


def _label(files: list[_File], params: dict) -> Array:
    """The class vector `key` over the grid of the stack `patches`: the patch is the stack's z, and z must hold
    one plane per number of the vector."""
    _, vector, key = _find(files, params.get("key"), "key", "the dataset with one class number per patch")
    numbers = _vector(vector, key)
    _, stack, patches = _find(files, params.get("patches"), "patches",
                              "the stack of patches that params.key annotates (the paired raw's key)")
    stored = _stored_axes(stack, patches, params.get("axes"), "patches")
    shape = [int(n) for n in stack.shape]
    if shape[stored.index("z")] != numbers.size:
        fits = [i for i, n in enumerate(shape) if n == numbers.size]
        raise ValueError(f"params.axes {stored!r} puts z, the patch, on dimension {stored.index('z')} of "
                         f"params.patches {patches!r}, stored as {shape}: that is {shape[stored.index('z')]} "
                         f"planes, and params.key {key!r} holds {numbers.size} numbers; "
                         + (f"dimension {' or '.join(str(i) for i in fits)} of the stack (counted from 0) is "
                            "that long, so z goes there" if fits else "no dimension of the stack is that long, "
                            "so this is not the stack it annotates") + f". {_held(files)}")
    ids = _ids(numbers, key, params.get("classes"))
    return _ClassPlanes(ids, shape[stored.index("y")], shape[stored.index("x")])


def open_array(src: Source, io: IO) -> Array:
    label = "classes" in src.params or "patches" in src.params
    if not src.urls or len(src.urls) > (2 if label else 1):
        raise ValueError(f"{NAME} reads a stack of patches from one gzip-compressed HDF5 file, and with "
                         "params.classes and params.patches its class vector from the one or two files that "
                         f"hold the vector and the stack; got {len(src.urls)} urls. The stack of another file "
                         "is another entry of the binding")
    files = list({url: _file(io, url) for url in src.urls}.values())    # a url named twice is one file
    with _raising(*(file.stream for file in files)):
        if label:
            return _label(files, src.params)
        file, ds, key = _find(files, src.params.get("key"), "key", "the stack of patches to read")
        return _Stack(file, ds, _stored_axes(ds, key, src.params.get("axes"), "key"))
