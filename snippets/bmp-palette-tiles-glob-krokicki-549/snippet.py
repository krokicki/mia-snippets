"""One uncompressed Windows BMP per file, 8 bits per pixel with a colour table or 24 bits per pixel, from zip
members or directory files chosen by glob (or listed one by one), stacked along z.

What an 8-bit file holds is read from its colour table, never from its name:

- every entry grey (blue = green = red): the file is a grey image, a plane of `zyx` whose values are the greys
  the table gives its pixels (the stored bytes themselves under the usual table, entry i = grey i);
- any entry coloured: each pixel is its entry's colour, a plane of `zcyx` with c = R, G, B.

A 24-bit file is a plane of `zcyx`, c = R, G, B, its stored bytes reordered. Every file of one array must give
the first file's plane (with or without c, height, width); a file that differs raises at `read`, naming both.

`open_array` reads the first file's header and colour table only. `read` reads, of each file it needs, the header
and the stored rows that hold the region: a BMP's rows are stored whole and uncompressed, one after another.
"""
import struct
from pathlib import Path
from typing import BinaryIO, NamedTuple

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

FILE_HEADER = 14        # 'BM', file size, two reserved words, the offset of the pixel data
INFO_MAX = 124          # the longest header read: BITMAPV5HEADER (40 is BITMAPINFOHEADER, 108 BITMAPV4HEADER)
TABLE_MAX = 256         # colour table entries of an 8-bit file, 4 bytes each: blue, green, red, reserved
KEPT = 4096             # headers kept in memory, a few hundred bytes each


class _Bmp(NamedTuple):
    """What one file's header and colour table say."""
    height: int
    width: int
    bits: int                   # 8 or 24
    offset: int                 # of the first stored row
    stride: int                 # bytes of one stored row, padded to a multiple of 4
    bottom_up: bool             # the first stored row is the bottom of the picture (positive header height)
    table: np.ndarray | None    # 8-bit: (entries,) greys of a grey table, or (entries, 3) R, G, B of a coloured one
    identity: bool              # 8-bit: 256 grey entries, entry i = i, so a pixel's stored byte is its value
    what: str                   # for error messages

    @property
    def plane(self) -> tuple[int, ...]:
        """The shape of this file's plane: (Y, X) for a grey file, (3, Y, X) for a colour one."""
        grey = self.table is not None and self.table.ndim == 1
        return (self.height, self.width) if grey else (3, self.height, self.width)


def _parse(fh: BinaryIO, url: str) -> _Bmp:
    """The header and colour table of the BMP `fh`; raises for anything but an uncompressed 8- or 24-bit BMP."""
    fh.seek(0)
    head = fh.read(FILE_HEADER + INFO_MAX + TABLE_MAX * 4)
    if head[:2] != b"BM":
        raise ValueError(f"{url}: not a BMP file (starts {head[:8]!r}); this snippet reads Windows BMP only")
    if len(head) < FILE_HEADER + 40:
        raise ValueError(f"{url}: a BMP of {len(head)} bytes has no complete header")
    offset = struct.unpack_from("<I", head, 10)[0]
    info, width, height, planes, bits, compression = struct.unpack_from("<IiiHHI", head, FILE_HEADER)
    used = struct.unpack_from("<I", head, FILE_HEADER + 32)[0] if info >= 40 else 0
    said = (f"a BMP with header size {info}, {width}x{height} (width x height), {bits} bits per pixel, "
            f"compression {compression}")
    if not 40 <= info <= INFO_MAX or planes != 1 or bits not in (8, 24) or compression != 0 or width <= 0 \
            or height == 0:
        raise ValueError(f"{url}: {said}; this snippet reads uncompressed (BI_RGB, compression 0) BMP of 8 bits "
                         "per pixel with a colour table or of 24 bits per pixel, header size 40 "
                         f"(BITMAPINFOHEADER) to {INFO_MAX}, only")
    table, identity, what = None, False, "24 bits per pixel (B, G, R samples)"
    if bits == 8:
        entries = used or TABLE_MAX         # 0 means the full table
        start = FILE_HEADER + info
        if entries > TABLE_MAX or len(head) < start + entries * 4 or offset < start + entries * 4:
            raise ValueError(f"{url}: {said}, states a colour table of {entries} entries at byte {start}, which "
                             f"does not fit before its pixel data at byte {offset} (an 8-bit file has at most "
                             f"{TABLE_MAX} entries)")
        rgb = np.frombuffer(head, np.uint8, entries * 4, start).reshape(entries, 4)[:, 2::-1]   # B, G, R -> R, G, B
        if (rgb[:, 0] == rgb[:, 1]).all() and (rgb[:, 1] == rgb[:, 2]).all():
            table = rgb[:, 0].copy()
            identity = entries == TABLE_MAX and bool((table == np.arange(TABLE_MAX)).all())
            what = (f"8 bits per pixel with a grey colour table of {entries} entries ("
                    + ("entry i = grey i" if identity else "not entry i = grey i: values are the table's greys") + ")")
        else:
            table = rgb.copy()
            coloured = int(((rgb[:, 0] != rgb[:, 1]) | (rgb[:, 1] != rgb[:, 2])).sum())
            what = (f"8 bits per pixel with a colour table of {entries} entries, {coloured} of them not grey "
                    "(pixels are R, G, B colours)")
    elif offset < FILE_HEADER + info:
        raise ValueError(f"{url}: {said}, states its pixel data at byte {offset}, inside its "
                         f"{FILE_HEADER + info}-byte header")
    rows, stride = abs(height), (width * bits + 31) // 32 * 4
    size = fh.seek(0, 2)
    if offset + rows * stride > size:
        raise ValueError(f"{url}: {said}, needs {rows} rows of {stride} bytes from byte {offset}, which is more "
                         f"than the file's {size} bytes")
    return _Bmp(rows, width, bits, offset, stride, height > 0, table, identity, what)


