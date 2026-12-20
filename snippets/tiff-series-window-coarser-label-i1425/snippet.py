"""A window of a volume kept as one single-plane TIFF file per z plane, and a coarser TIFF stack that labels
that window, presented on the window's grid.

What the urls stand for chooses the form, and nothing else does:

- **A series** (two or more files: plain urls, or globs over an HTTP directory index, `<dir url>/::<glob>`),
  each file one grey plane, z the position of a file in the order of the numbers in the names. The array is the
  box `size_zyx` at `offset_zyx` of that volume: array[z, y, x] = file[offset_z + z][offset_y + y, offset_x + x].
- **A stack** (one url, a TIFF with a page per plane), stored coarser than the window it labels by a whole
  number k per axis, k = size_zyx / the stored shape. The array is the stack on the window's grid:
  array[z, y, x] = stored[z // k_z, y // k_y, x // k_x], each stored voxel repeated, never interpolated, and with
  `threshold` 1 where the stored value is at least that and 0 elsewhere.

A raw bound as the series and its label as the stack, with one `size_zyx`, have one shape. Only the planes and
rows a region asks for are read, by byte range.
"""
import re
from io import BytesIO
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-series-window-coarser-label-i1425"
COUNTER = re.compile(r"\d+(?=\D*$)")     # the last run of digits in a file name: its number in the series
HEAD = 1 << 16                           # bytes of a file's start that are tried for its header
STACK_AXES = ("ZYX", "IYX", "QYX")       # what tifffile calls a stack of grey planes


def _open(io: IO, url: str) -> tuple[BinaryIO, bool]:
    """(the file, whether it is read by range). A file its server does not serve in ranges is staged whole."""
    try:
        return io.open(url), True
    except NeedsFetch:
        return open(io.fetch(url), "rb"), False


def _data_offset(page: tifffile.TiffPage | tifffile.TiffFrame, plane_bytes: int) -> int | None:
    """Where a page's pixels start when they are stored plain, in one run of strips in row order; else None."""
    key = page.keyframe
    if key.compression != 1 or key.predictor != 1 or key.fillorder != 1 or key.is_tiled:
        return None
    offsets, counts = page.dataoffsets, page.databytecounts
    if not offsets or len(offsets) != len(counts) or sum(counts) != plane_bytes:
        return None
    if any(o + c != nxt for o, c, nxt in zip(offsets, counts, offsets[1:])):
        return None
    return int(offsets[0])


def _plane_page(tif: tifffile.TiffFile, url: str) -> tuple[tuple[int, int], np.dtype, int | None]:
    """(yx shape, stored dtype with its byte order, data offset or None) of a file that is one grey plane."""
    series = tif.series[0]
    if len(tif.series) != 1 or len(tif.pages) != 1 or series.axes != "YX":
        raise ValueError(f"{url}: tifffile axes {series.axes!r} {tuple(series.shape)}, {len(tif.pages)} page(s); "
                         "each file of the series must be one single-page grey plane (YX)")
    page = tif.pages.first
    stored = np.dtype(page.dtype).newbyteorder(tif.byteorder)
    shape = (int(page.shape[0]), int(page.shape[1]))
    return shape, stored, _data_offset(page, shape[0] * shape[1] * stored.itemsize)


def _indices(region: dict[str, int | slice], shape: tuple[int, ...]) -> tuple[list[np.ndarray], tuple]:
    """Per axis of a zyx array the indices a region asks for, and the cut that drops the axes it gave as one
    index. Anything numpy takes on an axis is taken: stepped, reversed, empty and overlong slices."""
    picked, drop = [], []
    for letter, n in zip("zyx", shape):
        sel = region.get(letter, slice(None))
        if isinstance(sel, slice):
            picked.append(np.arange(n)[sel])
            drop.append(slice(None))
        else:
            picked.append(np.array([range(n)[sel]]))     # IndexError when out of range, as numpy
            drop.append(0)
    return picked, tuple(drop)


