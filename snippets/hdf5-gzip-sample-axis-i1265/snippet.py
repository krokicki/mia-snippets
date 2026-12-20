"""One sample of an HDF5 dataset that stacks independent images (or volumes) along a sample axis, in an HDF5 file
that is served gzip-compressed as a whole: `NuCorpus-15M_part_18.h5.gz` of Zenodo 18168975 is a gzip stream of
6.1 GB around one HDF5 file of 9.7 GB, whose dataset `images`, stored [775870, 112, 112] uint8, is 775870
single-nucleus crops. The sample axis is none of c, z, y, x, so an array of this snippet is ONE sample, `index`
along the sample axis, presented as the yx image (zyx, czyx volume) it is; a binding holds one entry per sample.

A gzip stream has no index and starts only at its first byte, and HDF5 is read by offset. So the index is built
while the stream is read: the inflated bytes are cut into spans of 8 MiB, and at each span's first byte the
inflater's state is kept (zlib's `copy()`, some tens of kB) with the offset of the compressed byte it stands at. A
byte met before is reached again by inflating one span from its state; a byte ahead of every state is reached by
inflating on up to it and no further. Sample k of a contiguous dataset therefore costs the compressed bytes from
the file's start up to the sample, once in a job, and the samples before it are then free. The compressed bytes
come through `io.open` (range requests, cached by `io`, counted against the job's cap); nothing is staged whole
and nothing is written.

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

NAME = "hdf5-gzip-sample-axis-i1265"
GZIP = b"\x1f\x8b"
HDF5 = b"\x89HDF\r\n\x1a\n"
WBITS = 31                      # zlib: a gzip header and trailer around the deflate stream
SPAN = 8 << 20                  # inflated bytes between two kept inflater states
HELD = 6                        # inflated spans kept in memory, the last ones used (48 MiB)
FED = 1 << 16                   # compressed bytes handed to the inflater at a time
FIRST_READ = 1 << 20            # compressed bytes asked of io at first: one of its cache blocks
MAX_READ = 32 << 20             # ... doubling to four 8 MiB range requests side by side while the stream is read on
USERBLOCK_MAX = 8 << 20         # how far a superblock behind a user block is looked for (at 512, 1024, 2048, ...)
SAMPLE = "n"                                        # the letter of the sample axis in params.axes
CANONICAL = "czyx"                                  # the order every array is presented in
DEFAULT_AXES = {3: "nyx", 4: "nzyx", 5: "nczyx"}    # storage order by rank, unless params.axes says otherwise
DESCRIBED = 12                  # members of a group opened for an error (dtype and stored shape); the rest by name
NAMED = 40                      # member names in an error before it is cut
UM_TO_NM = 1e3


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


def _whole(value: object) -> int | None:
    """A param that is a whole number, as an int (3.0 is one, through JSON; true is not); None otherwise."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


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
    where = f"group {walked!r}" if walked else "the file's root"
    if not names:
        return f"{where} holds nothing"
    rows = [f"{name} ({_what(group.get(name))})" for name in names[:DESCRIBED]]
    rows += names[DESCRIBED:NAMED]
    more = f", ... ({len(names)} in all, the last {names[-1]})" if len(names) > NAMED else ""
    described = "" if len(names) <= DESCRIBED else f"; the first {DESCRIBED} with what they are"
    return (f"{where} holds {len(names)} member{'s' if len(names) != 1 else ''} (a dataset with its dtype, "
            f"stored shape and layout{described}): {', '.join(rows)}{more}")


