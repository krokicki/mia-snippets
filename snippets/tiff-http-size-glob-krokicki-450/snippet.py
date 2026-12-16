"""One image per file, each a TIFF of one page, from the files of HTTP directories chosen by glob (or plain
urls), where the files are not all of one size: `size` ([samples, height, width]) keeps the files of that size,
so one array holds the files of one size, unpadded, and a folder binds as one array per size. The files are
stacked along z in url order; the samples of a colour file are a `c` axis (`zcyx`), a grey file has none (`zyx`).

Every file's size is measured at open, from its TIFF header (the first page's tags), one file after another or
up to four at once (`at_once`): no pixel is decoded there, and no file is first met at `read`, so a file of
another size cannot hide behind a first file that fits. What is measured is kept for the job, so the arrays that bind the same files size by size measure
them once. `read` takes the rows it is asked for by range where the page is stored uncompressed in one run of
rows, and decodes the page whole otherwise.

An error for a `size` that is missing or does not fit lists the sizes of the files, each written as the `size`
and `planes` that bind it."""
import io as stdio
from concurrent.futures import ThreadPoolExecutor
from typing import BinaryIO, Callable, NamedTuple, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-http-size-glob-krokicki-450"
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
PARALLEL = 4            # the most files measured at once (params.at_once): io lets a job have that many requests in flight
BUFFER = 1 << 16        # bytes tifffile's small reads of a header are served from at a time
SHOWN = 40              # sizes quoted in an error that lists what the files are
KEPT = 4                # jobs (io objects) whose measurements are kept
PALETTE = 3             # PhotometricInterpretation: the stored values are indices into a colour map
# TIFF Orientation (tag 274): where the first stored row and the first stored column lie in the picture
TURNED = (5, 6, 7, 8)           # the stored rows are the picture's columns
BOTTOM_FIRST = (3, 4, 7, 8)     # after the turn, the rows run from the picture's bottom
RIGHT_FIRST = (2, 3, 6, 7)      # after the turn, the columns run from the picture's right
T = TypeVar("T")


class _Kind(NamedTuple):
    shape: tuple[int, ...]  # of the picture: (Y, X) for a grey file, (S, Y, X) for one with samples
    dtype: np.dtype


class _File(NamedTuple):
    url: str
    kind: _Kind
    orientation: int        # the Orientation tag, 1 (as stored) when the file has none
    offset: int | None      # byte of the first stored row, where rows can be taken by range; None: decoded whole
    stored: str             # the dtype of the stored samples, byte order included


_SEEN: dict[int, tuple[IO, dict[str, _File]]] = {}      # id of the job's io -> that io, what its files measured


def _take(io: IO, url: str, work: Callable[[BinaryIO], T]) -> T:
    """`work` on the file opened by range; on the whole file, staged once, where it cannot be read by range
    (NeedsFetch: a server without Range or Content-Length, a deflated zip member)."""
    try:
        with io.open(url) as fh:
            return work(fh)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as fh:
            return work(fh)


def _measure(fh: BinaryIO, url: str) -> _File:
    """What the file's TIFF header says its one image is; no pixel is read."""
    size = fh.seek(0, 2)
    fh.seek(0)
    head = fh.read(4)
    if head not in TIFF:
        raise ValueError(f"{url}: not a TIFF file (it starts {head!r}); the urls are to name TIFF images only")
    fh.seek(0)
    buffered = stdio.BufferedReader(fh, BUFFER)     # tifffile reads a header in many small reads
    try:
        with tifffile.TiffFile(buffered) as tif:
            return _facts(tif, url, size)
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url}: not read as a TIFF: {e}") from None
    finally:
        buffered.detach()       # fh is closed by the one who opened it