def _span(sel: int | slice, size: int) -> tuple[int, int, int | slice]:
    """The rows [lo, hi) that hold the selection `sel` of an axis of `size`, and `sel` as an index into them."""
    if not isinstance(sel, slice):
        k = range(size)[sel]            # IndexError when out of range, like numpy
        return k, k + 1, 0
    r = range(size)[sel]
    if not r:
        return 0, 0, slice(0, 0)
    lo = min(r[0], r[-1])
    stop = r.stop - lo
    return lo, max(r[0], r[-1]) + 1, slice(r.start - lo, stop if stop >= 0 else None, r.step)


class _Tiles:
    """File k is plane k: `zyx` when the first file is grey, `zcyx` (c = R, G, B) when it is colour."""
    dtype = np.dtype("uint8")
    access = "plane"            # one file per z plane; a deflated zip member is staged whole before any row is read
    voxel_size_nm = None        # the header's pixels per metre are a print size (96 dpi in the files this was
    #                             written for), not the size of a pixel in the specimen

    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        self._staged: dict[int, Path] = {}      # files that cannot be read by range, staged whole
        self._headers: dict[int, _Bmp] = {}
        with self._file(0) as fh:
            first = self._header(0, fh)
        self._plane_shape = first.plane
        self.axes = "zcyx" if len(first.plane) == 3 else "zyx"
        self.shape = (len(urls), *first.plane)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sel = {a: region.get(a, slice(None)) for a in self.axes}
        z = sel["z"]
        if not isinstance(z, slice):
            return self._plane(range(len(self._urls))[z], sel)      # IndexError when out of range, like numpy
        planes = [self._plane(k, sel) for k in range(len(self._urls))[z]]
        if not planes:          # an empty z range, as numpy
            idx = tuple(sel[a] for a in self.axes[1:])
            return np.empty((0, *np.empty(self._plane_shape, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _file(self, k: int) -> BinaryIO:
        """File k, open for reading: by range where the transport can (a stored zip member, a plain url on a
        server with Range), else staged whole (a deflated member)."""
        if k not in self._staged:
            try:
                return self._io.open(self._urls[k])
            except NeedsFetch:
                self._staged[k] = self._io.fetch(self._urls[k])
        return open(self._staged[k], "rb")

    def _header(self, k: int, fh: BinaryIO) -> _Bmp:
        """File k's header, checked against the first file's plane."""
        if k not in self._headers:
            bmp = _parse(fh, self._urls[k])
            if k and bmp.plane != self._plane_shape:
                raise ValueError(
                    f"{self._urls[k]}: {bmp.what}, {bmp.height}x{bmp.width} (height x width), is a plane of "
                    f"{bmp.plane}, but the first file of the array, {self._urls[0]} ({self._headers[0].what}), "
                    f"is a plane of {self._plane_shape} ((y, x) for a grey file, (3, y, x) for a colour one); "
                    "all files of one array must agree, so bind the files of each kind and size as an array of "
                    "their own")
            if len(self._headers) >= KEPT:
                self._headers = {0: self._headers[0]}       # the first file's stays: the others are checked by it
            self._headers[k] = bmp
        return self._headers[k]

    def _plane(self, k: int, sel: dict[str, int | slice]) -> np.ndarray:
        """The region `sel` (c, y, x) of file k, reading only the stored rows that hold it."""
        with self._file(k) as fh:
            bmp = self._header(k, fh)
            lo, hi, y = _span(sel["y"], bmp.height)
            first = bmp.height - hi if bmp.bottom_up else lo        # the stored row the rows [lo, hi) start at
            fh.seek(bmp.offset + first * bmp.stride)
            data = fh.read((hi - lo) * bmp.stride)
        if len(data) != (hi - lo) * bmp.stride:
            raise ValueError(f"{self._urls[k]}: read {len(data)} of the {(hi - lo) * bmp.stride} bytes of stored "
                             f"rows {first} to {first + hi - lo}")
        rows = np.frombuffer(data, np.uint8).reshape(hi - lo, bmp.stride)
        if bmp.bottom_up:
            rows = rows[::-1]
        x = sel["x"]
        if bmp.bits == 24:      # (rows, X, 3) stored B, G, R -> (3, rows, x) as R, G, B
            a = np.moveaxis(rows[:, :bmp.width * 3].reshape(hi - lo, bmp.width, 3)[:, :, ::-1], 2, 0)
            return np.array(a[sel["c"], y, x], order="C")       # a copy, not a view of the bytes read
        a = rows[:, :bmp.width][y, x]       # the pixels' stored bytes: indices into the colour table
        if bmp.identity:
            return np.array(a, order="C")
        if a.size and int(a.max()) >= len(bmp.table):
            raise ValueError(f"{self._urls[k]}: a pixel holds {int(a.max())}, but the file's colour table has "
                             f"{len(bmp.table)} entries, so the pixel has no value")
        if bmp.table.ndim == 1:
            return np.array(bmp.table[a], order="C")
        return np.array(np.moveaxis(bmp.table[a], -1, 0)[sel["c"]], order="C")      # (..., 3) -> (3, ...)[c]


def _expand(urls: tuple[str, ...], io: IO) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching files, sorted by name; other urls
    pass through. Binding order is kept across urls."""
    out = [u for url in urls for u in io.expand(url)]
    if not out:
        raise ValueError("no urls: each url names a BMP file, a zip member, or a glob over a zip's members or an "
                         "HTTP directory")
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return out


def open_array(src: Source, io: IO) -> Array:
    return _Tiles(io, _expand(src.urls, io))
