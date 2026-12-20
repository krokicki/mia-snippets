"""The two kinds of volume a NeuroProof example stack is made of (github.com/janelia-flyem/neuroproof_examples),
each as one `zyx` array. The first bytes of the first URL say which one a source is.

**Grey PNG slices**, one file per z plane under consecutively numbered plain URLs (`grayscale_maps/iso.2600.png`
... `iso.2849.png`). The binding names the first file and `params.last` the number of the last; the snippet
counts the last run of digits in the file name up to it, keeping the zero padding. z index k is the file whose
number is the first one plus k.

**A label volume in a gzip-wrapped HDF5 file** (`groundtruth.h5.gz`). The file holds `stack`, a (z, y, x) volume
of supervoxel ids, and `transforms`, a table of (supervoxel, body) rows: the segmentation is the table applied
to the stack, and that is what the array holds unless `params.ids` asks for the stored ids. A gzip stream starts
only at its first byte and HDF5 is read by offset, with the table and its header behind the volume, so the file
is taken whole (`io.fetch`) and inflated once at open, without keeping what it inflates to: the inflater's state
is kept every 4 MiB of inflated bytes (zlib's `copy()`), and a read inflates the spans it touches from their
states. h5py reads the HDF5 file through that stream.
"""
import atexit
import re
import weakref
import zlib
from collections import OrderedDict
from pathlib import Path
from typing import Any

import h5py
import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "neuroproof-hdf5-gz-png-slices-i1215"
PNG = b"\x89PNG\r\n\x1a\n"
GZIP = b"\x1f\x8b"
HDF5 = b"\x89HDF\r\n\x1a\n"
HEADER = 33                     # a PNG's signature (8) and IHDR chunk (4 length, 4 type, 13 data, 4 crc)
COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGBA"}
WBITS = 31                      # zlib: a gzip header and trailer around the deflate stream
SPAN = 4 << 20                  # inflated bytes between two kept inflater states
HELD = 8                        # inflated spans kept in memory, the last ones used (32 MiB)
FED = 1 << 16                   # compressed bytes handed to the inflater at a time
STACK, TABLE = "stack", "transforms"
IDS = ("body", "supervoxel")
LISTED = 60                     # datasets an error lists
SHOWN = 10                      # ids an error shows

_COUNTER = re.compile(r"(\d+)(\D*)$")       # the last run of digits in a file name, and what follows it


# ---------------------------------------------------------------------------------------------- bytes through io

def _gone(error: Exception) -> bool:
    """Whether the host said the file is not there (httpx's error carries the response; a snippet imports no httpx)."""
    return getattr(getattr(error, "response", None), "status_code", None) in (404, 410)


def _one(io: IO, url: str, n: int) -> bytes | None:
    try:
        try:
            with io.open(url) as fh:
                return fh.read(n)
        except NeedsFetch:          # a server without Range: the file is staged whole
            with open(io.fetch(url), "rb") as fh:
                return fh.read(n)
    except Exception as e:
        if _gone(e):
            return None
        raise


def _reads(io: IO, urls: list[str], n: int = -1) -> list[bytes | None]:
    """The first n bytes of each file (all of it by default), together where the harness reads several at once;
    None for a file its host says is not there."""
    many = getattr(io, "read_many", None)       # absent from a harness pinned before it (SPEC §2)
    if many is not None:
        try:
            return many([url if n < 0 else (url, 0, n) for url in urls])
        except NeedsFetch:
            pass
    return [_one(io, url, n) for url in urls]


def _plain(url: str) -> bool:
    """A file URL as the snippet counts and fetches it: no zip member, glob, query or fragment."""
    return not ("::" in url[url.find("://") + 3:] or "?" in url or "#" in url)


# ----------------------------------------------------------------------------------------------- PNG slices

def _counter(url: str) -> re.Match:
    name = url[url.rfind("/") + 1:]
    m = _COUNTER.search(name)
    if m is None:
        raise ValueError(f"{url}: the file name {name!r} has no digits, so it has no place in a numbered series of "
                         "slices")
    return m