def _facts(tif: tifffile.TiffFile, url: str, size: int) -> _File:
    """The one image of an open TIFF of `size` bytes, from its first page's tags."""
    page, pages, series = tif.pages[0], len(tif.pages), tif.series
    s = series[0] if series else None
    # one page is not enough to go by: an ImageJ stack over 4 GB and a MetaMorph STK hold many planes behind one
    # page, and tifffile's series says so
    if (pages != 1 or len(series) != 1 or page.axes not in ("YX", "YXS", "SYX")
            or s.axes != page.axes or tuple(s.shape) != tuple(page.shape)):
        raise ValueError(
            f"{url}: a TIFF of {pages} page(s) and {len(series)} series; tifffile reads page 0 as axes "
            f"{page.axes!r} {tuple(page.shape)}"
            + ("" if s is None else f" and series 0 ({s.kind}) as {s.axes!r} {tuple(s.shape)}")
            + f". {NAME} reads a file that is one image: one page that is YX, or YXS or SYX with its samples, and "
            "one series that is that page")
    if page.photometric == PALETTE:
        raise ValueError(f"{url}: a palette TIFF: its stored values are indices into its colour map, not "
                         f"intensities, and {NAME} does not apply a colour map")
    if page.dtype is None:
        raise ValueError(f"{url}: tifffile has no dtype for its samples ({page.bitspersample} bits, sample format "
                         f"{page.sampleformat})")
    shape = tuple(int(n) for n in page.shape)
    if page.axes == "SYX":
        shape = shape[1:] + shape[:1]       # read as (Y, X, S), like a file that stores its samples together
    tag = page.tags.get("Orientation")
    orientation = int(tag.value) if tag is not None and int(tag.value) in range(1, 9) else 1
    dtype = np.dtype(page.dtype)
    offset = None
    if page.axes != "SYX" and page.is_final and orientation not in TURNED:
        offset, nbytes = int(page.dataoffsets[0]), int(np.prod(shape)) * dtype.itemsize
        if offset + nbytes > size:
            raise ValueError(f"{url}: the file ends at byte {size}, inside its image (bytes {offset} to "
                             f"{offset + nbytes}); it is cut short")
    if orientation in TURNED:
        shape = (shape[1], shape[0]) + shape[2:]
    picture = shape if len(shape) == 2 else (shape[2], shape[0], shape[1])
    return _File(url, _Kind(picture, dtype.newbyteorder("=")), orientation, offset,
                 dtype.newbyteorder(tif.byteorder).str)


def _measured(io: IO, urls: list[str], at_once: int) -> list[_File]:
    """Each file as its header measures, in the urls' order. A file is measured once in a job, `at_once` files at a
    time, and kept, so the arrays that bind the same files size by size share the measuring."""
    kept = _SEEN.get(id(io))
    if kept is None or kept[0] is not io:
        while len(_SEEN) >= KEPT:
            del _SEEN[next(iter(_SEEN))]
        kept = _SEEN[id(io)] = (io, {})         # holding io keeps its id from naming another job's
    seen = kept[1]

    def measure(url: str) -> None:
        seen[url] = _take(io, url, lambda fh: _measure(fh, url))

    todo = [url for url in urls if url not in seen]
    if at_once < 2 or len(todo) < 2:
        for url in todo:
            measure(url)
    else:
        pool = ThreadPoolExecutor(at_once)
        try:
            list(pool.map(measure, todo))
        finally:        # a file that fails for good fails the open: the files not yet begun are not measured
            pool.shutdown(cancel_futures=True)
    return [seen[url] for url in urls]


def _samples(kind: _Kind) -> int:
    return kind.shape[0] if len(kind.shape) == 3 else 1


def _describe(kind: _Kind) -> str:
    return f"{kind.dtype} {' x '.join(map(str, kind.shape))} ({'c, y, x' if len(kind.shape) == 3 else 'y, x'})"


