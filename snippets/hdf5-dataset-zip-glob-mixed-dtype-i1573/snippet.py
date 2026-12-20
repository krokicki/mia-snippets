"""One 2-D dataset (chosen by `key`) of each HDF5 file, from zip members or directory files chosen by glob (or
listed one by one), stacked along z: one file per z plane, in sorted name order. The files may store the dataset
under different numeric dtypes; the array has one.

It is for sets that keep one image per HDF5 file and several datasets in each (a raw image and its masks): the
raw and every label are bound with the same urls and their own `key`, so plane k of each comes from the same
file. Such a set may store a dataset as uint16 in one file and float32 in the next. The array's dtype is
`params.dtype`, or the first file's where the binding names none, and every file's values are presented in it
without loss: a file whose stored type the array's dtype holds whole is converted, and one it does not is
checked on every read, value by value, and refused where a value read would change.

The files are read with h5py: through `io.open` and h5py's file-object driver where the file can be read by
range (a stored member, a plain url), staged whole with `io.fetch` where it cannot (a deflated member, a server
without Range). `open_array` opens the first file only; `read` opens the files of the planes it is asked for and
reads the region asked for, so h5py decodes only the chunks it covers.
"""
from pathlib import Path
from typing import BinaryIO

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

LISTED = 40         # datasets, or folders of a container, named in an error
# the dtypes an array is presented in and a file may store, narrowest first: the first of them that holds every
# value of the dtypes met is what an error advises
DTYPES = ("bool", "uint8", "int8", "uint16", "int16", "uint32", "int32", "uint64", "int64",
          "float16", "float32", "float64")


def _holds(target: np.dtype, stored: np.dtype) -> bool:
    """Whether every value a `stored` can have is a value of `target`, by the two types alone. (numpy's 'safe'
    casting is not this: it lets int64 into float64, which has 53 digits.)"""
    if stored == target or stored.kind == "b":
        return True
    if target.kind == "b":
        return False
    if target.kind in "iu":
        if stored.kind == "f":
            return False
        return np.iinfo(target).min <= np.iinfo(stored).min and np.iinfo(stored).max <= np.iinfo(target).max
    if stored.kind == "f":
        return stored.itemsize <= target.itemsize
    exact = 2 ** (np.finfo(target).nmant + 1)       # every whole number up to here is a value of the float
    return -exact <= np.iinfo(stored).min and np.iinfo(stored).max <= exact


def _lost(block: np.ndarray, target: np.dtype) -> str | None:
    """A value of `block` that `target` does not hold exactly, as text for an error; None when it holds them
    all. For a `block` that is not empty and of a type `target` does not hold whole."""
    stored = block.dtype
    if stored.kind in "iu" and target.kind in "iu":
        low, high = int(block.min()), int(block.max())      # compared as Python integers: no overflow
        if low < np.iinfo(target).min:
            return str(low)
        return str(high) if high > np.iinfo(target).max else None
    if stored.kind in "iu" and target.kind == "f":
        exact = 2 ** (np.finfo(target).nmant + 1)
        if -exact <= int(block.min()) and int(block.max()) <= exact:
            return None
        for value in np.unique(block).tolist():     # a larger whole number is a value of the float or it is not
            if abs(value) > exact:
                try:
                    with np.errstate(all="ignore"):
                        same = int(target.type(value)) == value
                except OverflowError:               # past the float's largest value
                    same = False
                if not same:
                    return str(value)
        return None
    if target.kind == "b":
        bad = (block != 0) & (block != 1)
    elif target.kind in "iu":                       # floats as integers: whole, finite and in range
        info, values = np.iinfo(target), block.astype(np.float64)
        with np.errstate(invalid="ignore"):
            bad = ~(np.isfinite(values) & (values == np.trunc(values))
                    & (values >= float(info.min)) & (values < float(info.max + 1)))
    else:                                           # a float as a narrower float: there and back is the same
        with np.errstate(all="ignore"):
            bad = (block.astype(target).astype(stored) != block) & ~np.isnan(block)
    return repr(block[bad].flat[0].item()) if bad.any() else None


def _tail(url: str) -> str:
    """A file's name for a list in an error: the zip member, or the last part of the path."""
    return url.rpartition("::")[2] if "::" in url else url.rstrip("/").rpartition("/")[2]


def _offers(f: h5py.File) -> str:
    """What a binding can name as `key`: every array of numbers in the file, with its dtype and shape."""
    rows: list[str] = []

    def visit(name: str, obj: h5py.Group | h5py.Dataset) -> None:
        if not isinstance(obj, h5py.Dataset) or name.startswith("#refs#"):   # '#refs#': MATLAB's cells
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