def _dataset(f: h5py.File, key: object) -> tuple[h5py.Dataset, str]:
    """The dataset at `key` and its path, reached one path component at a time. Without a key, the root's one
    member when that is a dataset of numbers. A key that is missing where the root holds more, names no member
    or ends at a group is refused with what the last group reached holds."""
    if key is None:
        names = list(f.keys())
        only = f.get(names[0]) if len(names) == 1 else None
        if isinstance(only, h5py.Dataset) and only.dtype.kind in "biuf":
            return only, names[0]
    if not isinstance(key, str) or not key.strip("/"):
        raise ValueError(f"params.key is needed, the HDF5 path of the dataset to read (got {key!r}): only a file "
                         f"whose root holds one dataset of numbers and nothing else is read without it; "
                         f"{_offers(f, '')}. A group's members are listed by naming the group as key")
    node: h5py.Group | h5py.Dataset = f
    walked = ""
    for part in [p for p in key.split("/") if p]:
        if not isinstance(node, h5py.Group):
            raise ValueError(f"params.key {key!r}: {walked!r} is a dataset ({_what(node)}), not a group; it is "
                             "the key to name")
        if part not in node:
            raise ValueError(f"params.key {key!r}: there is no member {part!r}; {_offers(node, walked)}")
        node = node.get(part)
        walked = f"{walked}/{part}".lstrip("/")
    if isinstance(node, h5py.Group):
        raise ValueError(f"params.key {key!r} is a group, not a dataset; {_offers(node, walked)}. Name one of its "
                         f"datasets, as {walked}/<member>")
    if not isinstance(node, h5py.Dataset):
        raise ValueError(f"params.key {key!r} is not a dataset (a committed datatype or a link that leads nowhere)")
    if node.dtype.kind not in "biuf":
        raise ValueError(f"params.key {key!r} is {node.dtype} {[int(n) for n in node.shape]} (text, references or "
                         "a compound), not an array of numbers")
    return node, walked


def _stored_axes(ds: h5py.Dataset, key: str, axes: object) -> str:
    """The axis letter of every stored dimension: `n` for the sample axis and letters of czyx for the rest."""
    shape = [int(n) for n in ds.shape]
    takes = (f"one letter per stored dimension, in storage order: {SAMPLE} for the sample axis (the dimension "
             f"that counts independent images) and different letters of {CANONICAL!r}, y and x among them, for "
             "the others")
    if axes is None:
        axes = DEFAULT_AXES.get(ds.ndim)
        if axes is None:
            raise ValueError(f"dataset {key!r} is stored as {shape}, rank {ds.ndim}: without params.axes a dataset "
                             f"of rank 3, 4 or 5 is read, as {', '.join(DEFAULT_AXES.values())}. A dataset of "
                             f"another rank needs params.axes, {takes}; one without a sample axis is not for this "
                             "snippet")
    if (not isinstance(axes, str) or len(axes) != ds.ndim or len(set(axes)) != len(axes)
            or not set(axes) <= set(SAMPLE + CANONICAL) or not {SAMPLE, "y", "x"} <= set(axes)):
        raise ValueError(f"params.axes {axes!r} does not fit dataset {key!r}, stored as {shape}: it takes {takes}; "
                         f"{ds.ndim} letters here, e.g. {DEFAULT_AXES.get(ds.ndim, 'nzyx')!r}")
    return axes


def _sample(ds: h5py.Dataset, key: str, stored: str, index: object) -> int:
    """params.index as the position along the sample axis; refused with the stored shape, the number of samples
    and what a sample costs when it is missing or outside the dataset."""
    shape = [int(n) for n in ds.shape]
    at = stored.index(SAMPLE)
    count = shape[at]
    rest = "".join(a for a in CANONICAL if a in stored)
    each = [shape[stored.index(a)] for a in rest]
    if ds.chunks:
        layout = f"in chunks of {[int(n) for n in ds.chunks]}"
        cost = "A sample costs the gzip stream from its start up to the last of the sample's chunks"
    else:
        layout = "contiguous"
        cost = "A sample costs the gzip stream from its start up to the sample"
        offset = ds.id.get_offset()
        if at == 0 and offset is not None:
            step = ds.dtype.itemsize * int(np.prod(shape[1:], dtype=np.int64))
            cost += (f": sample i ends at byte {offset + step} + {step} * i of the inflated file, and the "
                     "samples before it are then read at no further cost")
    holds = (f"dataset {key!r} is stored as {shape} (axes {stored!r}, {ds.dtype}, {layout}): {count} samples along "
             f"stored dimension {at}, each {rest} {each}")
    i = _whole(index)
    if i is None:
        raise ValueError(f"params.index is needed, the one sample this array is (got {index!r}); {holds}. index "
                         f"takes a whole number 0..{count - 1}; bind the file once per sample wanted. {cost}")
    if not 0 <= i < count:
        raise IndexError(f"params.index {i} is outside the dataset; {holds}. index takes a whole number "
                         f"0..{count - 1}. {cost}")
    return i