def _sizes(by_kind: dict[_Kind, list[_File]]) -> str:
    """The sizes of the files, for an error: the most frequent first, each as the params that bind it (`size` as
    [samples, height, width], `planes` its number of files), what its files are, and the first of them."""
    listed = [f"size: {[_samples(kind), *kind.shape[-2:]]}, planes: {len(files)} ({_describe(kind)}, e.g. "
              f"{files[0].url})"
              for kind, files in sorted(by_kind.items(), key=lambda item: (-len(item[1]), item[0].shape,
                                                                           str(item[0].dtype)))]
    more = f"; ... ({len(listed)} sizes in all)" if len(listed) > SHOWN else ""
    return "; ".join(listed[:SHOWN]) + more


def _rows(sel: int | slice, n: int) -> tuple[int, int, int | slice]:
    """The rows [lo, hi) of a picture of n rows that hold the selection `sel`, and `sel` as a selection within
    those rows. An index outside the picture raises IndexError, like numpy."""
    if not isinstance(sel, slice):
        k = range(n)[sel]
        return k, k + 1, 0
    r = range(*sel.indices(n))
    if not r:
        return 0, 0, slice(0, 0)
    lo, hi = min(r[0], r[-1]), max(r[0], r[-1]) + 1
    return lo, hi, slice(r.start - lo, r.stop - lo if r.step > 0 else None, r.step)


def _part(fh: BinaryIO, url: str, start: int, n: int) -> bytes:
    fh.seek(start)
    data = fh.read(n)
    if len(data) != n:
        raise OSError(f"{url}: bytes {start}..{start + n} read back as {len(data)} bytes")
    return data


def _decoded(fh: BinaryIO) -> np.ndarray:
    """The file's page as tifffile decodes it, its samples last: (Y, X) or (Y, X, S) as stored."""
    buffered = stdio.BufferedReader(fh, BUFFER)
    try:
        with tifffile.TiffFile(buffered) as tif:
            page = tif.pages[0]
            a = np.asarray(page.asarray())
            return np.moveaxis(a, 0, -1) if page.axes == "SYX" else a
    finally:
        buffered.detach()