def _hdf5(file: BinaryIO | Path, url: str) -> h5py.File:
    """The file opened by h5py; one it refuses (not HDF5, or cut short) is reported with its url."""
    try:
        return h5py.File(file, "r", locking=False) if isinstance(file, Path) else h5py.File(file, "r")
    except OSError as e:
        raise OSError(f"{url} is not an HDF5 file that h5py can open: {e}") from e


class _File:
    """One HDF5 file and its dataset `key`, checked to be one this snippet reads: numbers, 2-D, not empty."""

    def __init__(self, io: IO, url: str, key: str | None) -> None:
        self.url = url
        self._fh: BinaryIO | None = None
        self._f: h5py.File | None = None
        try:
            try:
                self._fh = io.open(url)
                self._f, self.staged = _hdf5(self._fh, url), False
            except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
                self._f, self.staged = _hdf5(io.fetch(url), url), True
            self.ds: h5py.Dataset = self._dataset(self._f, key)
        except Exception:
            self.close()
            raise
        self.plane: tuple[int, int] = (int(self.ds.shape[0]), int(self.ds.shape[1]))
        self.dtype: np.dtype = np.dtype(self.ds.dtype.newbyteorder("=").name)   # as stored, native byte order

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
        if ds.dtype.newbyteorder("=").name not in DTYPES:
            raise ValueError(f"{url}: dataset {key!r} is {ds.dtype}, which this snippet does not read: it reads "
                             f"{', '.join(DTYPES)}; {_offers(f)}")
        if "MATLAB_class" in ds.attrs:
            raise ValueError(f"{url}: dataset {key!r} ({ds.dtype} {list(ds.shape)}) is a MATLAB variable (a v7.3 "
                             "MAT-file), whose dimensions are stored in reverse; this snippet takes a dataset's "
                             "first dimension as y and does not read those")
        if ds.ndim != 2 or 0 in ds.shape:
            raise ValueError(f"{url}: dataset {key!r} is {ds.dtype} {list(ds.shape)}; this snippet reads a 2-D "
                             f"(y, x) dataset that is not empty, one file per z plane; {_offers(f)}")
        return ds

    def read(self, y: int | slice, x: int | slice) -> np.ndarray:
        """The dataset at [y, x] as numpy would index it, in the dtype the file stores. h5py takes slices with
        a positive step only, so a reversed one is read forwards and turned round."""
        index: list[int | slice] = []
        undo: list[slice] = []
        for sel, n in zip((y, x), self.plane):
            if not isinstance(sel, slice):
                index.append(range(n)[sel])         # IndexError when out of range, like numpy
                continue
            r = range(n)[sel]
            if len(r) == 0:
                index.append(slice(0, 0))
                undo.append(slice(None))
            elif r.step > 0:
                index.append(slice(r[0], r[-1] + 1, r.step))
                undo.append(slice(None))
            else:
                index.append(slice(r[-1], r[0] + 1, -r.step))
                undo.append(slice(None, None, -1))
        block = np.asarray(self.ds[tuple(index)])
        return np.array(block[tuple(undo)], dtype=self.dtype, order="C")

    def close(self) -> None:
        for handle in (self._f, self._fh):
            try:
                if handle is not None:
                    handle.close()
            except Exception:
                pass


