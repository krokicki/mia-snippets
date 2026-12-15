"""Pictures kept as uncompressed 8-bit palette BMP files (one byte per pixel, an index into the file's colour
table), one picture per file, from zip members or directory files chosen by glob (or listed one by one): one file
per z plane, every pixel mapped through its file's own colour table.

- Where the first file's colour table is grey (red = green = blue in every entry), the array is `zyx`: a plane holds
  the grey value of each pixel's table entry, which is the stored index only where the table is the identity.
- Where it has colours, the array is `zcyx` with c = R, G, B.

Nothing is thresholded, scaled or padded: all files of an array have one height and width, and `params.count` pins
their number. `open_array` lists the files and reads the first file's headers and colour table. `read` reads, of
each file it needs, the headers, the colour table and the rows of the region: by range where the file can be read
by range (a stored zip member, a plain url); a deflated member is fetched whole once, and its rows are read from
that copy.
"""
import struct
from typing import BinaryIO, NamedTuple

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BMP = b"BM"
HEADER = 54         # the 14-byte file header and the 40 bytes of a BITMAPINFOHEADER, which later headers start with
SHOWN = 12          # colours, indices and urls an error quotes
FOLDERS = 30        # folders an error lists


class _Layout(NamedTuple):
    """What a file's headers and colour table say."""
    rows: int
    width: int
    bottom_up: bool         # the file's first row is the bottom of the picture (a positive height)
    offset: int             # where the pixel data starts
    stride: int             # bytes of a row: its width padded to a multiple of 4
    table: np.ndarray       # (colours, 3) uint8: R, G, B of each entry
    grey: bool              # every entry of the table has red = green = blue

    def offer(self) -> str:
        kind = "grey" if self.grey else "coloured"
        return f"{self.rows}x{self.width} (height x width) with a {kind} colour table of {len(self.table)} entries"


def _rgb(entry: np.ndarray) -> str:
    return "R, G, B = " + ", ".join(str(int(v)) for v in entry)


def _coloured(table: np.ndarray) -> str:
    """The entries of a colour table that are not grey, for an error."""
    at = np.flatnonzero((table[:, 0] != table[:, 1]) | (table[:, 0] != table[:, 2]))
    shown = "; ".join(f"{int(i)}: {_rgb(table[i])}" for i in at[:SHOWN])
    return f"{len(at)} of its {len(table)} entries are not grey ({shown}{'; ...' if len(at) > SHOWN else ''})"


def _layout(fh: BinaryIO, url: str) -> _Layout:
    """The layout of an uncompressed 8-bit palette BMP, from its headers and colour table; any other file raises
    with what its header says."""
    head = fh.read(HEADER)
    if head[:2] != BMP:
        raise ValueError(f"{url}: not a BMP file (starts {head[:8]!r}); give urls that match the BMP files only")
    if len(head) < HEADER:
        raise ValueError(f"{url}: a BMP of {len(head)} bytes has no complete header")
    offset, size = struct.unpack_from("<II", head, 10)
    if size < 40:
        raise ValueError(f"{url}: a BMP with a header of {size} bytes (an OS/2 bitmap); this snippet reads BMP "
                         "with a BITMAPINFOHEADER or a later header (40 bytes or more)")
    width, height, planes, bits, compression = struct.unpack_from("<iiHHI", head, 18)
    if planes != 1 or bits != 8 or compression != 0 or width <= 0 or height == 0:
        raise ValueError(
            f"{url}: a BMP with header size {size}, {width}x{height} (width x height), {bits} bits per pixel, "
            f"compression {compression}; this snippet reads uncompressed 8-bit palette BMP only (8 bits per "
            "pixel, compression 0 = BI_RGB). A BMP of 24 bits per pixel has no colour table and is read by a "
            "snippet for 24-bit BMP; give urls that match the 8-bit files only, one array per kind of file")
    colours = struct.unpack_from("<I", head, 46)[0] or 256       # 0 stands for all 256
    if colours > 256:
        raise ValueError(f"{url}: an 8-bit BMP that says its colour table has {colours} entries")
    rows, stride, table_at = abs(height), (width + 3) // 4 * 4, 14 + size
    length = fh.seek(0, 2)
    if offset < table_at + 4 * colours or offset + rows * stride > length:
        raise ValueError(f"{url}: BMP pixel data at byte {offset} ({rows} rows of {stride} bytes) does not fit "
                         f"the file's {length} bytes after its headers and colour table "
                         f"({table_at + 4 * colours} bytes)")
    fh.seek(table_at)
    entries = fh.read(4 * colours)                              # B, G, R, 0 per entry
    if len(entries) != 4 * colours:
        raise ValueError(f"{url}: the file ends inside its colour table")
    table = np.frombuffer(entries, np.uint8).reshape(colours, 4)[:, 2::-1]
    grey = bool(((table[:, 0] == table[:, 1]) & (table[:, 0] == table[:, 2])).all())
    return _Layout(rows, width, height > 0, offset, stride, table, grey)