def _voxel_size(ds: h5py.Dataset, stored: str) -> dict[str, float] | None:
    """The voxel size in nm per spatial axis, from the first of these the file has: `element_size_um` on the
    dataset (the ImageJ HDF5 / ilastik convention, micrometres), `resolution` on the dataset (CREMI, nm),
    `element_size_um` on the file's root. Each is in storage order, one value per spatial dimension or one per
    stored dimension. None when there is none, or when the one found has another length or a value that is not
    a positive number."""
    spatial = [a for a in stored if a in "zyx"]
    for attrs, name, to_nm in ((ds.attrs, "element_size_um", UM_TO_NM), (ds.attrs, "resolution", 1.0),
                               (ds.file.attrs, "element_size_um", UM_TO_NM)):
        if name not in attrs:
            continue
        try:
            vals = [float(v) for v in np.ravel(attrs[name])]
        except (TypeError, ValueError):     # text, or something else that is not numbers
            return None
        if len(vals) == len(stored) and len(stored) != len(spatial):    # one per dimension: keep the spatial ones
            vals = [v for a, v in zip(stored, vals) if a in "zyx"]
        if len(vals) == len(spatial) and all(np.isfinite(v) and v > 0 for v in vals):
            return {a: v * to_nm for a, v in zip(spatial, vals)}
        return None
    return None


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


class _File:
    """One .h5.gz: its inflated stream and the HDF5 file h5py opened over it."""

    def __init__(self, io: IO, url: str) -> None:
        self.io, self.where = io, url
        self.stream = _Inflated(io, url)
        size = _length(self.stream, url)
        try:
            with _raising(self.stream):
                self.h5: h5py.File = h5py.File(_View(self.stream, size, url), "r")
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


class _Sample:
    """Sample `index` of dataset `ds`: the dataset without its sample axis, in czyx order."""

    def __init__(self, file: _File, ds: h5py.Dataset, stored: str, index: int) -> None:
        self._file, self._ds, self._stored, self._index = file, ds, stored, index
        sizes = dict(zip(stored, (int(n) for n in ds.shape)))
        self.axes: str = "".join(a for a in CANONICAL if a in stored)
        self.shape: tuple[int, ...] = tuple(sizes[a] for a in self.axes)
        self.dtype: np.dtype = np.dtype(ds.dtype).newbyteorder("=")
        self.voxel_size_nm: dict[str, float] | None = _voxel_size(ds, stored)
        # a contiguous dataset is its samples one after another, and a box costs the stream up to its last row:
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
            if a == SAMPLE:
                index.append(self._index)
                continue
            sel, backwards = _selection(region.get(a, slice(None)), int(n))
            index.append(sel)
            if isinstance(sel, slice):
                kept.append(a)
                undo.append(slice(None, None, -1) if backwards else slice(None))
        with _raising(self._file.stream):
            block = np.asarray(self._ds[tuple(index)])      # h5py reads the hyperslab: only the bytes under it
        block = block[tuple(undo)].transpose([kept.index(a) for a in CANONICAL if a in kept])
        return np.array(block, dtype=self.dtype, order="C")


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one gzip-compressed HDF5 file, got {len(src.urls)} urls; each sample of "
                         "each file is its own array (params.index)")
    url = src.urls[0]
    file = _file(io, url)
    with _raising(file.stream):
        ds, key = _dataset(file.h5, src.params.get("key"))
        stored = _stored_axes(ds, key, src.params.get("axes"))
        index = _sample(ds, key, stored, src.params.get("index"))
        return _Sample(file, ds, stored, index)
