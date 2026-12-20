"""NumPy `.npy` images, one file per z plane, from zip members chosen by glob (or an HTTP directory glob, single
members, plain urls): 3-D files of (y, x, samples), an RGB picture as `np.save` writes it, read as `zcyx` with
the samples as c; 2-D files of (y, x) read as `zyx`. One snippet for a folder of pictures and the folders of
label maps that carry the same file names.

A file is what `np.save` writes: a short text header (shape, dtype, C or Fortran order) and then the values,
uncompressed. The header is parsed with `numpy.lib.format` and the values are taken from the file's bytes;
nothing is unpickled, and an object array is refused.

`open_array` expands the urls and reads the first file's header, nothing else. `read` reads the files of the
planes it is asked for and checks each against the first: a file of another shape raises, and so does one of
another dtype unless the binding states the array's (`dtype`), in which case its values are converted where
every one of them is held exactly and raise where one is not. `same_names_as` names the files of the array these
planes pair with, and open fails unless both sets have the same base names in the same order.
"""
from fnmatch import fnmatchcase
from io import BytesIO
from pathlib import Path
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NPY = b"\x93NUMPY"
MAX_HEADER = 10000          # bytes of header text; numpy's own limit for a header it parses
# format 3.0 has the layout of 2.0 (its header is UTF-8, for field names; a dtype with fields is refused below)
HEADERS = {(1, 0): np.lib.format.read_array_header_1_0, (2, 0): np.lib.format.read_array_header_2_0,
           (3, 0): np.lib.format.read_array_header_2_0}
DTYPES = ("bool", "uint8", "uint16", "uint32", "uint64", "int8", "int16", "int32", "int64", "float32", "float64")


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    """What params.skip is matched against: a zip member's name, a plain file's whole url."""
    return _split(url)[1] or url


def _base(url: str) -> str:
    """A file's base name: what follows the last '/' of its member name or url."""
    return _name(url).rpartition("/")[2]


def _folders(names: list[str]) -> str:
    """What a zip offers a glob, for an error: its files as `<folder>/*.<extension>` patterns with their counts."""
    counts: dict[str, int] = {}
    for n in names:
        if not n.endswith("/"):
            folder, _, base = n.rpartition("/")
            pattern = (folder + "/" if folder else "") + ("*." + base.rpartition(".")[2] if "." in base else "*")
            counts[pattern] = counts.get(pattern, 0) + 1
    shown = [f"{p} ({c})" for p, c in sorted(counts.items())]
    return ", ".join(shown[:30]) + (f", ... ({len(shown) - 30} more)" if len(shown) > 30 else "") or "no file"


def _expand(url: str, io: IO) -> list[str]:
    """The files a url stands for (`io.expand`); a zip glob that matches nothing says what the zip holds."""
    try:
        return io.expand(url)
    except ValueError as e:
        container, member = _split(url)
        if member is None or container.endswith("/"):
            raise
        raise ValueError(f"{e}; the zip holds: {_folders(io.list(container))}") from e


def _files(urls: list[str], skip: list[str], io: IO, what: str) -> list[str]:
    """The files `urls` stand for, in their order, without those a `skip` pattern matches."""
    files = [u for url in urls for u in _expand(url, io)]
    if len(set(files)) != len(files):
        raise ValueError(f"{what} (after glob expansion) name the same file twice")
    return [u for u in files if not any(fnmatchcase(_name(u), pattern) for pattern in skip)]