class _Pictures:
    access = "plane"            # one file per z plane; a deflated member is inflated whole whatever the region
    dtype = np.dtype(np.uint8)
    voxel_size_nm = None        # a BMP's pixels per metre are a print size, not the size of a pixel in the sample

    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        self._last: tuple[int, BinaryIO, _Layout] | None = None     # the last file read, kept open
        self._first: _Layout | None = None
        first = self._file(0)[1]
        self._first = first
        self.axes = "zyx" if first.grey else "zcyx"                 # z also for one file
        self.shape = (len(urls), *(() if first.grey else (3,)), first.rows, first.width)

    def __del__(self) -> None:          # the harness never closes arrays; the last file's handle goes with it
        last = getattr(self, "_last", None)
        if last is not None:
            last[1].close()

    def _file(self, k: int) -> tuple[BinaryIO, _Layout]:
        """File k opened and checked against the first file; it stays open until another file is read, so the
        crops and the c planes of one picture read its headers once."""
        if self._last is not None and self._last[0] == k:
            return self._last[1], self._last[2]
        if self._last is not None:
            self._last[1].close()
            self._last = None
        url = self._urls[k]
        fh: BinaryIO | None = None
        try:
            try:
                fh = self._io.open(url)
                layout = _layout(fh, url)
            except NeedsFetch:      # a deflated zip member, or a server without Range: stage the whole file
                if fh is not None:
                    fh.close()
                fh = self._io.fetch(url).open("rb")
                layout = _layout(fh, url)
            first = self._first
            if first is not None and (layout.rows, layout.width) != (first.rows, first.width):
                raise ValueError(f"{url} is {layout.offer()} and the first file {self._urls[0]} is "
                                 f"{first.offer()}: the files of one array must have one height and width, "
                                 "since an array has one shape and nothing is padded or cropped. Give urls "
                                 "that match the files of one size, one array per size")
            if first is not None and first.grey and not layout.grey:
                raise ValueError(f"{url}: {_coloured(layout.table)}, and the first file {self._urls[0]} has a "
                                 "grey colour table, so the array is zyx and has no c axis for this file's "
                                 "colours. Give urls that match the files with coloured tables as an array of "
                                 "their own (zcyx, c = R, G, B); an array whose first file has a coloured table "
                                 "also reads grey files, as three equal channels")
        except KeyError as e:       # a member url that names no member of its zip
            at = _member(url)
            if at < 0:
                raise
            raise ValueError(f"{e.args[0] if e.args else e}. {_offers(url[:at], self._io)}") from None
        except BaseException:
            if fh is not None:
                fh.close()
            raise
        self._last = (k, fh, layout)
        return fh, layout

    def _rows(self, k: int, y0: int, y1: int) -> tuple[np.ndarray, np.ndarray]:
        """Rows y0:y1 of picture k as the stored indices (y1 - y0, width), row 0 the upper one, and the file's
        colour table."""
        fh, layout = self._file(k)
        # a positive height: the file's first row is the bottom of the picture
        start, stop = (layout.rows - y1, layout.rows - y0) if layout.bottom_up else (y0, y1)
        fh.seek(layout.offset + start * layout.stride)
        buf = fh.read((stop - start) * layout.stride)
        if len(buf) != (stop - start) * layout.stride:
            raise ValueError(f"{self._urls[k]}: the file ends inside its pixel data")
        index = np.frombuffer(buf, np.uint8).reshape(stop - start, layout.stride)[:, :layout.width]
        if len(layout.table) < 256 and int(index.max()) >= len(layout.table):
            raise ValueError(f"{self._urls[k]}: a pixel has colour index {int(index.max())}, the file's colour "
                             f"table has {len(layout.table)} entries")
        return (index[::-1] if layout.bottom_up else index), layout.table

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        zs, *cs, rows, cols = (np.atleast_1d(a) for a in asked)
        out = np.empty(tuple(len(np.atleast_1d(a)) for a in asked), self.dtype)
        if out.size:
            y0, y1 = int(rows.min()), int(rows.max()) + 1
            for i, k in enumerate(zs.tolist()):
                index, table = self._rows(k, y0, y1)
                index = index[np.ix_(rows - y0, cols)]
                if cs:      # (rows, columns, the channels asked for) -> c first
                    out[i] = np.moveaxis(table[:, cs[0]][index], -1, 0)
                else:       # a grey table: any of its three samples is the grey value
                    out[i] = table[:, 0][index]
        return out[tuple(0 if a.ndim == 0 else slice(None) for a in asked)]


