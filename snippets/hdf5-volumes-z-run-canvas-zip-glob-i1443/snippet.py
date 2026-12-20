"""A set of independent 3-D HDF5 volumes of unlike shape and dtype, one file per volume, as ONE zyx array: the
files of a `<zip url>::<glob>` end to end along z (a z-run: a plane never joins two files), each file's planes at
the origin of a canvas as high and wide as the largest file, 0 beyond a file's own height and width.

Written for the 351 deflated .h5 members of Zenodo 14330011's synapse-net.zip (5.5 GB). What decides the design:

- A deflated zip member starts only at its first byte, and an array needs every file's shape before it is opened.
  So the open inflates each member only as far as h5py asks while it reads the header of ONE dataset (a few kB),
  from range reads of the zip, and never fetches a member whole for it.
- HDF5 writes a dataset's header where the file ended when the dataset was created: the header of the first
  dataset (`raw`) lies at the file's start, the header of one created after it (`labels/...`) behind the first
  one's chunks, at 92% of the file. So an array of such a dataset takes its layout from the first dataset's
  headers (`layout_key`) and its dtype from the binding (`dtype`); every file read is checked against both.
- A read fetches the members its planes lie in, whole (`io.fetch`: a chunk index lies all over the file), and
  h5py reads the box from the staged file.
- Some files declare int8 and hold unsigned bytes (grey values 0..255, as IMOD writes an MRC mode 0 file): read as
  int8 their values wrap, 128..255 landing below 0..127. No file says which it is, so the binding names those
  files (`unsigned`) and their stored bytes are presented as uint8, unchanged.

See README.md.
"""
import atexit
import bisect
import struct
import zlib
from collections import Counter, OrderedDict
from contextlib import contextmanager
from typing import Any, BinaryIO, Iterator
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "hdf5-volumes-z-run-canvas-zip-glob-i1443"
HDF5 = b"\x89HDF\r\n\x1a\n"
HEADER_MAX = 1 << 20    # inflated bytes of a deflated member within which the layout dataset's header must lie
FED = 1 << 14           # compressed bytes handed to the inflater at a time
SLACK = 256             # bytes allowed for a local header's extra field when the first read of a member is sized
HELD = 4                # HDF5 files kept open for reads, the last ones used
LISTED = 30             # datasets, folders or dtypes named in an error before it is cut
GLOB_CHARS = "*?["


class _Deep(Exception):
    """h5py asked for a byte of a deflated member behind HEADER_MAX: the header wanted is not at the file's start."""


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), as `io` splits a url."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


@contextmanager
def _raising(view: Any) -> Iterator[None]:
    """Around what h5py reads through `view`: an error of h5py's that a failed read of the file caused is raised
    as that read's own error (BudgetExceeded, HostNotAllowed, _Deep), so that a byte cap stays a byte cap."""
    if view is None:
        yield
        return
    view.failure = None
    try:
        yield
    except Exception as e:
        cause, view.failure = view.failure, None
        if cause is not None and cause is not e:
            raise cause from None
        raise


class _View:
    """A file that `io.open` gave (range reads, or a local file), as the file object h5py reads."""

    def __init__(self, raw: BinaryIO) -> None:
        self._raw = raw
        self.failure: BaseException | None = None

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._raw.tell()

    def seek(self, pos: int, whence: int = 0) -> int:
        return self._raw.seek(pos, whence)

    def read(self, n: int | None = -1) -> bytes:
        try:
            return self._raw.read(-1 if n is None else n)
        except BaseException as e:
            self.failure = e
            raise

    def readinto(self, b: Any) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)

    def close(self) -> None:
        self._raw.close()


