"""One 2-D dataset (chosen by `key`) of each HDF5 file of an HTTP directory glob (or of files listed one by one),
one file per z plane in sorted name order, presented as a window of the stored plane.

It is for label planes that were written larger than the raw planes they belong to: a segmentation computed on
the raw's grid and stored padded to a multiple of its tile size (here 17408 x 15360, 34 x 512 by 30 x 512, for
raw planes of 16449 x 15303). `shape` is the window's (height, width), the raw's yx grid, and `origin` is the
stored (row, column) of its first pixel; a region asked of the array is a region of the window, and h5py decodes
only the chunks it covers. Without `shape` the planes are presented as stored.

The files are read with h5py through `io.open` and h5py's file-object driver, by range; a file that cannot be
read by range is staged whole with `io.fetch`. `open_array` opens the first file only; `read` opens the files of
the planes it is asked for and checks each against the first. It is written for a host that drops connections
and answers 502 over a pass of thousands of files: the listing, and the opening and reading of each file, are
tried again when they fail in transit, and an error that stays names its url.
"""
import re
import time
from pathlib import Path
from typing import BinaryIO, Callable, TypeVar

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

LISTED = 40                         # datasets, or folders of a directory, named in an error
COUNTER = re.compile(r"\d+(?=\D*$)")  # the last digit run of a file name without its extension (0412 of a_0412.h5)
WAITS = (2, 4, 8, 16, 32, 64, 64)   # seconds before each further try of a step that failed in transit
T = TypeVar("T")


class TransitFailure(RuntimeError):
    """A step that still failed in transit after its last try; the message names the url and the last error."""


def _transient(e: BaseException) -> bool:
    """A failure worth asking again for: the HTTP client's transport errors (timeouts, a connection dropped or
    cut inside a body, a proxy that answers 502 for the host), 5xx/429/408 answers, and the plain OSError `io`
    raises for a body of the wrong length. Told by class name, since a snippet may not import the client."""
    names = {c.__name__ for c in type(e).__mro__}
    status = getattr(getattr(e, "response", None), "status_code", None)
    if "TransportError" in names or "ProxyError" in names:
        return True
    if "HTTPStatusError" in names:
        return isinstance(status, int) and (status >= 500 or status in (408, 429))
    return type(e) is OSError and e.errno is None       # not FileNotFoundError and the like: those are final


class _Handle:
    """`io`'s range-backed file as h5py's file-object driver uses it. h5py reports a read that raised as an
    HDF5 error of its own, so the error `io` raised is kept here until the h5py call it failed in has returned,
    when `take` hands it to the retry."""

    def __init__(self, fh: BinaryIO) -> None:
        self._fh = fh
        self.error: Exception | None = None

    def seek(self, offset: int, whence: int = 0) -> int:
        return self._fh.seek(offset, whence)

    def tell(self) -> int:
        return self._fh.tell()

    def read(self, n: int = -1) -> bytes:
        try:
            return self._fh.read(n)
        except Exception as e:
            self.error = e
            raise

    def readinto(self, b: bytearray | memoryview) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)

    def take(self) -> Exception | None:
        """The error kept, which is kept no longer."""
        error, self.error = self.error, None
        return error

    def close(self) -> None:
        self._fh.close()


class _Refused(Exception):
    """An error raised while h5py had a file open: `cause` is what was raised, `transit` what `io` raised under
    it in a read (None when the bytes came, and the file, the key or the index is at fault)."""

    def __init__(self, cause: Exception, transit: Exception | None) -> None:
        super().__init__(str(cause))
        self.cause, self.transit = cause, transit


def _bare(error: BaseException | None) -> None:
    """Drop the traceback of an error that is kept for a later try, and of the errors it was raised from or in
    the handling of: a traceback keeps every frame it passed through alive, with what the frames hold."""
    errors, seen = [error], set()
    while errors:
        error = errors.pop()
        if error is not None and id(error) not in seen:
            seen.add(id(error))
            error.__traceback__ = None
            errors += [error.__cause__, error.__context__]