class _Stack:
    def __init__(self, io: IO, files: list[_File], kind: _Kind, stacked: bool):
        self._io, self._files, self._kind = io, files, kind
        self.dtype = kind.dtype
        self.axes = ("z" if stacked else "") + ("cyx" if len(kind.shape) == 3 else "yx")
        self.shape = ((len(files),) if stacked else ()) + kind.shape
        self.access = "plane"           # one file per z plane; the rows of a region are what a read costs
        self.voxel_size_nm = None       # TIFF resolution tags describe print size, and one array is many files
        self._last: tuple[int, int, int, np.ndarray] | None = None      # file, rows [lo, hi) and those rows, as read last

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in self.axes if k != "z")
        if "z" not in self.axes:
            return self._region(0, idx)
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._region(range(len(self._files))[sel], idx)      # IndexError when out of range, like numpy
        parts = [self._region(k, idx) for k in range(len(self._files))[sel]]
        if not parts:
            return np.empty((0,) + np.empty(self._kind.shape, self.dtype)[idx].shape, self.dtype)
        return np.stack(parts)

    def _region(self, k: int, idx: tuple[int | slice, ...]) -> np.ndarray:
        """The selection `idx` (over c, y, x or y, x) of file k, read from the rows that hold it."""
        lo, hi, within = _rows(idx[-2], self._kind.shape[-2])
        rows = self._block(k, lo, hi)                   # (rows, X) or (rows, X, S)
        if rows.ndim == 3:
            return np.array(np.moveaxis(rows, 2, 0)[idx[0], within, idx[2]], dtype=self.dtype)
        return np.array(rows[within, idx[1]], dtype=self.dtype)

    def _block(self, k: int, lo: int, hi: int) -> np.ndarray:
        """The picture's rows [lo, hi) of file k, as (rows, X) or (rows, X, S): the picture's top row first and
        its left column first, whatever order the file stores them in."""
        last = self._last
        if last is not None and last[0] == k and last[1] <= lo and hi <= last[2]:
            return last[3][lo - last[1]:hi - last[1]]
        f = self._files[k]
        height, width = self._kind.shape[-2:]
        across = (width,) + ((_samples(self._kind),) if len(self._kind.shape) == 3 else ())
        if hi <= lo:
            return np.empty((0,) + across, self.dtype)
        if f.offset is None:        # compressed, tiled, in separate sample planes, or turned: the whole page
            a = _take(self._io, f.url, _decoded)
            if f.orientation in TURNED:
                a = a.swapaxes(0, 1)
            if a.shape != (height,) + across or a.dtype != self.dtype:
                raise ValueError(f"{f.url}: decoded to {a.dtype} {a.shape} (y, x, samples), its header said "
                                 f"{_describe(self._kind)}")
            held = (0, height)
        else:                       # stored rows, one after another: only those asked for
            first = height - hi if f.orientation in BOTTOM_FIRST else lo
            row = int(np.prod(across)) * self.dtype.itemsize
            data = _take(self._io, f.url, lambda fh: _part(fh, f.url, f.offset + first * row, (hi - lo) * row))
            a = np.frombuffer(data, f.stored).reshape((hi - lo,) + across)
            held = (lo, hi)
        if f.orientation in BOTTOM_FIRST:
            a = a[::-1]
        if f.orientation in RIGHT_FIRST:
            a = a[:, ::-1]
        self._last = (k, *held, a)
        return a[lo - held[0]:hi - held[0]]


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def open_array(src: Source, io: IO) -> Array:
    size, planes, at_once = src.params.get("size"), src.params.get("planes"), src.params.get("at_once", 1)
    if size is not None and not (isinstance(size, (list, tuple)) and len(size) == 3
                                 and all(_whole(n) and n > 0 for n in size)):
        raise ValueError(f"params.size must be [samples, height, width] (samples 1 for a grey file, 3 for RGB; "
                         f"height and width in pixels), got {size!r}; without it the open lists the files' sizes")
    if planes is not None and (not _whole(planes) or planes < 1):
        raise ValueError(f"params.planes must be a positive integer, got {planes!r}")
    if not _whole(at_once) or not 1 <= at_once <= PARALLEL:
        raise ValueError(f"params.at_once must be a number of files from 1 to {PARALLEL}, got {at_once!r}")
    if not src.urls:
        raise ValueError(f"{NAME} needs at least one url")
    urls = [u for url in src.urls for u in io.expand(url)]      # a glob as its files, sorted by name
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    stacked = len(src.urls) > 1 or urls != list(src.urls)       # one plain url is one image, without a z axis

    by_kind: dict[_Kind, list[_File]] = {}
    for f in _measured(io, urls, at_once):
        by_kind.setdefault(f.kind, []).append(f)
    said = f"the {len(urls)} files of the urls" if len(urls) > 1 else urls[0]
    if size is None:
        if len(by_kind) > 1:
            raise ValueError(f"{said} are not of one size, and one array holds files of one size, unpadded; give "
                             f"params.size (and params.planes), one array per size: {_sizes(by_kind)}")
        fits = list(by_kind)
    else:
        fits = [kind for kind in by_kind if [_samples(kind), *kind.shape[-2:]] == list(size)]
        if not fits:
            raise ValueError(f"{'none of ' + said + ' is' if len(urls) > 1 else said + ' is not'} of params.size "
                             f"{list(size)}; {'they are' if len(urls) > 1 else 'it is'}: {_sizes(by_kind)}")
        if len(fits) > 1:
            raise ValueError(f"the files of params.size {list(size)} among {said} are not of one dtype: "
                             f"{_sizes({kind: by_kind[kind] for kind in fits})}. Files that differ in dtype alone "
                             "are not told apart by a param")
    chosen = by_kind[fits[0]]       # in the urls' order
    if planes is not None and len(chosen) != planes:
        raise ValueError(f"{len(chosen)} of {said} are {_describe(fits[0])}, params.planes says {planes}; they "
                         f"are: {_sizes(by_kind)}")
    return _Stack(io, chosen, fits[0], stacked)