class _Prefix:
    """The first bytes of a deflated zip member as the file object h5py reads: the member is inflated from its
    start, through range reads of the zip, only as far as a read asks, and never past HEADER_MAX (`_Deep`)."""

    def __init__(self, raw: BinaryIO, info: ZipInfo, where: str) -> None:
        self._raw, self._size, self._where = raw, info.file_size, where
        if info.flag_bits & 1 or info.compress_type != ZIP_DEFLATED:
            raise ValueError(f"{where}: the zip member is encrypted or packed with method {info.compress_type}; "
                             f"{NAME} reads stored and deflated members")
        raw.seek(info.header_offset)
        head = raw.read(30)
        if len(head) != 30 or head[:4] != b"PK\x03\x04":
            raise ValueError(f"{where}: the zip has no local file header at byte {info.header_offset}")
        name_len, extra_len = struct.unpack("<2H", head[26:30])
        self._at = info.header_offset + 30 + name_len + extra_len      # the next compressed byte to inflate
        self._end = self._at + info.compress_size
        self._z = zlib.decompressobj(-15)
        self._data = bytearray()
        self._pos = 0
        self.failure: BaseException | None = None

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

    def _inflate(self, upto: int) -> None:
        while len(self._data) < upto and not self._z.eof and self._at < self._end:
            self._raw.seek(self._at)
            piece = self._raw.read(min(FED, self._end - self._at))
            if not piece:
                break
            try:
                self._data += self._z.decompress(piece)
            except zlib.error as e:
                raise ValueError(f"{self._where}: the zip member does not inflate ({e})") from None
            self._at += len(piece)
        if len(self._data) < upto:
            raise ValueError(f"{self._where}: the zip member inflates to {len(self._data)} bytes and its directory "
                             f"entry says {self._size}: it is cut short")

    def read(self, n: int | None = -1) -> bytes:
        left = max(0, self._size - self._pos)
        n = left if n is None or n < 0 else min(n, left)
        try:
            if self._pos + n > HEADER_MAX:
                raise _Deep(self._pos)
            self._inflate(self._pos + n)
        except BaseException as e:
            self.failure = e
            raise
        data = bytes(self._data[self._pos:self._pos + n])
        self._pos += n
        return data

    def readinto(self, b: Any) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)

    def close(self) -> None:
        pass


def _h5(view: Any, where: str) -> h5py.File:
    """`view` (a file object, or the path of a staged file) opened by h5py; a file that is not HDF5 is refused
    with its first bytes."""
    try:
        with _raising(None if isinstance(view, str) else view):
            return h5py.File(view, "r")
    except (OSError, RuntimeError) as e:
        if isinstance(view, str):
            with open(view, "rb") as fh:
                first = fh.read(8)
        else:
            view.seek(0)
            first = view.read(8)
        if first != HDF5:
            raise ValueError(f"{where}: not an HDF5 file: its first bytes are {first!r}, an HDF5 file starts with "
                             f"{HDF5!r}; {NAME} reads HDF5 files") from None
        raise ValueError(f"{where}: h5py cannot open the file as HDF5 ({e})") from None


def _whole(io: IO, url: str) -> tuple[h5py.File, Any]:
    """The whole file for reading, and the file object h5py reads it through (None for a staged file): by range
    where `io` reads it so (a stored zip member, a plain url, a member the cache holds in an offline job), staged
    whole where it does not (a deflated zip member, a host without ranges)."""
    try:
        view: Any = _View(io.open(url))
    except NeedsFetch:
        return _h5(str(io.fetch(url)), url), None
    return _h5(view, url), view


def _numbers(node: object) -> bool:
    return isinstance(node, h5py.Dataset) and node.dtype.kind in "biuf"


def _stated(node: h5py.Dataset) -> tuple[tuple[int, ...], np.dtype]:
    return tuple(int(n) for n in node.shape), np.dtype(node.dtype).newbyteorder("=")


def _offers(h: h5py.File) -> str:
    """The file's datasets of numbers for an error: dtype, shape and where each header lies in the file."""
    rows: list[str] = []
    count = 0

    def visit(name: str, node: object) -> None:
        nonlocal count
        if _numbers(node):
            count += 1
            if len(rows) < LISTED:
                shape, dtype = _stated(node)
                rows.append(f"{name} ({dtype} {list(shape)}, header at byte {h5py.h5o.get_info(node.id).addr})")

    h.visititems(visit)
    if not rows:
        return "the file holds no dataset of numbers"
    more = f", ... ({count} in all)" if count > len(rows) else ""
    return f"the file's datasets of numbers (dtype, shape, where its header lies): {', '.join(rows)}{more}"


