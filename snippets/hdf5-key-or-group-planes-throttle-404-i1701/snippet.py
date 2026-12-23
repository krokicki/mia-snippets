"""One HDF5 dataset chosen by `key`, or the 2-D datasets of one group chosen by a pattern (`<group>/*`) as the
planes of a stack, from a plain URL whose host refuses requests for a while when it has been asked too many.

- `key: noisy/img_3` is one dataset, with the axes of its rank: 2-D `yx`, 3-D `zyx`, 4-D `czyx`.
- `key: clean/*` is every member of group `clean` whose name matches (fnmatch), sorted by name as text, each a
  2-D dataset and one z plane of a `zyx` array (`yx` when one matches).

Values and dtype are as stored; nothing is read as a voxel size.

The file is read with h5py through `io.open`, by range. Opening reads the links on the way to the key and one
dataset's header; a pattern reads the names of its group and the header of its first match, and a further
plane's dataset is opened, and checked against the first, when a read asks for that plane.

It is written for www.kaggle.com's download API, which answers 404 without Retry-After to every request for a
short while after about a hundred range requests in half a minute, and then serves again. `io` takes a 404 as
final, so every request the snippet makes (the first open of the url, and each read h5py makes of it) is tried
again after each of WAITS while it fails with a 404, 408, 429 or 5xx or in transit; the blocks a read already
has are kept by `io` and cost nothing in the next try. What still fails then is raised with the url. A key
that the file does not hold is not such a failure: it is raised at once, with what the file holds.
"""
import time
from fnmatch import fnmatchcase
from pathlib import Path
from typing import BinaryIO, Callable, TypeVar

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "hdf5-key-or-group-planes-throttle-404-i1701"
GLOB_CHARS = "*?["
AXES_BY_RANK = {2: "yx", 3: "zyx", 4: "czyx"}   # a dataset's axes, in the order it stores them
WAITS = (2, 4, 8, 16, 32, 64, 64)   # seconds before each further try of a request that failed in transit: 190 in all
PATIENCE = 600.0    # seconds after a request's first failure past which it is not tried again (io waits on a 5xx
#                     and a 429 itself, for minutes a try: those tries end here, a 404's tries by WAITS)
WAIT_STATUS = (404, 408, 429)       # besides 5xx: what a throttling host answers for a file that is there
SHOWN = 12          # names listed in an error before the list is cut
DESCRIBED = 8       # members of a group that an error describes one by one (each costs its header)
Sel = int | slice
T = TypeVar("T")


class StillFailing(RuntimeError):
    """A request that failed in transit on its last try as well; the message names the url and the last error."""


def _transient(e: BaseException) -> bool:
    """A failure worth asking again for. An HTTP answer of 404, 408, 429 or 5xx: the host this snippet is for
    answers 404 for a file it serves a minute later. The HTTP client's transport errors (a timeout, a connection
    dropped or cut inside a body, a proxy's refusal) and the plain OSError `io` raises for a body of the wrong
    length. Told by class name, since a snippet may not import the client. Not the byte cap, a host that is not
    allowed, or NeedsFetch."""
    names = {c.__name__ for c in type(e).__mro__}
    if "HTTPStatusError" in names:
        status = getattr(getattr(e, "response", None), "status_code", None)
        return isinstance(status, int) and (status >= 500 or status in WAIT_STATUS)
    if "TransportError" in names:
        return True
    return type(e) is OSError and e.errno is None       # not FileNotFoundError and the like: those are final


def _bare(error: BaseException | None) -> None:
    """Drop the traceback of an error that is kept, and of the errors it was raised from or while handling: a
    traceback keeps every frame it passed through alive, and with them the h5py file and the handle it reads."""
    errors, seen = [error], set()
    while errors:
        error = errors.pop()
        if error is not None and id(error) not in seen:
            seen.add(id(error))
            error.__traceback__ = None
            errors += [error.__cause__, error.__context__]