def _numbered(url: str, last: int) -> list[str]:
    """`url`, then the URLs whose counter (the last digit run of the file name) runs up to `last`."""
    m = _counter(url)
    digits = m.group(1)
    first = int(digits)
    if last <= first:
        raise ValueError(f"params.last {last} is not above the first file's number {first} ({url}): the url is the "
                         "first slice and params.last the number of the last one")
    if len(str(last)) > len(digits) and digits.startswith("0"):
        raise ValueError(f"params.last {last} does not fit the {len(digits)} zero-padded digits of {url}")
    cut = url.rfind("/") + 1
    head, tail = url[:cut + m.start(1)], m.group(2)
    return [f"{head}{n:0{len(digits)}d}{tail}" for n in range(first, last + 1)]


def _series(urls: list[str], last: int | None) -> list[str]:
    """The slice files in z order: counted from the one url up to `last`, or the urls given, by their numbers."""
    if last is not None:
        if len(urls) != 1:
            raise ValueError(f"params.last counts up from one url, the first slice; got {len(urls)} urls")
        return _numbered(urls[0], last)
    if len(urls) < 2:
        raise ValueError(f"{urls[0]} is one PNG slice: set params.last to the number of the last slice file (the "
                         "last run of digits in the file name is counted up to it; take it from the record's "
                         "listing, since the snippet cannot list a plain host), or give every slice as a url")
    numbers = [int(_counter(url).group(1)) for url in urls]
    if len(set(numbers)) != len(numbers):
        raise ValueError("two of the urls carry the same slice number; the slices are ordered by the last run of "
                         "digits in their file names")
    return [url for _, url in sorted(zip(numbers, urls))]


def _ihdr(head: bytes | None, url: str) -> tuple[tuple[int, int], np.dtype]:
    """(height, width) and dtype of a grey PNG from its first HEADER bytes."""
    if head is None:
        raise FileNotFoundError(f"{url}: the host says there is no such file")
    if len(head) < HEADER or head[:8] != PNG or head[12:16] != b"IHDR":
        raise ValueError(f"{url}: not a PNG file: it starts with {head[:8]!r}")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    depth, colour = head[24], head[25]
    if colour != 0 or depth not in (8, 16) or not width or not height:
        raise ValueError(f"{url}: a {depth}-bit {COLOURS.get(colour, f'colour type {colour}')} PNG of {height} x "
                         f"{width} (y, x); {NAME} reads 8- and 16-bit grey slices")
    return (height, width), np.dtype(np.uint16 if depth == 16 else np.uint8)