class _Planes:
    """One file per z plane, every plane in the array's one dtype. The last file opened is kept open, so the
    patches of one plane open it once."""
    voxel_size_nm = None        # nothing is taken from attributes: see the README

    def __init__(self, io: IO, urls: list[str], key: str | None, dtype: str | None) -> None:
        self._io, self._urls, self._key = io, urls, key
        first = _File(io, urls[0], key)
        if dtype is not None and (not isinstance(dtype, str) or dtype not in DTYPES):
            first.close()
            raise ValueError(f"params.dtype {dtype!r} is not a dtype this snippet presents an array in: it is one "
                             f"of {', '.join(DTYPES)}, or left out for the first file's, which stores dataset "
                             f"{key!r} as {first.dtype} ({urls[0]})")
        self._last: tuple[int, _File] = (0, first)
        self._plane = first.plane
        self.dtype: np.dtype = first.dtype if dtype is None else np.dtype(dtype)
        self._chosen = "the first file's" if dtype is None else "params.dtype"
        self._met: dict[str, str] = {first.dtype.name: _tail(urls[0])}      # stored dtype -> the first file with it
        self._opened: set[int] = {0}
        self.axes: str = ("z" if len(urls) > 1 else "") + "yx"
        self.shape: tuple[int, ...] = ((len(urls),) if len(urls) > 1 else ()) + first.plane
        # a staged file (a deflated member) costs the file, which is the plane, whatever is read of it; so does
        # a dataset stored in one piece. A chunked dataset read by range costs the chunks the region covers
        self.access: str = "plane" if first.staged or first.ds.chunks is None else "chunk"

    def __del__(self) -> None:      # the harness never closes arrays; the open file goes with the array
        try:
            self._last[1].close()
        except Exception:
            pass

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if "z" not in self.axes:
            return self._read(0, y, x)
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._read(range(len(self._urls))[z], y, x)      # IndexError when out of range, like numpy
        planes = [self._read(k, y, x) for k in range(len(self._urls))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self._plane)[y, x].shape), self.dtype)
        return np.stack(planes)

    def _read(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """The region of file k in the array's dtype, every value as the file stores it, or the read refused."""
        f = self._file(k)
        block = f.read(y, x)
        if f.dtype == self.dtype:
            return block
        if block.size and not _holds(self.dtype, f.dtype):      # the types do not say: the values read decide
            lost = _lost(block, self.dtype)
            if lost is not None:
                raise ValueError(f"{f.url}: dataset {self._key!r} is stored as {f.dtype} here and the region read "
                                 f"holds a value ({lost}) that the array's dtype {self.dtype} ({self._chosen}) "
                                 f"does not hold without loss; {self._advice()}")
        with np.errstate(all="ignore"):
            return block.astype(self.dtype)

    def _advice(self) -> str:
        """The dtypes the files opened so far store, and the dtype to bind for them."""
        met = ", ".join(f"{name} (first in {where})" for name, where in self._met.items())
        stored = [np.dtype(name) for name in self._met]
        fits = next((name for name in DTYPES if all(_holds(np.dtype(name), d) for d in stored)), None)
        advice = (f"{fits} holds every value of those types: set params.dtype to it" if fits else
                  "no dtype holds every value of all those types; a params.dtype that holds the values the files "
                  "do have reads them, as every read is checked")
        return (f"the files opened so far ({len(self._opened)} of {len(self._urls)}) store it as: {met}; {advice}. "
                "Files not opened yet may store others")

    def _file(self, k: int) -> _File:
        """File k, open, its dataset's shape checked against the first file's and its dtype noted."""
        if self._last[0] == k:
            return self._last[1]
        f = _File(self._io, self._urls[k], self._key)
        if f.plane != self._plane:
            holds = f"{f.dtype} {list(f.plane)}"
            f.close()
            raise ValueError(f"{f.url}: dataset {self._key!r} is {holds} (y, x), but the planes of the array are "
                             f"{list(self._plane)}, as the first file {self._urls[0]} is; an array has one "
                             "shape, so bind files that differ as arrays of their own (urls that leave them out, "
                             "or one url per file)")
        self._met.setdefault(f.dtype.name, _tail(f.url))
        self._opened.add(k)
        self._last[1].close()
        self._last = (k, f)
        return f


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or glob, or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _folders(names: list[str]) -> str:
    """What a zip or a directory offers a glob, for an error: its files as `<folder>/*.<extension>` patterns with
    their counts."""
    counts: dict[str, int] = {}
    for n in names:
        if not n.endswith("/"):
            folder, _, base = n.rpartition("/")
            pattern = (folder + "/" if folder else "") + ("*." + base.rpartition(".")[2] if "." in base else "*")
            counts[pattern] = counts.get(pattern, 0) + 1
    shown = [f"{p} ({c})" for p, c in sorted(counts.items())]
    more = f", ... ({len(shown) - LISTED} more)" if len(shown) > LISTED else ""
    return ", ".join(shown[:LISTED]) + more or "no file"


def _expand(url: str, io: IO) -> list[str]:
    """The files a url stands for (`io.expand`: a glob's matches sorted by name, any other url itself); a glob
    that matches nothing says what its zip or directory holds."""
    try:
        return io.expand(url)
    except ValueError as e:
        container, member = _split(url)
        if member is None:
            raise
        raise ValueError(f"{e}; it holds: {_folders(io.list(container))}") from e


def open_array(src: Source, io: IO) -> Array:
    if not src.urls:
        raise ValueError("the binding names no file")
    urls = [u for url in src.urls for u in _expand(url, io)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return _Planes(io, urls, src.params.get("key"), src.params.get("dtype"))
