"""Grey TIFF files of one page each, chosen by glob from an HTTP directory index or a zip (or listed one by one),
one file per z plane (zyx), where the file's own metadata gives its one page further axes of length 1.

tifffile writes the shape of the array it was given into the ImageDescription, so an image saved from an array
of shape (1, 2044, 2048) is one page of 2044 x 2048 pixels (YX) that tifffile reads back as a 'shaped' series with
axes ZYX (1, 2044, 2048). The file is a single image all the same. This snippet takes the page: a file is read
when it has one page (IFD) with one sample per pixel and its one series is that page with axes of length 1
added, whatever they are called. A file with several pages, with colour samples, or with a series that holds
more values than its page (several images behind one IFD) raises, and the error states the pages and the series.

`params.pair` keeps the files that have a partner by name ending in the same zip or directory (`<stem>.tif` and
`<stem>_mask.tif`) and orders the planes by `<stem>`, so an image array and its mask array hold the same stems
in the same order when one of them has a file the other lacks. `params.count` pins the number of planes.

`open_array` reads the listings and the first file's header. `read` opens the file of each plane it is asked
for. A file of at most WHOLE bytes is read whole, in one request, and the last one is kept: a region of it by
range would be two requests (the header, then the rows) for a quarter or more of its bytes. A longer file whose
pixels are stored uncompressed in one run is read by range, the rows of the region only; any other is decoded
whole.
"""
from io import BytesIO
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
NAMED = 6           # names an error gives of a listing, or of the files without a partner
WHOLE = 8 << 20     # bytes of the longest file read whole: what the harness asks a server for in one request
Run = tuple[int, np.dtype]      # where a file's pixels start, and their dtype as stored (byte order included)


def _container(url: str) -> tuple[str, str | None]:
    """(zip or directory url, member or glob) of a `<container>::<member>` url; (url, None) of a plain one."""
    path = url.find("/", url.find("://") + 3)       # "::" in the path, not in an IPv6 host
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _offer(io: IO, container: str) -> str:
    """What a zip or a directory holds, for an error: the number of its files and the first names."""
    names = [n for n in io.list(container) if not n.endswith("/")]
    return (f"{len(names)} files" + (": " if names else "") + ", ".join(names[:NAMED])
            + (", ..." if len(names) > NAMED else ""))


def _names(urls: list[str]) -> str:
    return ", ".join(u.rsplit("/", 1)[-1] for u in urls[:NAMED]) + (", ..." if len(urls) > NAMED else "")


def _files(src: Source, io: IO, pair: tuple[str, str] | None, count: int | None) -> list[str]:
    """The file url of every plane, in plane order. Without `pair`: each url's files by name, the urls in
    binding order. With it: the files that have a partner, by their url without the ending."""
    if not src.urls:
        raise ValueError("this snippet needs at least one url: a glob over an HTTP directory index "
                         "(`<dir url>/::<glob>`) or over a zip's members (`<zip url>::<glob>`), or a file's url")
    matched: list[str] = []
    lone: list[str] = []            # the matches `pair` leaves out
    keyed: list[tuple[str, str]] = []
    for url in src.urls:
        container, member = _container(url)
        try:
            found = io.expand(url)
        except ValueError as e:     # a glob that matches nothing: say what it had to choose from
            if member is None:
                raise
            raise ValueError(f"{e}; {container} holds {_offer(io, container)}") from e
        matched += found
        if pair is None:
            continue
        this, other = pair
        if member is None:
            raise ValueError(f"params.pair looks for a file's partner in the listing of its zip or directory, "
                             f"which the plain url {url} does not have; write it as a glob url, "
                             "`<dir url>/::<glob>` or `<zip url>::<glob>`, or drop params.pair")
        off = [u for u in found if not u.endswith(this) or u[:-len(this)].endswith(("/", "::"))]
        if off:
            raise ValueError(f"params.pair[0] {this!r} must be the ending of every file {url} stands for, after "
                             f"a stem; {len(off)} of the {len(found)} do not end so, e.g. {off[0]}; {container} "
                             f"holds {_offer(io, container)}")
        present = set(io.expand(f"{container}::*"))     # every file of the container, as `found` names them
        for u in found:
            stem = u[:-len(this)]
            if stem + other in present:
                keyed.append((stem, u))
            else:
                lone.append(u)
    files = matched if pair is None else [u for _, u in sorted(keyed)]
    if len(set(files)) != len(files):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    said = f"the urls stand for {len(matched)} files"
    if pair is not None:
        said += (f", of which {len(files)} have a partner by params.pair {list(pair)}"
                 + (f" and {len(lone)} have none ({_names(lone)})" if lone else ""))
    if not files:
        raise ValueError(f"{said}: params.pair looks for e.g. {matched[0][:-len(pair[0])] + pair[1]} beside "
                         f"{matched[0]}; {_container(src.urls[0])[0]} holds "
                         f"{_offer(io, _container(src.urls[0])[0])}")
    if count is not None and count != len(files):
        raise ValueError(f"params.count is {count}, but {said}; every one of them is a z plane")
    return files


