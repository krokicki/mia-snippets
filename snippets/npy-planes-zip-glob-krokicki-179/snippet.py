"""2-D NumPy `.npy` arrays, one file per z plane (`zyx`), from zip members chosen by glob (or an HTTP directory
glob, single members, plain urls): a folder of equally shaped `.npy` images read as one stack.

A file is what `np.save` writes: a short text header (shape, dtype, C or Fortran order) and then the values,
uncompressed. The header is parsed with `numpy.lib.format` and the values are taken from the file's bytes;
nothing is unpickled, and an object array is refused. Values are returned as stored (a big-endian file in the
native byte order).

`open_array` expands the urls and reads the first file's header, nothing else. `read` reads the files of the
planes it is asked for and checks each against the first (shape and dtype); a file that differs raises at `read`
of its plane, naming the file, what it holds and the param that leaves it out (`skip`).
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


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    """What params.skip is matched against: a zip member's name, a plain file's whole url."""
    return _split(url)[1] or url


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
        if len(self.shape) != 2 or 0 in self.shape:
            raise ValueError(f"{self.url}: shape {self.shape} ({self.stored}); this snippet reads 2-D (y, x) arrays, "
                             "one file per z plane")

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
    axes = "zyx"
    voxel_size_nm = None        # an .npy file is its values and nothing else: no calibration

    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        first = _File(io, urls[0])
        self._last: tuple[int, _File] = (0, first)
        self._whole: tuple[int, np.ndarray] | None = None       # the last Fortran-ordered plane, read whole
        self._plane = first.shape
        self.shape = (len(urls), *first.shape)
        self.dtype = first.dtype
        # a C-ordered file read by range costs the rows asked for; a staged file (a deflated member) or a
        # Fortran-ordered one costs the file, which is the plane
        self.access = "plane" if first.staged or first.fortran else "chunk"

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._read(range(len(self._urls))[z], y, x)      # IndexError when out of range, like numpy
        planes = [self._read(k, y, x) for k in range(len(self._urls))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self._plane)[y, x].shape), self.dtype)
        return np.stack(planes)

    def _file(self, k: int) -> _File:
        """File k, its header checked against the first file's."""
        if self._last[0] == k:
            return self._last[1]
        url, first = self._urls[k], self._urls[0]
        skip = f"params.skip leaves a file out, e.g. ['*/{_name(url).rpartition('/')[2]}']"
        try:
            f = _File(self._io, url)
        except ValueError as e:
            raise ValueError(f"{e}. {skip}") from None
        if f.shape != self._plane or f.dtype != self.dtype:
            raise ValueError(f"{url} holds {f.dtype} {f.shape} (y, x), but the planes of the array are {self.dtype} "
                             f"{self._plane}, as its first file {first} is; an array has one shape and dtype. {skip}")
        self._last = (k, f)
        return f

    def _read(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """Plane k at [y, x]: the rows the region covers of a C-ordered file, a Fortran-ordered file whole."""
        f = self._file(k)
        height, width = self._plane
        if f.fortran:
            if self._whole is None or self._whole[0] != k:
                self._whole = (k, f.values(0, height * width).reshape((height, width), order="F"))
            return np.array(self._whole[1][y, x])
        if not isinstance(y, slice):
            row = range(height)[y]                  # IndexError when out of range, like numpy
            return np.array(f.values(row * width, width)[x])
        rows = range(height)[y]
        if not len(rows):
            return np.empty((0, width), self.dtype)[:, x]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        block = f.values(lo * width, (hi - lo) * width).reshape(hi - lo, width)
        return np.array(block[rows[0] - lo::rows.step][:len(rows), x])


def open_array(src: Source, io: IO) -> Array:
    skip = src.params.get("skip")
    if skip is not None and not (isinstance(skip, list) and skip and all(isinstance(s, str) and s for s in skip)):
        raise ValueError("params.skip must be a list of file name patterns such as ['*/opd_007.npy'], got "
                         f"{skip!r}")
    if not src.urls:
        raise ValueError("the binding gives no url")
    urls = [u for url in src.urls for u in _expand(url, io)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    for pattern in skip or []:
        if not any(fnmatchcase(_name(u), pattern) for u in urls):
            raise ValueError(f"params.skip pattern {pattern!r} matches none of the {len(urls)} files the urls name "
                             f"(the first is {_name(urls[0])!r}, the last {_name(urls[-1])!r}); a pattern is "
                             "matched against a zip member's whole name, folders included, or a plain file's url, "
                             "and '*' also crosses '/'")
    kept = [u for u in urls if not any(fnmatchcase(_name(u), pattern) for pattern in skip or [])]
    if not kept:
        raise ValueError(f"params.skip leaves none of the {len(urls)} files the urls name")
    return _Planes(io, kept)