class _Slices:
    """A z stack of grey PNG files, one per plane."""

    def __init__(self, io: IO, urls: list[str], counted: bool) -> None:
        self._io, self._urls = io, urls
        # headers only: the first file's, and the last one's where it was counted to, which says whether the count
        # ends inside the series; the files between are met when they are read
        heads = _reads(io, [urls[0], urls[-1]] if counted else urls[:1], HEADER)
        self._plane_shape, self.dtype = _ihdr(heads[0], urls[0])
        if counted:
            if heads[1] is None:
                raise ValueError(f"params.last: there is no file {urls[-1]} (the first is {urls[0]}). The host "
                                 "has no listing to take the last number from; it is in the record's listing")
            end = _ihdr(heads[1], urls[-1])
            if end != (self._plane_shape, self.dtype):
                raise ValueError(f"{urls[-1]} is {_shape_text(*end)}, the first slice {urls[0]} "
                                 f"{_shape_text(self._plane_shape, self.dtype)}: not one stack")
        self.axes: str = "zyx"
        self.shape: tuple[int, ...] = (len(urls), *self._plane_shape)
        self.voxel_size_nm: dict[str, float] | None = None      # no file of the stack states it
        self.access = "plane"           # a file is a plane, decoded whole

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        _known(region, self.axes, self._urls[0])
        z, y, x = (region.get(a, slice(None)) for a in self.axes)
        ks = np.arange(self.shape[0])[z]                # numpy's own checks of an index
        box = np.empty(self._plane_shape, bool)[y, x].shape
        planes = self._planes([int(k) for k in np.atleast_1d(ks)])
        out = np.empty((len(planes), *box), self.dtype)
        for i, plane in enumerate(planes):
            out[i] = plane[y, x]
        return out if ks.ndim else out[0]

    def _planes(self, ks: list[int]) -> list[np.ndarray]:
        """The decoded files of planes `ks`, each checked against the first file's header."""
        urls = [self._urls[k] for k in ks]
        planes = []
        for url, data in zip(urls, _reads(self._io, urls)):
            if data is None:
                raise FileNotFoundError(f"{url}: the host says there is no such file, so the series from "
                                        f"{self._urls[0]} to {self._urls[-1]} has a gap there")
            if data[:8] != PNG:
                raise ValueError(f"{url}: not a PNG file: it starts with {data[:8]!r}")
            plane = np.asarray(imagecodecs.png_decode(data))
            if plane.shape != self._plane_shape or plane.dtype != self.dtype:
                raise ValueError(f"{url} decodes as {_shape_text(plane.shape, plane.dtype)}, the first slice "
                                 f"{self._urls[0]} is {_shape_text(self._plane_shape, self.dtype)}: every slice "
                                 "of one stack is a grey image of one size")
            planes.append(plane)
        return planes


def _shape_text(shape: tuple[int, ...], dtype: np.dtype) -> str:
    return f"{np.dtype(dtype).name} {' x '.join(str(n) for n in shape)}"


def _known(region: dict[str, int | slice], axes: str, where: str) -> None:
    unknown = set(region) - set(axes)
    if unknown:
        raise ValueError(f"{where}: the region names {sorted(unknown)}, the array's axes are {axes}")


# ------------------------------------------------------------------------------------- HDF5 in a gzip stream

class _Inflated:
    """The bytes a gzip file inflates to, as a seekable file for h5py, without holding them.

    The inflated bytes are cut into spans of SPAN bytes. `_marks[i]` is what it takes to inflate span i: the zlib
    object as it stood at the span's first byte and the offset of the first compressed byte it has not taken. One
    pass at open sets the marks and gives the length; a read inflates the spans it touches from copies of their
    marks, and the last HELD of them are kept. Several gzip members one after another are one stream."""

    def __init__(self, path: Path, where: str) -> None:
        self._fh, self._where, self._pos = open(path, "rb"), where, 0
        self._marks: list[tuple[Any, int]] = []
        self._spans: OrderedDict[int, bytes] = OrderedDict()
        self.size = 0
        z, at = zlib.decompressobj(WBITS), 0
        try:
            while True:
                mark = (z.copy(), at)
                span, z, at = self._pump(z, at)
                if span:
                    self._marks.append(mark)
                    self._hold(len(self._marks) - 1, span)
                    self.size += len(span)
                if len(span) < SPAN:
                    break
        except BaseException:
            self._fh.close()
            raise

    def _pump(self, z: Any, at: int) -> tuple[bytes, Any, int]:
        """The next SPAN inflated bytes from inflater `z`, which stands at compressed offset `at`, with the
        inflater and the offset behind them; fewer bytes only where the stream ends."""
        parts, got = [], 0
        while got < SPAN:
            self._fh.seek(at)
            data = self._fh.read(FED)
            if z.eof:                       # a gzip member ended: another may follow
                if data[:2] != GZIP:        # the end of the file, or padding behind the last member
                    break
                z = zlib.decompressobj(WBITS)
            try:
                out = z.decompress(data, SPAN - got)
            except zlib.error as e:
                raise ValueError(f"{self._where}: not a gzip stream that can be inflated ({e}), at byte {at} of "
                                 "the file") from None
            used = len(data) - len(z.unused_data if z.eof else z.unconsumed_tail)
            if not out and not used and not z.eof:
                raise ValueError(f"{self._where}: the gzip stream is cut short: the file ends at byte {at}, in "
                                 "the middle of its data")
            parts.append(out)
            got += len(out)
            at += used
        return b"".join(parts), z, at

    def _hold(self, i: int, span: bytes) -> None:
        self._spans[i] = span
        while len(self._spans) > HELD:
            self._spans.popitem(last=False)

    def _span(self, i: int) -> bytes:
        if i not in self._spans:
            z, at = self._marks[i]
            self._hold(i, self._pump(z.copy(), at)[0])      # the mark stays as it is
        self._spans.move_to_end(i)
        return self._spans[i]

    # the file object h5py reads through
    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self.size)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        end = self.size if n is None or n < 0 else min(self.size, self._pos + n)
        parts = []
        while self._pos < end:
            i, first = divmod(self._pos, SPAN)
            piece = self._span(i)[first:first + end - self._pos]
            if not piece:
                break
            parts.append(piece)
            self._pos += len(piece)
        return b"".join(parts)

    def readinto(self, b: Any) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)

    def close(self) -> None:
        self._fh.close()