def _run(page: tifffile.TiffPage, byteorder: str) -> Run | None:
    """Where the page's pixels start and their stored dtype, when they are stored raw in one run in row order,
    so that a range of rows is a range of bytes. None otherwise: the page is decoded."""
    dtype = np.dtype(page.dtype)
    if (page.compression != 1 or page.predictor != 1 or page.fillorder != 1 or page.is_tiled
            or dtype.kind not in "iuf" or page.bitspersample != dtype.itemsize * 8):
        return None
    offsets, counts = page.dataoffsets, page.databytecounts      # strips, in row order
    if not offsets or len(offsets) != len(counts) or sum(counts) != int(np.prod(page.shape)) * dtype.itemsize:
        return None
    if any(o + c != nxt for o, c, nxt in zip(offsets, counts, offsets[1:])):
        return None
    return int(offsets[0]), dtype.newbyteorder(byteorder)


def _header(fh: BinaryIO, url: str) -> tuple[tuple[int, int], np.dtype, Run | None]:
    """(height, width), dtype and pixel run of the file's one grey page, from its header. Raises on a file that
    is not one grey page, stating what it holds; nothing is decoded."""
    fh.seek(0)
    magic = fh.read(4)
    if magic not in TIFF:
        raise ValueError(f"{url} is not a TIFF file: " + (f"it starts {magic!r}" if magic else "it is empty")
                         + "; write the glob so that it leaves the file out")
    fh.seek(0)
    try:
        with tifffile.TiffFile(fh) as tif:
            pages, series, page = len(tif.pages), tif.series, tif.pages[0]
            first = series[0] if series else None
            said = (f"{pages} page{'' if pages == 1 else 's'}, the first {page.axes} {tuple(page.shape)} "
                    f"{page.dtype}; {len(series)} series"
                    + (f", the first with tifffile axes {first.axes!r} {tuple(first.shape)}" if first else ""))
            if pages != 1 or len(series) != 1 or page.axes != "YX" or page.dtype is None:
                raise ValueError(f"{url}: {said}. This snippet reads files of one page with one sample per pixel "
                                 "(YX); a file of several pages is a stack and one with samples (YXS) a colour "
                                 "image, which the stack and RGB readers take (tiff-zip-member, "
                                 "tiff-zip-glob-rgb)")
            if [n for n in first.shape if n != 1] != [n for n in page.shape if n != 1]:
                raise ValueError(f"{url}: {said}. The series is not the page with axes of length 1 added: the "
                                 "file's metadata (ImageJ's or tifffile's) describes more than the one page "
                                 "holds, several images behind one IFD, which this snippet does not read")
            dtype = np.dtype(page.dtype)
            run = _run(page, tif.byteorder)
            # a 1-bit page decodes to bool: its stored 0/1 as uint8
            return (page.shape[0], page.shape[1]), np.dtype(np.uint8) if dtype == np.dtype(bool) else dtype, run
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url}: tifffile cannot read this file ({e})") from e


def _length(fh: BinaryIO) -> int:
    return fh.seek(0, 2)