def _member(url: str) -> int:
    """Where the `::` that splits a url into its zip (or directory) and the member name or glob is; -1 if none."""
    return url.find("::", max(url.find("/", url.find("://") + 3), 0))


def _offers(container: str, io: IO) -> str:
    """What a zip or a directory offers a glob, for an error: its folders that hold .bmp files, with how many and
    the first name of each."""
    names = sorted(n for n in io.list(container) if not n.endswith("/"))
    folders: dict[str, list[str]] = {}
    for n in names:
        if n.lower().endswith(".bmp"):
            folders.setdefault(n.rpartition("/")[0], []).append(n.rpartition("/")[2])
    if not folders:
        shown = ", ".join(repr(n) for n in names[:SHOWN]) + (", ..." if len(names) > SHOWN else "")
        return f"{container} has no file named .bmp among its {len(names)}: {shown}"
    listed = [(f"{folder + '/'!r}" if folder else "(top level)") + f" {len(files)} (e.g. {files[0]!r})"
              for folder, files in list(folders.items())[:FOLDERS]]
    more = f"; ... ({len(folders)} folders in all)" if len(folders) > FOLDERS else ""
    return f"{container} holds .bmp files in these folders: " + "; ".join(listed) + more


def _expand(urls: tuple[str, ...], io: IO, count: int | None) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching files, sorted by name; other urls
    pass through. Binding order is kept across urls. A glob that matches nothing raises with what its zip or
    directory offers, and a number of files other than `count` with the number each url stands for."""
    files: list[str] = []
    found: list[str] = []
    for url in urls:
        try:
            own = io.expand(url)
        except ValueError as e:         # nothing matches the glob: say what there is to match
            at = _member(url)
            if at < 0:
                raise
            try:
                offers = _offers(url[:at], io)
            except ValueError:          # the container cannot be listed either: the first error says why
                raise e from None
            raise ValueError(f"{e}. {offers}") from None
        files += own
        at = _member(url)
        found.append(f"{url[at + 2:]!r} {len(own)}" if at >= 0 else f"{url} 1")
    if len(set(files)) != len(files):
        seen: set[str] = set()
        twice = sorted({u for u in files if u in seen or seen.add(u)})
        raise ValueError(f"the urls (after glob expansion) name {len(twice)} of the files twice, e.g. {twice[0]}; "
                         "the globs of one array must not overlap")
    if count is not None and len(files) != count:
        shown = "; ".join(found[:SHOWN]) + ("; ..." if len(found) > SHOWN else "")
        raise ValueError(f"the urls stand for {len(files)} files, not params.count {count} ({shown}): the listing "
                         "changed, or the binding is wrong")
    return files


def open_array(src: Source, io: IO) -> Array:
    count = src.params.get("count")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if not src.urls:
        raise ValueError("no urls: each url is a BMP file, `<zip url>::<member>`, or a glob over a zip's members "
                         "(`<zip url>::<pattern>`) or a directory's files (`<dir url>/::<pattern>`)")
    return _Pictures(io, _expand(tuple(src.urls), io, count))