def _refuse(io: IO, url: str, why: str, key: str | None = None) -> ValueError:
    """The error for a file that does not fit, with what the file offers: the file is opened whole for it. With
    `key`, what the whole file says is wrong with that dataset comes before `why`."""
    h, view = _whole(io, url)
    try:
        with _raising(view):
            why = key is not None and _unfit(h, key) or why
            return ValueError(f"{url}: {why}; {_offers(h)} of {h.id.get_filesize()} bytes")
    finally:
        _shut(h, view)


def _shut(h: h5py.File, view: Any) -> None:
    try:
        h.close()
    except Exception:           # closed before
        pass
    if view is not None:
        view.close()


def _unfit(h: h5py.File, key: str) -> str | None:
    """Why dataset `key` of `h` is not a volume this snippet reads, or None when it is one."""
    node = h.get(key)
    if node is None:
        return f"there is no dataset {key!r}"
    if not _numbers(node):
        return f"{key!r} is {'a group' if isinstance(node, h5py.Group) else 'not an array of numbers'}"
    if node.ndim != 3 or 0 in node.shape:
        return (f"dataset {key!r} is {node.dtype} {[int(n) for n in node.shape]}; {NAME} reads a 3-D (z, y, x) "
                "dataset that is not empty, one volume per file")
    return None


_DEEP = ("its header is not within the first {limit} bytes of the file, so in a deflated zip member it cannot be "
         "read without inflating the member up to it, and reading it for each of the {n} files would fetch nearly "
         "every member whole. HDF5 writes a dataset's header where the file ended when the dataset was created, "
         "behind the chunks of the datasets written before it. Set params.layout_key to a dataset of the same "
         "shape whose header lies at the file's start (the lowest `header at byte` below): the files are then laid "
         "out by that dataset's shapes, and each file's {key!r} is checked against them when it is read. Set "
         "params.dtype too, the type that holds every file's {key!r}")


def _measure(io: IO, urls: list[str], key: str) -> list[tuple[tuple[int, ...], np.dtype]]:
    """Shape and dtype of dataset `key` in every file, from each file's header alone. A file `io` opens is read
    by range (a stored member, a plain url, a cached member offline); a deflated member is inflated from its
    first byte as far as its header reaches, the first blocks of all of them asked for at once."""
    stated: list[tuple[tuple[int, ...], np.dtype] | None] = [None] * len(urls)

    def take(i: int, view: Any) -> None:
        try:
            h = _h5(view, urls[i])
            try:
                with _raising(None if isinstance(view, str) else view):
                    why = _unfit(h, key)
                    if why is None:
                        stated[i] = _stated(h[key])
            finally:
                _shut(h, None)
        except _Deep:
            why = f"dataset {key!r} cannot be laid out from here: " + _DEEP.format(
                limit=HEADER_MAX, n=len(urls), key=key)
            raise _refuse(io, urls[i], why, key) from None
        if why is not None:
            raise _refuse(io, urls[i], why)

    deflated: dict[str, list[int]] = {}             # zip url -> the files that are deflated members of it
    for i, url in enumerate(urls):
        container, member = _split(url)
        try:
            view = _View(io.open(url))
        except NeedsFetch:
            if member is None:                      # a host without ranges: the file whole
                take(i, str(io.fetch(url)))
            else:
                deflated.setdefault(container, []).append(i)
            continue
        try:
            take(i, view)
        finally:
            view.close()
    for container, files in deflated.items():
        raw = io.open(container)
        with ZipFile(raw) as z:                     # the directory again: `io` gives names only
            members = {info.filename: info for info in z.infolist()}
        infos = [members[_split(urls[i])[1]] for i in files]
        many = getattr(io, "read_many", None)
        if many:                                    # the first block of every member, side by side
            many([(container, info.header_offset,
                   info.header_offset + 30 + len(info.filename.encode()) + SLACK + FED) for info in infos])
        for i, info in zip(files, infos):
            take(i, _Prefix(raw, info, urls[i]))
    return [s for s in stated if s is not None]


_LAYOUTS: dict[tuple[tuple[str, ...], str], tuple[IO, list[tuple[tuple[int, ...], np.dtype]]]] = {}
_OPEN: OrderedDict[str, tuple[IO, h5py.File, Any]] = OrderedDict()     # by url: the files open for reads