def _patient(step: Callable[[], T], url: str) -> T:
    """`step()`, tried again after each of WAITS while it fails in transit (`_transient`); any other error is
    raised at once. What still fails after the last wait, or PATIENCE seconds after the first failure, is raised
    as StillFailing, which names `url`."""
    started: float | None = None
    for attempt, wait in enumerate((*WAITS, None), start=1):
        try:
            return step()
        except Exception as e:
            if not _transient(e):
                raise
            now = time.monotonic()
            started = now if started is None else started
            if wait is None or now - started + wait > PATIENCE:
                status = getattr(getattr(e, "response", None), "status_code", None)
                answer = f"HTTP {status}" if isinstance(status, int) else f"{type(e).__name__}: {e}"
                raise StillFailing(
                    f"{url}: {answer} on try {attempt}, {now - started:.0f} s after the first failure. {NAME} "
                    f"asks again after {', '.join(map(str, WAITS))} s when a request fails with 404, 408, 429, "
                    "5xx or in transit, since this host answers 404 while it throttles; a file that answers so "
                    "for this long is not there, or the host refuses the job for longer than that") from e
        time.sleep(wait)
    raise AssertionError("unreachable")


class _Handle:
    """`io`'s range-backed file as h5py's file-object driver uses it, each read made with `_patient`.

    h5py reports a read that raised as an HDF5 error of its own (or goes on without the bytes), so the error a
    read ended with is kept here until the h5py call it failed in has returned, when `_File.do` takes it. It
    is handed on without its traceback, and never stays here: a traceback through h5py's open holds the file's
    access property list, which holds this handle by a reference the garbage collector cannot see, and HDF5
    (2.2, h5py 3.16) ends the process with a segmentation fault when the interpreter exits with such a list
    alive."""

    def __init__(self, fh: BinaryIO, url: str) -> None:
        self._fh, self._url = fh, url
        self.error: Exception | None = None

    def seek(self, offset: int, whence: int = 0) -> int:
        return self._fh.seek(offset, whence)

    def tell(self) -> int:
        return self._fh.tell()

    def _read_at(self, position: int, n: int) -> bytes:
        self._fh.seek(position)     # a try that failed part-way may have moved on
        return self._fh.read(n)

    def read(self, n: int = -1) -> bytes:
        position = self._fh.tell()
        try:
            return _patient(lambda: self._read_at(position, n), self._url)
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
        _bare(error)
        return error

    def close(self) -> None:
        self._fh.close()


def _hdf5(file: _Handle | Path, url: str) -> h5py.File:
    try:
        return h5py.File(file, "r", locking=False) if isinstance(file, Path) else h5py.File(file, "r")
    except OSError as e:
        raise OSError(f"{url} is not an HDF5 file that h5py can open: {e}") from None


class _File:
    """The HDF5 file at one url, open: by range through `io.open`, or staged whole with `io.fetch` where the
    host does not serve ranges (`io` says so with NeedsFetch, at `open` or at the first read h5py makes)."""

    def __init__(self, io: IO, url: str) -> None:
        self.url, self.staged = url, False
        self._handle: _Handle | None = None
        self.h5: h5py.File | None = None
        try:
            self._handle = _Handle(_patient(lambda: io.open(url), url), url)
            self.h5 = self.do(lambda: _hdf5(self._handle, url))
        except NeedsFetch:
            self.close()
            self._handle, self.staged = None, True
            path: Path = _patient(lambda: io.fetch(url), url)
            self.h5 = _hdf5(path, url)

    def do(self, call: Callable[[], T]) -> T:
        """`call()`, which uses h5py on this file. When a read of the file ended with an error inside it, that
        error is what is raised: the request that still failed, the byte cap, a host that is not allowed - not
        what h5py made of it, or what the caller concluded from an object h5py could then not find."""
        try:
            result = call()
        except Exception as e:
            kept = self._handle.take() if self._handle is not None else None
            _bare(e)
            if kept is not None:
                raise kept from None
            raise
        kept = self._handle.take() if self._handle is not None else None
        if kept is not None:
            raise kept
        return result

    def close(self) -> None:
        for handle in (self.h5, self._handle):
            try:
                if handle is not None:
                    handle.close()
            except Exception:
                pass
        self.h5 = None