def _refused(e: Exception, handle: _Handle | None) -> _Refused:
    """The `_Refused` for `e`, raised while h5py had `handle`'s file open (or the staged file, no handle).

    The errors are kept without their tracebacks, and the handle gives up the one it kept. A traceback through
    h5py's open holds h5py's frames, and they the file's access property list, which holds the handle by a
    reference the garbage collector cannot see: kept on the handle, the error of a read that failed inside an
    open was never freed, and HDF5 (2.2, h5py 3.16) ends the process with a segmentation fault when the
    interpreter exits with such a list alive - after a job that had read everything it was asked for."""
    kept = handle.take() if handle is not None else None
    transit = e if isinstance(e, NeedsFetch) else kept
    _bare(e)
    _bare(transit)
    return _Refused(e, transit)


def _retry(step: Callable[[], T], url: str) -> T:
    """`step()`, tried again after each of WAITS while it fails in transit; any other error is raised at once.
    What still fails names `url`."""
    started = time.monotonic()
    for attempt in range(len(WAITS) + 1):
        try:
            return step()
        except _Refused as r:
            cause, transit = r.cause, r.transit
        except Exception as e_:     # raised by io itself; BudgetExceeded, HostNotAllowed, a 404: not transient
            if not _transient(e_):
                raise
            _bare(e_)               # kept over the next try: with its traceback it would keep this frame, and
            cause = transit = e_    # the frame the step and the array, past the array's last use
        # raised from here and not inside the clause, where the error would keep the _Refused that keeps it
        if transit is None:                 # the bytes came: the file, the key or the index is at fault
            raise cause
        if not _transient(transit):         # BudgetExceeded, HostNotAllowed, a 404: as io raised it
            raise transit
        e: Exception = transit
        if attempt == len(WAITS):
            raise TransitFailure(f"{url}: {type(e).__name__}: {e} (still failing on try {attempt + 1}, "
                                 f"{time.monotonic() - started:.0f} s after the first)") from e
        time.sleep(WAITS[attempt])
    raise AssertionError("unreachable")


def _offers(f: h5py.File) -> str:
    """What a binding can name as `key`: every array of numbers in the file, with its dtype and shape."""
    rows: list[str] = []

    def visit(name: str, obj: h5py.Group | h5py.Dataset) -> None:
        if not isinstance(obj, h5py.Dataset):
            return
        try:
            numbers = obj.dtype.kind in "biuf"
        except (TypeError, ValueError):     # a type h5py has no numpy dtype for
            return
        if numbers:
            rows.append(f"{name} ({obj.dtype} {list(obj.shape)})")

    f.visititems(visit)
    more = f" and {len(rows) - LISTED} more" if len(rows) > LISTED else ""
    return f"the file's datasets of numbers (dtype, shape): {', '.join(rows[:LISTED]) or 'none'}{more}"