class _Wrapped:
    """One gzip-wrapped HDF5 file, staged, indexed and opened once for the arrays of a job that name it."""

    def __init__(self, io: IO, url: str) -> None:
        self.io, self.where = io, url
        self._stream = _Inflated(io.fetch(url), url)
        head = self._stream.read(8)
        if head != HDF5:
            self._stream.close()
            raise ValueError(f"{url}: the gzip stream inflates to {self._stream.size} bytes that start with "
                             f"{head!r}, an HDF5 file starts with {HDF5!r}; {NAME} reads a gzip-wrapped HDF5 file")
        try:
            self.file: h5py.File = h5py.File(self._stream, "r")
        except (OSError, RuntimeError) as e:
            self._stream.close()
            raise ValueError(f"{url}: h5py cannot open what the gzip stream holds as HDF5 ({e})") from None
        self.tables: dict[str, tuple[np.ndarray, np.ndarray]] = {}

    def close(self) -> None:
        try:
            self.file.close()
        except Exception:       # closed before, or h5py is no longer there to close it
            pass
        self._stream.close()


_WRAPPED: dict[str, _Wrapped] = {}                  # by url: a job's arrays share the staged file and its index
_OPENED: weakref.WeakSet = weakref.WeakSet()        # every file still in use, whatever holds it


def _wrapped(io: IO, url: str) -> _Wrapped:
    known = _WRAPPED.get(url)
    if known is None or known.io is not io:
        known = _WRAPPED[url] = _Wrapped(io, url)
        _OPENED.add(known)
    return known


@atexit.register
def _close() -> None:
    """Close every HDF5 file still open when the interpreter exits: one left to the HDF5 library's own exit
    handler is closed after the interpreter is gone, through the file object it reads with."""
    for wrapped in list(_OPENED):
        wrapped.close()


def _datasets(f: h5py.File) -> list[str]:
    """Every dataset of the file as an error lists it: `stack (int32, 250 x 250 x 250)`."""
    found: list[str] = []

    def visit(name: str, obj: Any) -> None:
        if isinstance(obj, h5py.Dataset):
            try:
                kind = np.dtype(obj.dtype).name
            except Exception:       # a type numpy has no name for
                kind = str(obj.dtype)
            found.append(f"{name} ({kind}, {' x '.join(str(n) for n in obj.shape) or 'scalar'})")

    f.visititems(visit)
    return found


def _offers(f: h5py.File) -> str:
    found = _datasets(f)
    more = f", ... ({len(found)} in all)" if len(found) > LISTED else ""
    return f"the file's {len(found)} datasets: {', '.join(found[:LISTED]) or 'none'}{more}"