def _cut(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f", ... (the last {names[-1]})" if len(names) > SHOWN else "")


def _describe(obj: object) -> str:
    """One member of a group, for an error: a dataset's dtype and shape, a group's size and names."""
    if isinstance(obj, h5py.Dataset):
        try:
            return f"{obj.dtype} {list(obj.shape)}"
        except (TypeError, ValueError):     # a type h5py has no numpy dtype for
            return f"a dataset of a type h5py does not read, {list(obj.shape)}"
    if isinstance(obj, h5py.Group):
        names = sorted(obj.keys())
        return f"a group of {len(names)}: {_cut(names)}" if names else "an empty group"
    return "a link that leads to no group or dataset"


def _offers(group: h5py.Group, path: str) -> str:
    """What a binding can name in `group`: its members by name (link names; text order, the order a pattern
    stacks them in). Each is described where there are few, else the first one alone, since a description costs
    the member's header, which lies beside its data."""
    where = f"group {path!r}" if path else "the file's root"
    names = sorted(group.keys())
    if not names:
        return f"{where} is empty"
    if len(names) <= DESCRIBED:
        return f"{where} holds: " + "; ".join(f"{n} ({_describe(group.get(n))})" for n in names)
    return (f"{where} holds {len(names)} members: {_cut(names)}; the first, {names[0]}, is "
            f"{_describe(group.get(names[0]))}")


def _node(h5: h5py.File, path: str, key: str, url: str) -> h5py.Group | h5py.Dataset:
    """The group or dataset at `path`; a KeyError that says what the last group reached holds otherwise."""
    node: h5py.Group | h5py.Dataset = h5
    walked = ""
    for part in [p for p in path.split("/") if p]:
        if isinstance(node, h5py.Dataset):
            raise KeyError(f"{url}: params.key {key!r}: {walked!r} is a dataset ({_describe(node)}), not a group "
                           f"that could hold {part!r}")
        below = node.get(part)
        if not isinstance(below, (h5py.Group, h5py.Dataset)):
            raise KeyError(f"{url}: params.key {key!r}: there is no {part!r} in "
                           f"{f'group {walked!r}' if walked else 'the root of the file'}; {_offers(node, walked)}")
        node, walked = below, f"{walked}/{part}".lstrip("/")
    return node


def _numbers(ds: h5py.Dataset, path: str, ranks: tuple[int, ...], key: str, url: str) -> np.dtype:
    """The native dtype of dataset `path`, checked to be one this snippet reads: numbers, of one of `ranks`, not
    empty, and not a MATLAB variable."""
    try:
        dtype = np.dtype(ds.dtype)
    except (TypeError, ValueError) as e:
        raise ValueError(f"{url}: params.key {key!r}: dataset {path!r} has a type h5py does not read ({e})") from None
    if dtype.kind not in "biuf":
        raise ValueError(f"{url}: params.key {key!r}: dataset {path!r} is {dtype} {list(ds.shape)} (text, "
                         "references or a compound), not an array of numbers")
    if ds.ndim not in ranks or 0 in ds.shape:
        takes = ("a pattern stacks 2-D (y, x) datasets that are not empty, one per z plane; a dataset of another "
                 "rank is named alone, one array per key" if ranks == (2,) else
                 "a key names a dataset of 2 (yx), 3 (zyx) or 4 (czyx) dimensions that is not empty")
        raise ValueError(f"{url}: params.key {key!r}: dataset {path!r} is {dtype} {list(ds.shape)}; {takes}")
    if "MATLAB_class" in ds.attrs:
        raise ValueError(f"{url}: params.key {key!r}: dataset {path!r} ({dtype} {list(ds.shape)}) is a MATLAB "
                         "variable (a v7.3 MAT-file), whose dimensions are stored in reverse; this snippet takes "
                         "a dataset's dimensions in the order zyx and does not read those "
                         "(hdf5-zip-member-signed-as-unsigned-i910 does)")
    return dtype.newbyteorder("=")