class _Planes:
    """One file per z plane. A plane's file is opened when the plane is read. The last plane that was read whole
    is kept, and of a file read by rows what its header said, so a second region costs the bytes of its rows."""
    voxel_size_nm = None        # the resolution tags of such files are a print size or a placeholder (1/1, no unit)

    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        self._runs: dict[int, Run | None] = {}              # per file whose header was read
        self._last: tuple[int, np.ndarray] | None = None    # the last plane that was read whole
        fh, ranged = self._open(0)
        try:
            self._plane_shape, self.dtype, self._runs[0] = _header(fh, urls[0])
            by_rows = ranged and self._runs[0] is not None and _length(fh) > WHOLE
        finally:
            fh.close()
        self.axes = "zyx" if len(urls) > 1 else "yx"
        self.shape: tuple[int, ...] = ((len(urls),) if len(urls) > 1 else ()) + self._plane_shape
        # rows by range where the first file is longer than WHOLE, stores them raw and is read by range;
        # otherwise any region of a plane costs its whole file (a short file, a compressed page, a deflated
        # zip member)
        self.access = "chunk" if by_rows else "plane"

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if "z" not in self.axes:
            return self._plane(0, y, x)
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._urls))[z], y, x)     # IndexError when out of range, like numpy
        planes = [self._plane(k, y, x) for k in range(len(self._urls))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *self._plane_shape), self.dtype)[:, y, x]
        return np.stack(planes)

    def _open(self, k: int) -> tuple[BinaryIO, bool]:
        """File k, and whether it is read by range (not staged whole)."""
        try:
            return self._io.open(self._urls[k]), True
        except NeedsFetch:      # a deflated zip member, or a server without Range: the whole file
            return open(self._io.fetch(self._urls[k]), "rb"), False

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """Region (y, x) of file k, as a new array."""
        if self._last is not None and self._last[0] == k:
            return np.array(self._last[1][y, x])
        url = self._urls[k]
        fh, ranged = self._open(k)
        try:
            whole = ranged and _length(fh) <= WHOLE
            if whole:       # the header and the pixels in one request, not one each
                fh.seek(0)
                data = fh.read()
                fh.close()
                fh = BytesIO(data)
            if k not in self._runs:
                shape, dtype, run = _header(fh, url)
                if shape != self._plane_shape or dtype != self.dtype:
                    raise ValueError(f"{url}: {dtype} {shape} (height, width) differs from the first file's "
                                     f"{self.dtype} {self._plane_shape} ({self._urls[0]}); the files of one "
                                     "array must agree, so bind files of another size or dtype as an array of "
                                     "their own")
                self._runs[k] = run
            run = self._runs[k]
            if run is not None and not whole:
                return self._rows(fh, run, y, x, url)
            if run is not None:
                plane = self._rows(fh, run, slice(None), slice(None), url)
            else:
                fh.seek(0)
                with tifffile.TiffFile(fh) as tif:
                    plane = np.asarray(tif.pages[0].asarray()).astype(self.dtype, copy=False)
        finally:
            fh.close()
        if plane.shape != self._plane_shape:
            raise ValueError(f"{url}: decoded to {plane.shape}, its header says {self._plane_shape}")
        self._last = (k, plane)
        return np.array(plane[y, x])

    def _rows(self, fh: BinaryIO, run: Run, y: int | slice, x: int | slice, url: str) -> np.ndarray:
        """Region (y, x) of a page stored raw: the bytes of its rows, first to last, and no others."""
        offset, stored = run
        ny, nx = self._plane_shape
        rows = np.arange(ny)[y]             # IndexError for a row outside the page, like numpy
        if rows.size == 0:
            return np.empty((ny, nx), self.dtype)[y, x]
        lo, hi = int(rows.min()), int(rows.max()) + 1
        width = nx * stored.itemsize
        fh.seek(offset + lo * width)
        data = fh.read((hi - lo) * width)
        if len(data) != (hi - lo) * width:
            raise ValueError(f"{url}: the file ends inside its pixel data (rows {lo} to {hi - 1} of {ny} asked "
                             f"for at byte {offset + lo * width}, {len(data)} of {(hi - lo) * width} bytes there)")
        block = np.frombuffer(data, stored).reshape(hi - lo, nx)
        return block[rows - lo, x].astype(self.dtype)       # a copy, in native byte order


def open_array(src: Source, io: IO) -> Array:
    pair, count = src.params.get("pair"), src.params.get("count")
    if pair is not None and not (isinstance(pair, list) and len(pair) == 2 and pair[0] != pair[1]
                                 and all(isinstance(v, str) and v and "/" not in v and "::" not in v for v in pair)):
        raise ValueError("params.pair must be [this, other], two different file name endings such as "
                         f"['.tif', '_mask.tif'] on the images and ['_mask.tif', '.tif'] on the masks, got {pair!r}")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, the number of z planes, got {count!r}")
    return _Planes(io, _files(src, io, (pair[0], pair[1]) if pair else None, count))