def _dataset(f: h5py.File, key: str) -> h5py.Dataset | None:
    try:
        ds = f.get(key)
    except Exception:               # a link that does not resolve
        return None
    return ds if isinstance(ds, h5py.Dataset) else None


def _table(wrapped: _Wrapped) -> tuple[np.ndarray, np.ndarray]:
    """The `transforms` table as (supervoxel ids, rising; the body of each), read once a file."""
    if TABLE not in wrapped.tables:
        ds = _dataset(wrapped.file, TABLE)
        where = f"{wrapped.where} dataset {TABLE}"
        if ds is None or ds.ndim != 2 or ds.shape[1] != 2 or ds.dtype.kind not in "iu":
            raise ValueError(f"{where}: the table of (supervoxel, body) rows that turns `{STACK}` into body ids "
                             f"is not there as integers of N x 2; set params.ids to supervoxel to read the "
                             f"stored ids. {_offers(wrapped.file)}")
        rows = np.asarray(ds[...])
        keys, bodies = rows[:, 0], rows[:, 1]
        if keys.size and int(keys.min()) < 0:
            raise ValueError(f"{where}: a supervoxel id below 0 ({int(keys.min())})")
        order = np.argsort(keys, kind="stable")
        keys, bodies = keys[order].astype(np.uint64), np.ascontiguousarray(bodies[order])
        twice = keys[1:][keys[1:] == keys[:-1]]
        if twice.size:
            raise ValueError(f"{where}: supervoxel ids listed twice ({_ids(twice)}), so the table does not say "
                             "which body they belong to")
        wrapped.tables[TABLE] = (keys, bodies)
    return wrapped.tables[TABLE]


def _ids(values: np.ndarray) -> str:
    found = np.unique(values)
    return ", ".join(str(int(v)) for v in found[:SHOWN]) + (f", ... ({found.size} ids)" if found.size > SHOWN else "")


class _Volume:
    """A (z, y, x) dataset of the HDF5 file, as stored or with the table applied."""

    def __init__(self, wrapped: _Wrapped, key: str | None, ids: str | None) -> None:
        f = wrapped.file
        name = (STACK if key is None else key).strip("/")
        ds = _dataset(f, name) if name else None
        if ds is None:
            asked = f"no dataset {key!r}" if key is not None else f"no dataset `{STACK}`, the volume of a NeuroProof file"
            raise ValueError(f"{wrapped.where} has {asked}; set params.key to one of {_offers(f)}")
        self._where = f"{wrapped.where} dataset {name}"
        if ds.ndim != 3 or ds.dtype.kind not in "biuf" or not all(ds.shape):
            raise ValueError(f"{self._where} is not a volume of numbers along z, y and x, which is what {NAME} "
                             f"presents; {_offers(f)}")
        stored = np.dtype(ds.dtype).newbyteorder("=")
        self._table: tuple[np.ndarray, np.ndarray] | None = None
        mapped = name == STACK and stored.kind in "iu"      # what the table maps: the ids of `stack`
        if ids == "body" or ids is None and mapped and _dataset(f, TABLE) is not None:
            if not mapped:
                raise ValueError(f"{self._where}: params.ids body applies the `{TABLE}` table, which maps the "
                                 f"integer ids of `{STACK}`; leave params.ids out for any other dataset")
            self._table = _table(wrapped)
            bodies = self._table[1]
            # the stack's type where every body id fits it, the table's where one does not
            fits = not bodies.size or (np.iinfo(stored).min <= int(bodies.min())
                                       and int(bodies.max()) <= np.iinfo(stored).max)
            stored = stored if fits else np.dtype(bodies.dtype).newbyteorder("=")
        self._ds = ds
        self.axes: str = "zyx"                          # README.md: 'stack' is a 3D volume (z,y,x)
        self.shape: tuple[int, ...] = tuple(int(n) for n in ds.shape)
        self.dtype: np.dtype = stored
        self.voxel_size_nm: dict[str, float] | None = None      # the file states none
        self.access = "file"            # the gzip stream is taken whole before any byte of the volume is reached

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        _known(region, self.axes, self._where)
        box: list[int | slice] = []     # what h5py reads: an index, or a rising slice
        cut: list[slice] = []           # what numpy then makes of each slice left: the order asked for
        shape: list[int] = []
        for axis, n in zip(self.axes, self.shape):
            asked = region.get(axis, slice(None))
            if not isinstance(asked, slice):
                box.append(range(n)[asked])             # IndexError when out of range, as numpy raises it
                continue
            r = range(n)[asked]
            shape.append(len(r))
            if r.step > 0:
                box.append(slice(r.start, r.stop, r.step))
                cut.append(slice(None))
            elif r:
                box.append(slice(r[-1], r[0] + 1, -r.step))
                cut.append(slice(None, None, -1))
        if not all(shape):
            return np.empty(tuple(shape), self.dtype)
        stored = np.asarray(self._ds[tuple(box)])[tuple(cut)]
        return self._bodies(stored) if self._table is not None else stored.astype(self.dtype, copy=False)

    def _bodies(self, stored: np.ndarray) -> np.ndarray:
        """The body of every supervoxel id of `stored`."""
        keys, bodies = self._table
        flat = stored.reshape(-1)
        lost = flat < 0 if stored.dtype.kind == "i" else np.zeros(flat.shape, bool)
        at = np.zeros(flat.shape, np.intp)
        if keys.size:
            ids = flat.astype(np.uint64)
            at = np.minimum(np.searchsorted(keys, ids), keys.size - 1)
            lost |= keys[at] != ids
        else:
            lost[:] = True
        if lost.any():
            raise ValueError(f"{self._where}: ids of the volume that the `{TABLE}` table does not list "
                             f"({_ids(flat[lost])}), so they have no body; params.ids supervoxel reads the stored "
                             "ids")
        return bodies[at].astype(self.dtype).reshape(stored.shape)