def _layout(io: IO, urls: list[str], key: str) -> list[tuple[tuple[int, ...], np.dtype]]:
    """`_measure`, once in a job for the arrays that share files and layout dataset (a raw and its labels)."""
    known = _LAYOUTS.get((tuple(urls), key))
    if known is None or known[0] is not io:
        known = _LAYOUTS[(tuple(urls), key)] = (io, _measure(io, urls, key))
    return known[1]


def _opened(io: IO, url: str) -> tuple[h5py.File, Any]:
    known = _OPEN.get(url)
    if known is None or known[0] is not io:
        if known is not None:
            _shut(known[1], known[2])
        _OPEN[url] = (io, *_whole(io, url))
        while len(_OPEN) > HELD:
            _, (_, h, view) = _OPEN.popitem(last=False)
            _shut(h, view)
    _OPEN.move_to_end(url)
    return _OPEN[url][1:]


@atexit.register
def _close() -> None:
    """Close every HDF5 file still open when the interpreter exits: one that h5py reads through a Python file
    object must not be left to the HDF5 library's own exit handler, which runs after the interpreter is gone."""
    while _OPEN:
        _, (_, h, view) = _OPEN.popitem()
        _shut(h, view)


def _files(src: Source, io: IO) -> list[str]:
    """The files of the urls, in binding order, a glob's matches sorted by name. A glob that matches nothing is
    refused with the folders the zip or directory holds; a file named twice is refused."""
    urls: list[str] = []
    for url in src.urls:
        container, member = _split(url)
        try:
            urls += io.expand(url)
        except ValueError as e:
            if member is None or not any(ch in member for ch in GLOB_CHARS):
                raise
            folders = Counter(name.rpartition("/")[0] + "/" for name in io.list(container) if not name.endswith("/"))
            rows = [f"{folder} ({n} files)" for folder, n in sorted(folders.items())[:LISTED]]
            more = f", ... ({len(folders)} folders in all)" if len(folders) > LISTED else ""
            raise ValueError(f"{e}. The pattern is matched against the whole member path and `*` also crosses "
                             f"`/`. {container} holds: {', '.join(rows)}{more}") from None
    twice = [url for url, n in Counter(urls).items() if n > 1]
    if twice:
        raise ValueError(f"{len(twice)} files are named by more than one url of this array, the first "
                         f"{twice[0]}: each file is one run of planes")
    if not urls:
        raise ValueError(f"{NAME} needs at least one url")
    return urls


def _forward(r: range) -> tuple[slice, slice]:
    """A range as the slice h5py takes (a positive step) and the slice that puts what was read in its order."""
    if r.step > 0:
        return slice(r[0], r[-1] + 1, r.step), slice(None)
    return slice(r[-1], r[0] + 1, -r.step), slice(None, None, -1)


def _inside(r: range, n: int) -> tuple[int, int]:
    """[a, b): the positions of `r` whose values lie below n (a range is monotone, so they are one run)."""
    hits = [i for i, v in enumerate(r) if v < n]
    return (hits[0], hits[-1] + 1) if hits else (0, 0)