class _File:
    """One HDF5 file and its dataset `key`, checked to be one this snippet reads: numbers, 2-D, not empty."""

    def __init__(self, io: IO, url: str, key: str | None, whole: bool) -> None:
        self.url, self.staged = url, whole
        self._handle: _Handle | None = None
        self._f: h5py.File | None = None
        local: Path | None = io.fetch(url) if whole else None
        if local is None:
            self._handle = _Handle(io.open(url))        # NeedsFetch where io knows at once that ranges won't do
        try:
            try:
                self._f = h5py.File(self._handle, "r") if local is None else h5py.File(local, "r", locking=False)
            except OSError as e:
                raise OSError(f"{url} is not an HDF5 file that h5py can open: {e}") from e
            self.ds: h5py.Dataset = self._dataset(self._f, key)
        except Exception as e:
            self.close()
            raise _refused(e, self._handle) from None
        self._forget()
        self.stored: tuple[int, int] = (int(self.ds.shape[0]), int(self.ds.shape[1]))
        self.dtype: np.dtype = np.dtype(self.ds.dtype).newbyteorder("=")    # big-endian values come out native
        self.chunks: tuple[int, ...] | None = self.ds.chunks

    def _dataset(self, f: h5py.File, key: str | None) -> h5py.Dataset:
        url = self.url
        if not isinstance(key, str) or not key:
            raise ValueError(f"params.key is required: the HDF5 path of the dataset to read from every file, got "
                             f"{key!r}. In {url}: {_offers(f)}")
        ds = f.get(key)
        if not isinstance(ds, h5py.Dataset):
            what = "is a group, not a dataset" if isinstance(ds, h5py.Group) else "is not in the file"
            raise KeyError(f"{url}: params.key {key!r} {what}; {_offers(f)}")
        try:
            kind = ds.dtype.kind
        except (TypeError, ValueError) as e:
            raise ValueError(f"{url}: dataset {key!r} has a type h5py does not read ({e}); {_offers(f)}") from None
        if kind not in "biuf":
            raise ValueError(f"{url}: dataset {key!r} is {ds.dtype} (text, references or a compound), not an array "
                             f"of numbers; {_offers(f)}")
        if "MATLAB_class" in ds.attrs:
            raise ValueError(f"{url}: dataset {key!r} ({ds.dtype} {list(ds.shape)}) is a MATLAB variable (a v7.3 "
                             "MAT-file), whose dimensions are stored in reverse; this snippet takes a dataset's "
                             "first dimension as y and does not read those")
        if ds.ndim != 2 or 0 in ds.shape:
            raise ValueError(f"{url}: dataset {key!r} is {ds.dtype} {list(ds.shape)}; this snippet reads a 2-D "
                             f"(y, x) dataset that is not empty, one file per z plane; {_offers(f)}")
        return ds

    def read(self, index: tuple[int | slice, int | slice]) -> np.ndarray:
        """The stored dataset at `index` (ints and slices of a positive step), as h5py reads it: the chunks the
        index covers and no others."""
        try:
            block = np.asarray(self.ds[index])
        except Exception as e:
            raise _refused(e, self._handle) from None
        self._forget()
        return block

    def _forget(self) -> None:
        """After an h5py call that returned: an error of a read that h5py went on from is not kept either."""
        if self._handle is not None:
            self._handle.take()

    def close(self) -> None:
        for handle in (self._f, self._handle):
            try:
                if handle is not None:
                    handle.close()
            except Exception:
                pass
        self._f = None


def _pair(value: object, name: str, least: int, what: str, stored: tuple[int, int], url: str) -> tuple[int, int]:
    """params.shape or params.origin as two integers of at least `least`."""
    ok = (isinstance(value, (list, tuple)) and len(value) == 2
          and all(isinstance(v, int) and not isinstance(v, bool) and v >= least for v in value))
    if not ok:
        raise ValueError(f"params.{name} must be {what}, got {value!r}; the stored planes are "
                         f"{list(stored)} (y, x) in {url}")
    return int(value[0]), int(value[1])


def _window(shape: object, origin: object, stored: tuple[int, int], url: str) -> tuple[tuple[int, int], tuple[int, int]]:
    """((height, width), (first row, first column)) of the window the planes are presented as, checked to lie
    inside the stored plane."""
    if shape is None:
        if origin is not None:
            raise ValueError(f"params.origin {origin!r} is given without params.shape: a window is stated by both, "
                             "shape [height, width] (the raw's y and x sizes) and origin [first row, first column]; "
                             f"the stored planes are {list(stored)} (y, x) in {url}")
        return stored, (0, 0)
    size = _pair(shape, "shape", 1, "[height, width] of the window, two integers of at least 1", stored, url)
    if size == stored and origin is None:
        return stored, (0, 0)
    fits = "; ".join(f"{a}: {s - n} more than the window, origin 0 to {s - n}" if s >= n
                     else f"{a}: the window's {n} is more than the stored {s}, which no origin fits"
                     for a, s, n in zip("yx", stored, size))
    if origin is None:
        raise ValueError(f"params.origin is required: params.shape {list(size)} is not the stored plane's "
                         f"{list(stored)} (y, x) in {url}, and the file does not say where in it the window lies "
                         f"({fits}). State origin [first row, first column]: [0, 0] where the planes were padded "
                         "after their data, which is established from the data (the README says how), not assumed")
    first = _pair(origin, "origin", 0, "[first row, first column] of the window in the stored plane, two integers "
                  "of at least 0", stored, url)
    if any(o + n > s for o, n, s in zip(first, size, stored)):
        raise ValueError(f"the window params.shape {list(size)} at params.origin {list(first)} does not fit the "
                         f"stored plane {list(stored)} (y, x) in {url} ({fits}); a window is cut out of the stored "
                         "plane and never padded")
    return size, first