class _File:
    """One `.npy` file: its header at once, its rows when asked. Read by range where `io.open` can (a stored zip
    member, a plain url), otherwise staged whole with `io.fetch` (a deflated member, a server without Range)."""

    def __init__(self, io: IO, url: str):
        self._io, self.url = io, url
        self._path: Path | None = None
        try:
            with self._open() as fh:
                self._header(fh)
        except NeedsFetch:
            self._path = io.fetch(url)
            with self._open() as fh:
                self._header(fh)

    @property
    def staged(self) -> bool:
        return self._path is not None

    def _open(self) -> BinaryIO:
        return self._path.open("rb") if self._path is not None else self._io.open(self.url)

    def _header(self, fh: BinaryIO) -> None:
        head = fh.read(8)
        if head[:6] != NPY:
            what = " (a zip: an .npz holds several arrays and is not read here)" if head[:2] == b"PK" else ""
            raise ValueError(f"{self.url} is not a .npy file: it starts {head!r}{what}")
        version = (head[6], head[7])
        if version not in HEADERS:
            raise ValueError(f"{self.url}: .npy format version {version[0]}.{version[1]}; this snippet reads 1.0, "
                             "2.0 and 3.0")
        # the header's length field (2 bytes in 1.0, 4 after) and its text, read here and parsed from memory
        field = fh.read(2 if version == (1, 0) else 4)
        length = int.from_bytes(field, "little")
        if length > MAX_HEADER:
            raise ValueError(f"{self.url}: its .npy header says it is {length} bytes long; one of a bool, integer "
                             f"or float array is a few hundred, and more than {MAX_HEADER} is not read")
        text = fh.read(length)
        self._offset = 8 + len(field) + length
        try:
            shape, fortran, stored = HEADERS[version](BytesIO(field + text))
        except Exception as e:          # a damaged header, a dtype description numpy does not take
            raise ValueError(f"{self.url}: its .npy header does not parse: {type(e).__name__}: {e}") from None
        self.shape = tuple(int(n) for n in shape)
        self.stored, self.fortran = np.dtype(stored), bool(fortran)
        self.dtype = self.stored.newbyteorder("=")      # values unchanged; a big-endian file is byte-swapped
        self.holds = f"{self.stored} {self.shape}"
        if self.stored.hasobject:
            raise ValueError(f"{self.url}: an object array ({self.holds}); its values are pickled, and nothing is "
                             "unpickled here")
        if self.stored.fields is not None or self.stored.kind not in "biuf":
            raise ValueError(f"{self.url}: dtype {self.holds}; this snippet reads bool, integer and float arrays")
        if len(self.shape) not in (2, 3) or 0 in self.shape:
            raise ValueError(f"{self.url}: shape {self.shape} ({self.stored}); this snippet reads 2-D (y, x) and "
                             "3-D (y, x, samples) arrays, one file per z plane")

    def values(self, first: int, count: int) -> np.ndarray:
        """`count` values from the `first` one on, in the file's order and the native byte order."""
        size = self.stored.itemsize
        with self._open() as fh:
            fh.seek(self._offset + first * size)
            data = fh.read(count * size)
        if len(data) != count * size:
            raise ValueError(f"{self.url}: the file ends before the {self.holds} its header promises is complete")
        return np.frombuffer(data, self.stored).astype(self.dtype, copy=False)


class _Planes:
    """One `.npy` file per z plane. The last file opened is kept, so the patches of one plane open it once."""
    voxel_size_nm = None        # an .npy file is its values and nothing else: no calibration

    def __init__(self, io: IO, urls: list[str], dtype: np.dtype | None):
        self._io, self._urls = io, urls
        first = _File(io, urls[0])
        self._last: tuple[int, _File] = (0, first)
        self._whole: tuple[int, np.ndarray] | None = None       # the last Fortran-ordered plane, read whole
        self._plane = first.shape                               # (height, width) or (height, width, samples)
        self._stated = dtype is not None
        self.dtype = dtype if dtype is not None else first.dtype
        if len(first.shape) == 2:
            self.axes, self.shape = "zyx", (len(urls), *first.shape)
        else:                   # the samples of a pixel lie last in the file and are the array's c
            self.axes, self.shape = "zcyx", (len(urls), first.shape[2], first.shape[0], first.shape[1])
        # a C-ordered file read by range costs the rows asked for; a staged file (a deflated member) or a
        # Fortran-ordered one costs the file, which is the plane
        self.access = "plane" if first.staged or first.fortran else "chunk"

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        c, y, x = (region.get(k, slice(None)) for k in "cyx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._read(range(len(self._urls))[z], c, y, x)   # IndexError when out of range, like numpy
        planes = [self._read(k, c, y, x) for k in range(len(self._urls))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *self._cut(np.empty(self._plane, self.dtype), c, y, x).shape), self.dtype)
        return np.stack(planes)

    def _file(self, k: int) -> _File:
        """File k, its header checked against the first file's."""
        if self._last[0] == k:
            return self._last[1]
        url, first = self._urls[k], self._urls[0]
        skip = f"params.skip leaves a file out, e.g. ['*/{_base(url)}']"
        try:
            f = _File(self._io, url)
        except ValueError as e:
            raise ValueError(f"{e}. {skip}") from None
        if f.shape != self._plane:
            raise ValueError(f"{url} holds {f.holds}, but the planes of the array are {self._plane}, as its first "
                             f"file {first} is; an array has one shape. {skip}")
        if f.dtype != self.dtype and not self._stated:
            raise ValueError(f"{url} holds {f.holds}, but the array is {self.dtype}, as its first file {first} is; "
                             f"an array has one dtype. params.dtype states the array's, e.g. '{self.dtype}': a file "
                             "of another is then converted where each of its values is held exactly, and raises "
                             f"where one is not. Or {skip}")
        self._last = (k, f)
        return f

    def _as(self, f: _File, values: np.ndarray) -> np.ndarray:
        """The values of file `f` in the array's dtype; one that the dtype does not hold exactly raises."""
        if values.dtype == self.dtype:
            return values
        with np.errstate(invalid="ignore", over="ignore"):
            out = values.astype(self.dtype)
            back = out.astype(values.dtype)
        # a value that comes back changed was cut, wrapped or rounded (NaN never equals itself); the signs tell
        # apart what two integer types of one size wrap onto each other
        bad = (back != values) | ((out < 0) != (values < 0))
        if bad.any():
            shown = ", ".join(str(v) for v in np.unique(values[bad])[:8].tolist())
            raise ValueError(f"{f.url} holds {f.holds}, and {int(bad.sum())} of the {values.size} values read are "
                             f"not held exactly by params.dtype '{self.dtype}' (e.g. {shown}); nothing is rounded "
                             f"or cut. Its own dtype is '{f.dtype}'; or params.skip leaves the file out, e.g. "
                             f"['*/{_base(f.url)}']")
        return out

    def _cut(self, rows: np.ndarray, c: int | slice, y: int | slice, x: int | slice) -> np.ndarray:
        """`rows` of (y, x) or (y, x, samples) at [y, x] and sample c, the samples first: (c, y, x)."""
        if rows.ndim == 2:
            return rows[y, x]
        return np.moveaxis(rows, -1, 0)[c, y, x]

    def _read(self, k: int, c: int | slice, y: int | slice, x: int | slice) -> np.ndarray:
        """Plane k at [c, y, x]: the rows the region covers of a C-ordered file, a Fortran-ordered file whole."""
        f = self._file(k)
        height, row = self._plane[0], self._plane[1:]       # a row is (width,) or (width, samples) values
        per_row = int(np.prod(row))
        if f.fortran:
            if self._whole is None or self._whole[0] != k:
                self._whole = (k, f.values(0, height * per_row).reshape(self._plane, order="F"))
            return np.array(self._cut(self._as(f, self._whole[1][y]), c, slice(None), x)
                            if isinstance(y, slice) else self._cut(self._as(f, self._whole[1][y][None]), c, 0, x))
        if not isinstance(y, slice):
            at = range(height)[y]                           # IndexError when out of range, like numpy
            return np.array(self._cut(self._as(f, f.values(at * per_row, per_row)).reshape(1, *row), c, 0, x))
        rows = range(height)[y]
        if not len(rows):
            return np.array(self._cut(np.empty((0, *row), self.dtype), c, slice(None), x))
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        block = self._as(f, f.values(lo * per_row, (hi - lo) * per_row)).reshape(hi - lo, *row)
        return np.array(self._cut(block[rows[0] - lo::rows.step][:len(rows)], c, slice(None), x))