def _triple(params: dict, name: str) -> tuple[int, int, int] | None:
    value = params.get(name)
    if value is None:
        return None
    if (not isinstance(value, (list, tuple)) or len(value) != 3
            or any(isinstance(v, bool) or not isinstance(v, int) for v in value)):
        raise ValueError(f"params.{name} must be three whole numbers [z, y, x], got {value!r}")
    return int(value[0]), int(value[1]), int(value[2])


class _Rows:
    """What both forms share: rows of stored planes by byte range, several planes in one call."""

    def __init__(self, io: IO):
        self._io = io
        self._many = getattr(io, "read_many", None)      # absent in a harness pinned before it (SPEC §2)

    def _ranges(self, reads: list[tuple[str, int, int]]) -> list[bytes]:
        if self._many is not None and len(reads) > 1:
            bodies = self._many(reads)
        else:
            bodies = []
            for url, start, end in reads:
                fh, _ = _open(self._io, url)
                with fh:
                    fh.seek(start)
                    bodies.append(fh.read(end - start))
        for (url, start, end), body in zip(reads, bodies):
            if body is None or len(body) != end - start:
                raise ValueError(f"{url}: bytes {start}..{end} of the pixel data are not there "
                                 f"({'no such file' if body is None else f'{len(body)} bytes came'})")
        return bodies