class _Run:
    """The files end to end along z, each at the origin of the canvas."""

    def __init__(self, io: IO, urls: list[str], key: str, laid_by: str, shapes: list[tuple[int, ...]],
                 dtype: np.dtype, unsigned: frozenset[int] = frozenset()) -> None:
        self._io, self._urls, self._key, self._laid_by, self._shapes = io, urls, key, laid_by, shapes
        self._unsigned = unsigned       # the files whose signed integers are presented as unsigned
        self._starts = [0]
        for depth, _, _ in shapes[:-1]:
            self._starts.append(self._starts[-1] + depth)
        self._checked: set[int] = set()
        self.axes: str = "zyx"
        self.shape: tuple[int, ...] = (self._starts[-1] + shapes[-1][0], max(s[1] for s in shapes),
                                       max(s[2] for s in shapes))
        self.dtype: np.dtype = dtype
        self.voxel_size_nm: dict[str, float] | None = None
        # a box costs at least its plane's file where that is a deflated member, and the same is reported for
        # files read by range, so that the array is drawn from alike in every job (SPEC 2)
        self.access: str = "plane"

    def _dataset(self, k: int) -> tuple[h5py.Dataset, Any]:
        """Dataset `key` of file k, checked once against its place in the layout."""
        url = self._urls[k]
        h, view = _opened(self._io, url)
        with _raising(view):
            if k not in self._checked:
                why = _unfit(h, self._key)
                if why is None and _stated(h[self._key])[0] != self._shapes[k]:
                    why = (f"dataset {self._key!r} is {list(_stated(h[self._key])[0])} and the file was laid out as "
                           f"{list(self._shapes[k])}, the shape of its {self._laid_by!r}: the two are not one grid")
                if why is not None:
                    raise ValueError(f"{url}: {why}; {_offers(h)}")
                self._checked.add(k)
            return h[self._key], view

    def _as(self, block: np.ndarray, k: int) -> np.ndarray:
        """`block` of file k in the array's dtype, its values unchanged; refused where one does not fit. A file
        that params.unsigned names is first presented as the unsigned type of its width, its bytes unchanged."""
        if k in self._unsigned:
            block = block.view(_as_unsigned(block.dtype, self._urls[k], self._key))
        if block.dtype == self.dtype or block.size == 0 or np.can_cast(block.dtype, self.dtype, "safe"):
            return block.astype(self.dtype, copy=False)
        if block.dtype.kind in "biu" and self.dtype.kind in "iu":
            low, high, fits = int(block.min()), int(block.max()), np.iinfo(self.dtype)
            if fits.min <= low and high <= fits.max:
                return block.astype(self.dtype)
            held = f"values {low} to {high}"
        else:
            held = "values"
        raise ValueError(f"{self._urls[k]}: dataset {self._key!r} is {block.dtype} with {held} that the array's "
                         f"dtype {self.dtype} does not hold unchanged; set params.dtype to a type that holds every "
                         f"file's values (for these two, {np.result_type(block.dtype, self.dtype)})")

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise KeyError(f"region names {unknown}, and the array's axes are {self.axes!r}")
        picks: list[range] = []
        for a, n in zip(self.axes, self.shape):
            sel = region.get(a, slice(None))
            if isinstance(sel, slice):
                picks.append(range(n)[sel])
            else:
                at = range(n)[int(sel)]             # IndexError when out of range, like numpy
                picks.append(range(at, at + 1))
        zs, ys, xs = picks
        out = np.zeros((len(zs), len(ys), len(xs)), self.dtype)     # the fill: 0 beyond a file's height and width
        i = 0
        while i < len(zs) and len(ys) and len(xs):
            k = bisect.bisect_right(self._starts, zs[i]) - 1        # the file plane zs[i] lies in
            depth, height, width = self._shapes[k]
            first = self._starts[k]
            j = i + 1
            while j < len(zs) and first <= zs[j] < first + depth:
                j += 1
            (ya, yb), (xa, xb) = _inside(ys, height), _inside(xs, width)
            if yb > ya and xb > xa:
                run = zs[i:j]
                index, order = zip(*(_forward(r) for r in (
                    range(run.start - first, run.stop - first, run.step), ys[ya:yb], xs[xa:xb])))
                ds, view = self._dataset(k)
                with _raising(view):
                    block = np.asarray(ds[index])   # h5py reads the hyperslab: only the chunks under it are decoded
                out[i:j, ya:yb, xa:xb] = self._as(block[order], k)
            i = j
        return out[tuple(slice(None) if isinstance(region.get(a, slice(None)), slice) else 0 for a in self.axes)]


def _as_unsigned(dtype: np.dtype, url: str, key: str) -> np.dtype:
    """The unsigned type of the width of `dtype`, a signed integer type; any other is refused."""
    if dtype.kind != "i":
        raise ValueError(f"{url}: params.unsigned names this file and its dataset {key!r} is {dtype}: `unsigned` "
                         "presents a dataset declared as a signed integer (int8, int16, int32, int64) as the "
                         "unsigned type of the same width; take the file out of params.unsigned")
    return np.dtype(f"u{dtype.itemsize}")