def _index(sel: Sel, n: int) -> tuple[Sel, slice | None]:
    """One axis selection as h5py takes it (a non-negative int, or a slice of a positive step), and for a slice
    what turns the rows read into the rows asked for: h5py reads a reversed slice forwards."""
    if not isinstance(sel, slice):
        return range(n)[sel], None          # IndexError when out of range, like numpy
    r = range(n)[sel]
    if len(r) == 0:
        return slice(0, 0), slice(None)
    if r.step > 0:
        return slice(r[0], r[-1] + 1, r.step), slice(None)
    return slice(r[-1], r[0] + 1, -r.step), slice(None, None, -1)


class _Array:
    """Common to both arrays: the open file, closed with the array, and what neither takes from the file."""
    voxel_size_nm = None        # no attribute is read as a voxel size: see the README

    def __init__(self, file: _File, key: str) -> None:
        self._file, self._key = file, key

    def _cost(self, first: h5py.Dataset) -> str:
        """What a read costs (`access`), from the dataset opened first."""
        # a staged file costs the file whatever is read of it. By range a chunked dataset costs the chunks a
        # region covers; one stored in one piece is read by the row, and reported as costing its plane
        return "file" if self._file.staged else ("chunk" if first.chunks else "plane")

    def __del__(self) -> None:      # the harness never closes arrays; the open file goes with the array
        try:
            self._file.close()
        except Exception:
            pass

    def _block(self, ds: h5py.Dataset, sels: list[Sel]) -> np.ndarray:
        """Dataset `ds` at one selection per dimension, as numpy would index it: h5py reads the chunks (or the
        rows) the selection covers and no others."""
        pairs = [_index(sel, int(n)) for sel, n in zip(sels, ds.shape)]
        block = self._file.do(lambda: np.asarray(ds[tuple(i for i, _ in pairs)]))
        return block[tuple(undo for _, undo in pairs if undo is not None)]


class _Dataset(_Array):
    """One dataset, its dimensions in the order it stores them."""

    def __init__(self, file: _File, key: str, ds: h5py.Dataset) -> None:
        super().__init__(file, key)
        self._ds = ds
        self.access: str = self._cost(ds)
        self.dtype: np.dtype = _numbers(ds, key.strip("/"), tuple(AXES_BY_RANK), key, file.url)
        self.axes: str = AXES_BY_RANK[ds.ndim]
        self.shape: tuple[int, ...] = tuple(int(n) for n in ds.shape)

    def read(self, region: dict[str, Sel]) -> np.ndarray:
        block = self._block(self._ds, [region.get(a, slice(None)) for a in self.axes])
        return np.array(block, dtype=self.dtype, order="C")