class _Planes:
    """One file per z plane. The last file opened is kept open, so the patches of one plane open it once."""
    voxel_size_nm = None        # nothing is taken from attributes: see the README

    def __init__(self, io: IO, urls: list[str], key: str | None, shape: object, origin: object) -> None:
        self._io, self._urls, self._key = io, urls, key
        self._whole = False         # set once the host turns out not to serve ranges: files are then staged whole
        first = _retry(lambda: self._open(0), urls[0])
        self._last: tuple[int, _File] | None = (0, first)
        try:
            self._size, self._origin = _window(shape, origin, first.stored, urls[0])
        except Exception:
            first.close()
            raise
        self._stored, self.dtype = first.stored, first.dtype
        self.axes: str = ("z" if len(urls) > 1 else "") + "yx"
        self.shape: tuple[int, ...] = ((len(urls),) if len(urls) > 1 else ()) + self._size
        # a staged file costs the file, which is the plane, whatever is read of it; so does a dataset stored in
        # one piece. A chunked dataset read by range costs the chunks the region covers
        self.access: str = "plane" if first.staged or first.chunks is None else "chunk"

    def __del__(self) -> None:      # the harness never closes arrays; the open file goes with the array
        try:
            if self._last is not None:
                self._last[1].close()
        except Exception:
            pass

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        index, undo = self._index(y, x)
        if "z" not in self.axes:
            return self._plane(0, index, undo)
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._urls))[z], index, undo)   # IndexError when out of range, like numpy
        planes = [self._plane(k, index, undo) for k in range(len(self._urls))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self._size)[y, x].shape), self.dtype)
        return np.stack(planes)

    def _index(self, y: int | slice, x: int | slice) -> tuple[tuple[int | slice, int | slice], tuple[slice, ...]]:
        """(the stored dataset's index, what turns its block into the region) for [y, x] of the window, as numpy
        would index the window. h5py takes slices of a positive step only, so a reversed one is read forwards
        and turned round."""
        index: list[int | slice] = []
        undo: list[slice] = []
        for sel, n, first in zip((y, x), self._size, self._origin):
            if not isinstance(sel, slice):
                index.append(first + range(n)[sel])         # IndexError when out of range, like numpy
                continue
            r = range(n)[sel]
            if len(r) == 0:
                index.append(slice(first, first))
                undo.append(slice(None))
            elif r.step > 0:
                index.append(slice(first + r[0], first + r[-1] + 1, r.step))
                undo.append(slice(None))
            else:
                index.append(slice(first + r[-1], first + r[0] + 1, -r.step))
                undo.append(slice(None, None, -1))
        return (index[0], index[1]), tuple(undo)

    def _plane(self, k: int, index: tuple[int | slice, int | slice], undo: tuple[slice, ...]) -> np.ndarray:
        block = _retry(lambda: self._read(k, index), self._urls[k])
        return np.array(block[undo], dtype=self.dtype, order="C")

    def _read(self, k: int, index: tuple[int | slice, int | slice]) -> np.ndarray:
        """One try at plane k: its file opened (or still open) and the index read. A file a read failed on is
        closed, so the next try opens it afresh."""
        f = self._file(k)
        try:
            return f.read(index)
        except _Refused as r:
            f.close()
            self._last = None
            if isinstance(r.transit, NeedsFetch) and not self._whole:   # ranges refused only now: stage the file
                self._whole = True
                return self._read(k, index)
            raise

    def _open(self, k: int) -> _File:
        """File k opened by range, or staged whole where the host does not serve ranges (`io` says so with
        NeedsFetch, at `open` or at the first read h5py makes)."""
        if not self._whole:
            try:
                return _File(self._io, self._urls[k], self._key, False)
            except NeedsFetch:
                self._whole = True
            except _Refused as r:
                if not isinstance(r.transit, NeedsFetch):
                    raise
                self._whole = True
        return _File(self._io, self._urls[k], self._key, True)

    def _file(self, k: int) -> _File:
        """File k, open, its dataset checked against the first file's."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        f = self._open(k)
        if f.stored != self._stored or f.dtype != self.dtype:
            holds = f"{f.dtype} {list(f.stored)}"
            f.close()
            raise ValueError(f"{f.url}: dataset {self._key!r} is {holds} (y, x) as stored, but the first file "
                             f"{self._urls[0]} is {self.dtype} {list(self._stored)}; an array has one shape and "
                             "dtype and one window, so bind files that differ as arrays of their own (urls that "
                             "leave them out, or one url per file)")
        if self._last is not None:
            self._last[1].close()
        self._last = (k, f)
        return f


def _folders(names: list[str]) -> str:
    """What a directory offers a glob, for an error: its files as `*.<extension>` patterns with their counts,
    and its subdirectories."""
    counts: dict[str, int] = {}
    for n in names:
        if n.endswith("/"):
            pattern = n
        else:
            folder, _, base = n.rpartition("/")
            pattern = (folder + "/" if folder else "") + ("*." + base.rpartition(".")[2] if "." in base else "*")
        counts[pattern] = counts.get(pattern, 0) + 1
    shown = [p if p.endswith("/") else f"{p} ({c})" for p, c in sorted(counts.items())]
    more = f", ... ({len(shown) - LISTED} more)" if len(shown) > LISTED else ""
    return ", ".join(shown[:LISTED]) + more or "no file"


def _expand(url: str, io: IO) -> list[str]:
    """The files a url stands for (`io.expand`: a glob's matches sorted by name, any other url itself); a glob
    that matches nothing says what its directory holds."""
    try:
        return _retry(lambda: io.expand(url), url)
    except ValueError as e:
        path = url.find("/", url.find("://") + 3)
        i = url.find("::", path) if path >= 0 else -1       # where io splits: the first '::' of the url's path
        if i < 0:
            raise
        raise ValueError(f"{e}; it holds: {_folders(_retry(lambda: io.list(url[:i]), url[:i]))}") from e


def _gaps(urls: list[str]) -> str:
    """Where a listing that is not as long as `count` says may be short: the numbers missing from its names,
    when every name has one (the last digit run of the file name, its extension apart)."""
    stems = [u[u.rfind("/") + 1:].rpartition(".")[0] or u[u.rfind("/") + 1:] for u in urls]
    found = [COUNTER.search(stem) for stem in stems]
    if not urls or not all(found):
        return "the names are not a numbered series, so compare them with the listing"
    numbers = {int(m.group()) for m in found if m is not None}
    missing = sorted(set(range(min(numbers), max(numbers) + 1)) - numbers)
    if not missing:
        return f"the numbers in the names run from {min(numbers)} to {max(numbers)} without a gap"
    more = f" and {len(missing) - LISTED} more" if len(missing) > LISTED else ""
    return (f"the numbers in the names run from {min(numbers)} to {max(numbers)} without "
            f"{', '.join(map(str, missing[:LISTED]))}{more}")


def open_array(src: Source, io: IO) -> Array:
    if not src.urls:
        raise ValueError("the binding names no file")
    urls = [u for url in src.urls for u in _expand(url, io)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    count = src.params.get("count")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int)):
        raise ValueError(f"params.count must be an integer, got {count!r}")
    if count is not None and len(urls) != count:
        raise ValueError(f"the urls stand for {len(urls)} files ({urls[0]} ... {urls[-1]}), params.count says "
                         f"{count}; {_gaps(urls)}. A directory index that leaves out files which exist (this "
                         "host's does at times) is listed again by a new job; a plane left out would shift "
                         "every plane after it")
    return _Planes(io, urls, src.params.get("key"), src.params.get("shape"), src.params.get("origin"))