class _Series(_Rows):
    """A box of the volume that a numbered series of single-plane files is."""

    def __init__(self, io: IO, files: list[str], params: dict):
        super().__init__(io)
        self._files = files
        self._layout: dict[int, int | None] = {}        # file index -> data offset, None: decode the page
        fh, self._ranged = _open(io, files[0])
        with tifffile.TiffFile(fh) as tif:
            self._plane, self._stored, self._layout[0] = _plane_page(tif, files[0])
        extent = (len(files), *self._plane)
        size = _triple(params, "size_zyx") or extent
        if any(s < 1 or s > n for s, n in zip(size, extent)):
            raise ValueError(f"params.size_zyx {list(size)} does not fit the series: it is zyx {list(extent)} "
                             f"({len(files)} files of {self._plane[0]} x {self._plane[1]} {self._stored.name})")
        centred = tuple((n - s) // 2 for n, s in zip(extent, size))
        offset = _triple(params, "offset_zyx") or centred
        if any(o < 0 or o + s > n for o, s, n in zip(offset, size, extent)):
            raise ValueError(
                f"params.offset_zyx {list(offset)} with size_zyx {list(size)} leaves the series, which is zyx "
                f"{list(extent)}: offset_zyx may be [0, 0, 0] to {[n - s for n, s in zip(extent, size)]}; "
                f"{list(centred)} centres the window")
        self._offset = offset
        self.axes = "zyx"
        self.shape: tuple[int, ...] = size
        self.dtype = np.dtype(self._stored.name)        # native byte order
        self.voxel_size_nm = None       # a plain TIFF's resolution tags describe print size, not voxels
        self.access = "chunk" if self._ranged and self._layout[0] is not None else "plane"

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        (zi, yi, xi), drop = _indices(region, self.shape)
        out = np.empty((len(zi), len(yi), len(xi)), self.dtype)
        if out.size:
            oz, oy, ox = self._offset
            r0, r1 = oy + int(yi.min()), oy + int(yi.max()) + 1          # the stored rows the box lies in
            rows = self._rows(sorted({oz + int(z) for z in zi}), r0, r1)
            for k, block in rows.items():
                out[zi == k - oz] = block[np.ix_(oy + yi - r0, ox + xi)]
        return out[drop]

    def _rows(self, ks: list[int], r0: int, r1: int) -> dict[int, np.ndarray]:
        """Rows r0..r1 at full width of the files ks, each read once."""
        self._headers([k for k in ks if k not in self._layout])
        row = self._plane[1] * self._stored.itemsize
        plain = [k for k in ks if self._layout[k] is not None] if self._ranged else []
        bodies = self._ranges([(self._files[k], self._layout[k] + r0 * row, self._layout[k] + r1 * row)
                               for k in plain])
        out = {k: np.frombuffer(body, self._stored).reshape(r1 - r0, self._plane[1])
               for k, body in zip(plain, bodies)}
        for k in ks:
            if k not in out:            # a compressed page, or a file staged whole: the plane is decoded
                fh, _ = _open(self._io, self._files[k])
                with tifffile.TiffFile(fh) as tif:
                    out[k] = np.asarray(tif.pages.first.asarray())[r0:r1]
        return out

    def _headers(self, ks: list[int]) -> None:
        """The data offset of each file in ks. Every file is checked against the first: a series whose files
        differ is not one array."""
        heads = self._many([(self._files[k], 0, HEAD) for k in ks]) if self._many and self._ranged else []
        for i, k in enumerate(ks):
            url = self._files[k]
            found = None
            if heads and heads[i] is not None:      # the header in the file's first bytes, as most writers put it
                try:
                    with tifffile.TiffFile(BytesIO(heads[i])) as tif:
                        found = _plane_page(tif, url)
                except Exception:       # it lies further on, or the file is not what it should be: ask the file
                    found = None
            if found is None or found[2] is None:
                fh, _ = _open(self._io, url)
                with tifffile.TiffFile(fh) as tif:
                    found = _plane_page(tif, url)
            if found[0] != self._plane or found[1] != self._stored:
                raise ValueError(
                    f"{url} (file {k} of the series) is {found[1].name} {list(found[0])} and the first file "
                    f"{self._files[0]} is {self._stored.name} {list(self._plane)}: the files of one array must "
                    "agree")
            self._layout[k] = found[2]


class _Stack(_Rows):
    """A TIFF stack, a page per plane, on the grid of a window k times as fine."""

    def __init__(self, io: IO, url: str, params: dict):
        super().__init__(io)
        self._url = url
        fh, self._ranged = _open(io, url)
        self._tif = tifffile.TiffFile(fh)
        series = self._tif.series[0]
        pages = self._tif.pages
        pages.useframes = True          # the pages after the first as offsets only: 750 pages are not 750 parses
        key = pages.first
        said = f"{url}: tifffile axes {series.axes!r} {tuple(series.shape)}, {len(pages)} page(s)"
        if series.axes not in STACK_AXES or len(pages) != series.shape[0] or key.shape != series.shape[1:]:
            raise ValueError(f"{said}; a stack must be grey planes, one page each (ZYX)")
        self._stored_shape = tuple(int(n) for n in series.shape)
        self._stored = np.dtype(key.dtype).newbyteorder(self._tif.byteorder)
        plane_bytes = self._stored_shape[1] * self._stored_shape[2] * self._stored.itemsize
        offsets = [_data_offset(page, plane_bytes) for page in pages]
        self._offsets: list[int] | None = None if None in offsets or not self._ranged else offsets

        size = _triple(params, "size_zyx") or self._stored_shape
        if any(s < n or s % n for s, n in zip(size, self._stored_shape)):
            fits = "; ".join(f"{[n * k for n in self._stored_shape]} (each stored voxel {k} times along each axis)"
                             for k in (2, 3, 4))
            raise ValueError(
                f"params.size_zyx {list(size)} is not a whole multiple of the stack along each axis: {url} "
                f"stores zyx {list(self._stored_shape)} {self._stored.name}, which is the size it has as it is. "
                f"With one factor for all axes the sizes are {fits}; the factor may differ between axes")
        self._k = tuple(s // n for s, n in zip(size, self._stored_shape))
        self._threshold = params.get("threshold")
        if self._threshold is not None and (isinstance(self._threshold, bool)
                                            or not isinstance(self._threshold, (int, float))):
            raise ValueError(f"params.threshold must be a number, got {self._threshold!r}")
        self.axes = "zyx"
        self.shape: tuple[int, ...] = size
        self.dtype = np.dtype(np.uint8) if self._threshold is not None else np.dtype(self._stored.name)
        self.voxel_size_nm = None       # the stored voxel's size is not read; a stack of this kind states none
        self.access = "chunk" if self._offsets is not None else "plane" if self._ranged else "file"

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        (zi, yi, xi), drop = _indices(region, self.shape)
        out = np.empty((len(zi), len(yi), len(xi)), self.dtype)
        if out.size:
            pz, py, px = zi // self._k[0], yi // self._k[1], xi // self._k[2]     # the stored voxel of each
            r0, r1 = int(py.min()), int(py.max()) + 1
            pages = sorted({int(p) for p in pz})
            for p, block in zip(pages, self._rows(pages, r0, r1)):
                cut = block[np.ix_(py - r0, px)]
                out[pz == p] = cut if self._threshold is None else cut >= self._threshold
        return out[drop]

    def _rows(self, pages: list[int], r0: int, r1: int) -> list[np.ndarray]:
        """Rows r0..r1 at full width of the stored pages, each read once."""
        if self._offsets is None:       # compressed pages, or the file staged whole: tifffile decodes the page
            return [np.asarray(self._tif.pages[p].asarray())[r0:r1] for p in pages]
        row = self._stored_shape[2] * self._stored.itemsize
        bodies = self._ranges([(self._url, self._offsets[p] + r0 * row, self._offsets[p] + r1 * row)
                               for p in pages])
        return [np.frombuffer(body, self._stored).reshape(r1 - r0, self._stored_shape[2]) for body in bodies]


def _number(url: str) -> int | None:
    m = COUNTER.search(url, url.rfind("/") + 1)
    return int(m.group()) if m else None


def _series_files(files: list[str], count: int | None) -> list[str]:
    """The files in z order: by the number in each name, which must count up one by one, so that no plane is
    missing and z is a file's number less the first's."""
    numbered = [(_number(f), f) for f in files]
    nameless = [f for n, f in numbered if n is None]
    if nameless:
        raise ValueError(f"{nameless[0]}: no number in the file name to order the series by")
    numbered.sort()
    numbers = [n for n, _ in numbered]
    said = f"the urls stand for {len(files)} files numbered {numbers[0]} to {numbers[-1]}"
    gaps = [(a, b) for a, b in zip(numbers, numbers[1:]) if b != a + 1]
    if gaps:
        a, b = gaps[0]
        what = f"two files have the number {a}" if a == b else f"no file has a number between {a} and {b}"
        raise ValueError(f"{said}, and {what} ({len(gaps)} such place(s)): the numbers must count up one by one, "
                         "since z is the position in the series and a missing plane would shift every later one")
    if count is not None and len(files) != count:
        raise ValueError(f"{said}, params.count says {count}")
    return [f for _, f in numbered]


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    files = [f for url in src.urls for f in io.expand(url)]
    if not files:
        raise ValueError(f"{NAME}: the urls stand for no file")
    members = [f for f in files if "::" in f]
    if members:
        raise ValueError(f"{NAME} reads plain HTTP files, not archive members: {members[0]}")
    count = params.get("count")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int)):
        raise ValueError(f"params.count must be a whole number, got {count!r}")
    if len(files) > 1:
        if params.get("threshold") is not None:
            raise ValueError(
                f"params.threshold is for the stack form (one url, a TIFF stack of labels); these urls stand for "
                f"{len(files)} files, a series, which is presented as it is stored")
        return _Series(io, _series_files(files, count), params)
    for name in ("offset_zyx", "count"):
        if params.get(name) is not None:
            raise ValueError(
                f"params.{name} is for the series form (a file per plane); the one url {files[0]} is read as a "
                "stack, which fills the window that size_zyx names and has no place of its own. Give the "
                "window's place as offset_zyx of the series it is cut from")
    return _Stack(io, files[0], params)