def _patterns(value: object, what: str, example: str) -> list[str]:
    if value is None:
        return []
    if not (isinstance(value, list) and value and all(isinstance(s, str) and s for s in value)):
        raise ValueError(f"params.{what} must be a list of {example}, got {value!r}")
    return value


def open_array(src: Source, io: IO) -> Array:
    skip = _patterns(src.params.get("skip"), "skip", "file name patterns such as ['*/tile_007.npy']")
    partner = _patterns(src.params.get("same_names_as"), "same_names_as",
                        "the urls of the array these planes pair with, as its binding writes them, such as "
                        "['https://host/set.zip::set/RawImages/*.npy']")
    stated = src.params.get("dtype")
    if stated is not None and stated not in DTYPES:
        raise ValueError(f"params.dtype must be one of {', '.join(DTYPES)}, got {stated!r}")
    if not src.urls:
        raise ValueError("the binding gives no url")
    urls = _files(list(src.urls), [], io, "the urls")
    for pattern in skip:
        if not any(fnmatchcase(_name(u), pattern) for u in urls):
            raise ValueError(f"params.skip pattern {pattern!r} matches none of the {len(urls)} files the urls name "
                             f"(the first is {_name(urls[0])!r}, the last {_name(urls[-1])!r}); a pattern is "
                             "matched against a zip member's whole name, folders included, or a plain file's url, "
                             "and '*' also crosses '/'")
    kept = _files(list(src.urls), skip, io, "the urls")
    if not kept:
        raise ValueError(f"params.skip leaves none of the {len(urls)} files the urls name")
    if partner:
        mine, theirs = [_base(u) for u in kept], [_base(u) for u in _files(partner, skip, io, "params.same_names_as")]
        if mine != theirs:
            only = sorted(set(mine) - set(theirs))
            missing = sorted(set(theirs) - set(mine))
            at = next((i for i, (a, b) in enumerate(zip(mine, theirs)) if a != b), min(len(mine), len(theirs)))
            raise ValueError(f"the urls name {len(mine)} files and params.same_names_as {len(theirs)}, and their "
                             f"base names are not the same in the same order: {len(only)} only here "
                             f"({', '.join(only[:5]) or 'none'}), {len(missing)} only there "
                             f"({', '.join(missing[:5]) or 'none'}); they first differ at plane {at} "
                             f"({mine[at] if at < len(mine) else 'no file'} here, "
                             f"{theirs[at] if at < len(theirs) else 'no file'} there). Plane k of one array would "
                             "not be plane k of the other; params.skip (applied to both) leaves files out")
    return _Planes(io, kept, np.dtype(stated) if stated is not None else None)