# ------------------------------------------------------------------------------------------------------ open

def open_array(src: Source, io: IO) -> Array:
    urls = list(src.urls)
    last, key, ids = (src.params.get(k) for k in ("last", "key", "ids"))
    if not urls:
        raise ValueError(f"{NAME}: no urls")
    for url in urls:
        if not _plain(url):
            raise ValueError(f"{url}: {NAME} reads plain file urls: no zip member, glob, query or fragment")
    if last is not None and (isinstance(last, bool) or not isinstance(last, int)):
        raise ValueError(f"params.last must be a whole number, the number of the last slice file, got {last!r}")
    if key is not None and not (isinstance(key, str) and key):
        raise ValueError(f"params.key must be a dataset's path in the HDF5 file, got {key!r}")
    if ids is not None and ids not in IDS:
        raise ValueError(f"params.ids must be one of {', '.join(IDS)}, got {ids!r}")
    head = _reads(io, urls[:1], HEADER)[0]
    if head is None:
        raise FileNotFoundError(f"{urls[0]}: the host says there is no such file")
    if head[:8] == PNG:
        if key is not None or ids is not None:
            raise ValueError(f"{urls[0]} is a PNG slice: params.key and params.ids belong to the gzip-wrapped HDF5 "
                             "volume, a stack of slices takes params.last")
        return _Slices(io, _series(urls, last), last is not None)
    if head[:2] == GZIP:
        if last is not None or len(urls) != 1:
            raise ValueError(f"{urls[0]} is a gzip file, read as one HDF5 volume: one url and no params.last "
                             f"(got {len(urls)} urls, params.last {last!r}); the dataset is named by params.key")
        return _Volume(_wrapped(io, urls[0]), key, ids)
    raise ValueError(f"{urls[0]} starts with {head[:8]!r}: neither a PNG slice ({PNG!r}) nor a gzip-wrapped HDF5 "
                     f"file ({GZIP!r}), which are what {NAME} reads")