class _Planes(_Array):
    """The members of one group that a pattern matches, in the text order of their names, one z plane each."""

    def __init__(self, file: _File, key: str, group: h5py.Group, group_path: str, names: list[str]) -> None:
        super().__init__(file, key)
        self._group, self._group_path, self._names = group, group_path, names
        first = self._member(0, False)
        self.access: str = self._cost(first)
        self._last: tuple[int, h5py.Dataset] = (0, first)
        self.dtype: np.dtype = _numbers(first, self._path(0), (2,), key, file.url)
        self._plane: tuple[int, int] = (int(first.shape[0]), int(first.shape[1]))
        self.axes: str = "yx" if len(names) == 1 else "zyx"
        self.shape: tuple[int, ...] = self._plane if len(names) == 1 else (len(names), *self._plane)

    def _path(self, k: int) -> str:
        return f"{self._group_path}/{self._names[k]}".lstrip("/")

    def _member(self, k: int, alike: bool) -> h5py.Dataset:
        """Member k of the pattern, which must be a dataset; with `alike`, one of the first member's shape and
        dtype (every member after the first, opened when a read asks for its plane)."""
        file = self._file
        ds = self._group.get(self._names[k])
        if not isinstance(ds, h5py.Dataset):
            raise ValueError(f"{file.url}: params.key {self._key!r}: its match {self._path(k)!r} is {_describe(ds)}, not a "
                             "dataset; a pattern stacks the 2-D datasets of one group, so narrow it to those")
        if alike:
            dtype = _numbers(ds, self._path(k), (2,), self._key, file.url)
            if dtype != self.dtype or tuple(ds.shape) != self._plane:
                raise ValueError(
                    f"{file.url}: params.key {self._key!r} matches {len(self._names)} datasets, and "
                    f"{self._path(k)!r} is {dtype} {list(ds.shape)} where the first, {self._path(0)!r}, is "
                    f"{self.dtype} {list(self._plane)}: a stack has one plane shape and dtype. This snippet "
                    "opens the first match and checks each other one when its plane is read; narrow the pattern "
                    "to datasets that are alike (one array per kind), or bind a group of several kinds with "
                    "hdf5-image-points-krokicki-72, which reads every header at open and selects by shape and "
                    "dtype")
        return ds

    def _one(self, k: int, y: Sel, x: Sel) -> np.ndarray:
        if self._last[0] != k:      # the patches of one plane open its dataset once
            self._last = (k, self._file.do(lambda: self._member(k, True)))
        return self._block(self._last[1], [y, x])

    def read(self, region: dict[str, Sel]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        z = region.get("z", slice(None)) if "z" in self.axes else 0
        if not isinstance(z, slice):
            return np.array(self._one(range(len(self._names))[z], y, x), dtype=self.dtype, order="C")
        planes = [self._one(k, y, x) for k in range(len(self._names))[z]]
        if not planes:              # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.zeros((), bool), self._plane)[y, x].shape), self.dtype)
        return np.stack(planes).astype(self.dtype, copy=False)


def _array(file: _File, key: object) -> Array:
    h5, url = file.h5, file.url
    if not isinstance(key, str) or not key.strip("/"):
        raise ValueError(f"{url}: params.key is required, got {key!r}: the HDF5 path of one dataset "
                         "('noisy/img_1'), or a pattern over the members of one group ('clean/*') whose 2-D "
                         f"datasets are stacked as z planes; {_offers(h5, '')}")
    group_path, _, leaf = key.strip("/").rpartition("/")
    if any(ch in group_path for ch in GLOB_CHARS):
        raise ValueError(f"{url}: params.key {key!r}: only the last part of the path may be a pattern, as in "
                         f"'clean/*'; {_offers(h5, '')}")
    if not any(ch in leaf for ch in GLOB_CHARS):
        node = _node(h5, key, key, url)
        if isinstance(node, h5py.Group):
            raise KeyError(f"{url}: params.key {key!r} is a group, not a dataset: name one of its datasets "
                           f"('{key.strip('/')}/<name>', one array each), or all of them where they are 2-D "
                           f"('{key.strip('/')}/*', stacked as z planes in the text order of their names); "
                           f"{_offers(node, key.strip('/'))}")
        return _Dataset(file, key, node)
    group = _node(h5, group_path, key, url)
    if not isinstance(group, h5py.Group):
        raise KeyError(f"{url}: params.key {key!r}: {group_path!r} is a dataset ({_describe(group)}), not a "
                       "group whose members a pattern could match; name it as the key itself")
    names = sorted(n for n in group.keys() if fnmatchcase(n, leaf))
    if not names:
        raise KeyError(f"{url}: params.key {key!r}: no member of "
                       f"{f'group {group_path!r}' if group_path else 'the root of the file'} matches {leaf!r}; "
                       f"{_offers(group, group_path)}")
    return _Planes(file, key, group, group_path, names)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one HDF5 file, got {len(src.urls)} urls; bind each file's datasets as "
                         "arrays of their own")
    file = _File(io, src.urls[0])
    try:
        return file.do(lambda: _array(file, src.params.get("key")))
    except BaseException as e:
        file.close()
        _bare(e)            # with its traceback it would keep the frames that hold the file
        raise