def _unsigned(value: object, urls: list[str]) -> frozenset[int]:
    """params.unsigned as the files it names: each entry is a file of the array, by its zip member path (what
    follows `::` in its url) or by its whole url. An entry that names no file is refused with the files there are."""
    if value is None:
        return frozenset()
    entries = [value] if isinstance(value, str) else value
    if not isinstance(entries, (list, tuple)) or not all(isinstance(e, str) and e for e in entries):
        raise ValueError(f"params.unsigned {value!r} is not a list of file names: it takes the zip member paths "
                         "(or whole urls) of the files whose signed integers are read as unsigned, e.g. "
                         "[vesicles/train/single_axis_tem/tomogram-000.h5]")
    at: dict[str, int] = {}
    for i, url in enumerate(urls):
        at[url] = i
        member = _split(url)[1]
        if member is not None:
            at[member] = i
    unknown = [e for e in entries if e not in at]
    if unknown:
        names = [_split(url)[1] or url for url in urls]
        more = f", ... ({len(names)} in all)" if len(names) > LISTED else ""
        raise ValueError(f"params.unsigned names {len(unknown)} of {len(entries)} files that are not among this "
                         f"array's, the first {unknown[0]!r}: an entry is a file's whole member path as the zip "
                         f"lists it, without a pattern. The array's files: {', '.join(names[:LISTED])}{more}")
    return frozenset(at[e] for e in entries)


def _dtype(value: object) -> np.dtype | None:
    if value is None:
        return None
    try:
        dtype = np.dtype(value) if isinstance(value, str) else None
    except TypeError:
        dtype = None
    if dtype is None or dtype.kind not in "biuf":
        raise ValueError(f"params.dtype {value!r} is not a numpy type of numbers: it takes a name such as int8, "
                         "uint8, int16, uint16, int32, uint32, float32")
    return dtype.newbyteorder("=")


def _common(dtypes: list[np.dtype], key: str) -> np.dtype:
    """The one dtype that holds every file's values unchanged: the files' own where they agree, else numpy's
    promotion of them (int8 and int16 -> int16, uint8 and int8 -> int16). Integer files that only a float would
    hold together are refused."""
    counts = Counter(str(d) for d in dtypes)
    common = np.result_type(*{d for d in dtypes})
    if common.kind == "f" and any(d.kind != "f" for d in dtypes) or common.kind not in "biuf":
        raise ValueError(f"the files' {key!r} have dtypes that no integer type holds together: "
                         f"{', '.join(f'{n} files {d}' for d, n in sorted(counts.items())[:LISTED])}; set "
                         "params.dtype (a read then fails where a file's values do not fit it), or bind the files "
                         "of each type in arrays of their own")
    return common


def open_array(src: Source, io: IO) -> Array:
    key, layout_key = src.params.get("key"), src.params.get("layout_key")
    dtype = _dtype(src.params.get("dtype"))
    urls = _files(src, io)
    unsigned = _unsigned(src.params.get("unsigned"), urls)
    for name, value in (("key", key), ("layout_key", layout_key)):
        if not (isinstance(value, str) and value.strip("/")) and not (name == "layout_key" and value is None):
            raise _refuse(io, urls[0], f"params.{name} is needed as the HDF5 path of a dataset (got {value!r})")
    laid_by = layout_key or key
    layout = _layout(io, urls, laid_by)
    shapes = [shape for shape, _ in layout]
    if laid_by != key:
        # the first file whole: `key` is there, on the layout's grid, and says what dtype it is
        h, view = _opened(io, urls[0])
        with _raising(view):
            why = _unfit(h, key)
            if why is None and _stated(h[key])[0] != shapes[0]:
                why = (f"dataset {key!r} is {list(_stated(h[key])[0])} and params.layout_key {layout_key!r} is "
                       f"{list(shapes[0])}: the two are not one grid, so {layout_key!r} cannot lay out {key!r}")
            if why is None and dtype is None:
                why = (f"params.dtype is needed with params.layout_key: dataset {key!r} is {_stated(h[key])[1]} in "
                       f"this file, the first of {len(urls)}, and the other files' headers are not read at open. "
                       "Give the type that holds every file's values; a file whose values do not fit it fails "
                       "when it is read")
            if why is not None:
                raise ValueError(f"{urls[0]}: {why}; {_offers(h)}")
    else:
        # every file's dtype is known here: a file that `unsigned` names is one of a signed integer type
        presented = [_as_unsigned(d, urls[k], key) if k in unsigned else d for k, (_, d) in enumerate(layout)]
        if dtype is None:
            dtype = _common(presented, key)
    return _Run(io, urls, key, laid_by, shapes, dtype, unsigned)
