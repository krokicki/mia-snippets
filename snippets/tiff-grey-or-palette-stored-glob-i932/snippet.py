"""TIFF files that hold ONE plane of whole numbers each, grey (MINISBLACK) or palette (PALETTE) and both kinds in
one folder, chosen by glob (or listed one by one), one file per z plane, as zyx: what the files store.

A folder of label masks saved from ImageJ can mix two kinds of file that hold the same thing. One was saved with a
colour lookup table, which makes it a palette TIFF: a stored index per pixel and a ColorMap that says how a viewer
shows each index. The other was saved without one and is a plain grey TIFF. In both the stored number is the
label id, and the colours are only its look. This snippet returns the stored sample of a grey page and the stored
index of a palette page, in one array, and never applies a colormap.

A palette file is read only where its stored values can stand beside a grey file's samples: its colormap holds
colours, or is a grey scale that does not fall as the stored value rises. An inverting grey LUT (stored 0 shown
white) raises, because a number read off such a file elsewhere may be the displayed grey and not the stored
value, and a grey file beside it would not say which.

`open_array` lists the files and reads the first file's header. `read` reads, of each file it needs, the header
and the rows of the region: by range where the pixels are stored raw in one run, else the strips or tiles that
the region meets. A whole plane is the whole file, and is asked for in one piece. A deflated zip member is staged
whole (`io.fetch`), as the zip format makes it.
"""
from typing import NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

LISTED = 12                 # file names an error lists
RUN = 8 << 20               # a file wanted whole is read through in requests of this size (the transport's piece)
GREY, PALETTE = 1, 3        # the photometric interpretations read: MINISBLACK and PALETTE
# what one ImageJ `unit` is in nm; tifffile hands on ImageJ's own escape of the micro sign
UNITS_NM = {"nm": 1.0, "um": 1e3, "micron": 1e3, "microns": 1e3, "\u00b5m": 1e3, "\u03bcm": 1e3, "\\u00b5m": 1e3,
            "mm": 1e6, "cm": 1e7}
READS = ("this snippet reads files that hold ONE plane of whole numbers: one page of one unsigned sample of 8 or 16 "
         "bits per pixel, whose series is YX or has only axes of length 1 before YX, and which is grey with 0 as "
         "black (photometric MINISBLACK) or a palette file (photometric PALETTE, with a ColorMap). It returns what "
         "is stored, a grey file's samples and a palette file's indices, and applies no colormap. A stack of "
         "several planes in one file, a colour (RGB) picture, a grey scale whose 0 is white (MINISWHITE) and "
         "samples that are signed or real numbers are other snippets'")


class _Layout(NamedTuple):
    """What the one page of a file holds."""
    height: int
    width: int
    dtype: np.dtype                 # native byte order
    offset: int | None              # where the pixels start when they are stored raw in one run, rows in order
    palette: bool                   # a palette file: the samples are indices into a ColorMap (never applied)
    pixel_nm: tuple[float, float] | None    # (y, x) from the ImageJ calibration, where the file has one

    def offer(self) -> str:
        return f"{self.dtype.name} {self.height}x{self.width} (height x width)"


def _name(url: str) -> str:
    """The file name of a plain or member url: what follows its last `/` (or the `::` of a top-level member)."""
    return url.rsplit("/", 1)[-1].rsplit("::", 1)[-1]


def _listed(urls: list[str]) -> str:
    names = [_name(u) for u in urls[:LISTED]]
    return ", ".join(names) + (f", ... ({len(urls)} in all)" if len(urls) > LISTED else "")


def _shown(colormap: np.ndarray, value: int) -> str:
    """How a viewer that applies the colormap shows a stored value: its entry, as 8 bits a colour."""
    r, g, b = (int(c) >> 8 for c in colormap[:, value])
    return f"grey {r}" if r == g == b else f"colour ({r}, {g}, {b})"


def _check_colormap(colormap: np.ndarray, url: str) -> None:
    """A palette file's stored values are read beside a grey file's samples where its colormap holds colours (the
    indices are then names, as label ids are) or is a grey scale that does not fall as the stored value rises
    (what a viewer shows is then the stored value's own order). A grey scale that falls anywhere raises."""
    grey = bool((colormap[0] == colormap[1]).all() and (colormap[1] == colormap[2]).all())
    if not grey or bool((np.diff(colormap[0].astype(np.int64)) >= 0).all()):
        return
    last = colormap.shape[1] - 1
    raise ValueError(
        f"{url}: a palette file whose colormap of {last + 1} entries is a grey scale that falls as the stored value "
        f"rises (stored 0 is shown as {_shown(colormap, 0)} and stored {last} as {_shown(colormap, last)}), an "
        "inverting LUT or one that is not in order. A viewer shows such a file turned round, so a number read off "
        "it elsewhere may be a displayed grey and not a stored value, and this snippet, which returns stored values "
        "and reads grey files beside palette files, would not say which. Bind such files with a snippet that reads "
        "palette indices chosen by value and lists them with their displayed greys")


def _raw_offset(page: tifffile.TiffPage) -> int | None:
    """File offset of the pixel block when it is stored raw in one run, so that rows can be read by range."""
    if page.compression != 1 or page.predictor != 1 or page.fillorder != 1 or page.is_tiled:
        return None
    offsets, counts = page.dataoffsets, page.databytecounts         # strips, in row order
    size = page.imagelength * page.imagewidth * np.dtype(page.dtype).itemsize
    if not offsets or len(offsets) != len(counts) or sum(counts) != size:
        return None
    if any(o + c != nxt for o, c, nxt in zip(offsets, counts, offsets[1:])):
        return None
    return int(offsets[0])


def _pixel_nm(tif: tifffile.TiffFile, page: tifffile.TiffPage) -> tuple[float, float] | None:
    """(y, x) pixel size from an ImageJ calibration: XResolution and YResolution are pixels per `unit`. A TIFF
    without ImageJ's unit states a print resolution at most, which is not a pixel size."""
    unit = (tif.imagej_metadata or {}).get("unit")
    scale = UNITS_NM.get(unit.strip().lower()) if isinstance(unit, str) else None
    if scale is None:
        return None
    size = []
    for name in ("YResolution", "XResolution"):
        tag = page.tags.get(name)
        value = tag.value if tag is not None else None
        if not (isinstance(value, tuple) and len(value) == 2 and value[0] > 0 and value[1] > 0):
            return None
        size.append(scale * value[1] / value[0])
    return size[0], size[1]


def _layout(tif: tifffile.TiffFile, url: str) -> _Layout:
    """The layout of a file that holds one grey or palette plane of unsigned 8- or 16-bit samples; any other file
    raises with what tifffile reads in it."""
    page = tif.pages[0]
    several = tif.pages.is_multipage        # the first two IFDs at most: a long stack is not walked
    series = tif.series[0]
    h, w = page.imagelength, page.imagewidth
    lead = tuple(series.shape)[:-2]
    photometric = int(page.photometric)
    colormap = getattr(page, "colormap", None) if photometric == PALETTE else None
    one = (not several and len(tif.series) == 1 and page.samplesperpixel == 1 and series.axes[-2:] == "YX"
           and tuple(series.shape)[-2:] == (h, w) and all(n == 1 for n in lead))
    whole = (page.dtype is not None and np.dtype(page.dtype).kind == "u" and page.bitspersample in (8, 16)
             and np.dtype(page.dtype).itemsize * 8 == page.bitspersample)
    kind = photometric == GREY or (photometric == PALETTE and colormap is not None)
    if not (one and whole and kind):
        raise ValueError(
            f"{url}: a TIFF of {'several pages' if several else '1 page'} and {len(tif.series)} series, the first "
            f"({series.kind}) with axes {series.axes!r} {tuple(series.shape)}, {page.dtype} samples of "
            f"{page.bitspersample} bits, {page.samplesperpixel} a pixel, photometric {page.photometric!r}"
            + (f", {'with' if colormap is not None else 'without'} a ColorMap" if photometric == PALETTE else "")
            + f"; {READS}")
    if colormap is not None:
        _check_colormap(np.asarray(colormap, np.uint16).reshape(3, -1), url)
    return _Layout(h, w, np.dtype(page.dtype).newbyteorder("="), _raw_offset(page), colormap is not None,
                   _pixel_nm(tif, page))


def _box(page: tifffile.TiffPage, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """Rows y0:y1 and columns x0:x1 of a page: only the strips or tiles that meet the box are read and decoded."""
    out = np.zeros((y1 - y0, x1 - x0), np.dtype(page.dtype).newbyteorder("="))
    fh = page.parent.filehandle
    for i, (offset, count) in enumerate(zip(page.dataoffsets, page.databytecounts)):
        _, (_, _, y, x, _), (_, h, w, _) = page.decode(None, i)     # where segment i lies; nothing is decoded
        ya, yb, xa, xb = max(y, y0), min(y + h, y1), max(x, x0), min(x + w, x1)
        if ya >= yb or xa >= xb or not count:
            continue
        fh.seek(offset)
        seg = page.decode(fh.read(count), i)[0]                     # (1, rows, columns, 1)
        out[ya - y0:yb - y0, xa - x0:xb - x0] = seg[0, ya - y:yb - y, xa - x:xb - x, 0]
    return out


class _Planes:
    axes = "zyx"                # also for one file
    # one file per z plane. The harness reads a plane of this access whole when it is small enough to hold, which
    # is one file in one piece, and searches a whole label plane for an annotation to place a crop on; a larger
    # plane it reads by region, which `read` serves from the rows of the region
    access = "plane"

    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        self._last: tuple[int, tifffile.TiffFile, _Layout] | None = None    # the last file read, kept open
        self._first: _Layout | None = None
        first = self._file(0, False)[1]
        self._first = first
        self.shape = (len(urls), first.height, first.width)
        self.dtype = first.dtype
        # y and x as the first file's ImageJ calibration states them (a file read later that states another size
        # raises); z is the file index, which no file gives a length
        self.voxel_size_nm: dict[str, float] | None = (
            None if first.pixel_nm is None else {"y": first.pixel_nm[0], "x": first.pixel_nm[1]})

    def __del__(self) -> None:          # the harness never closes arrays; the last file's handle goes with it
        last = getattr(self, "_last", None)
        if last is not None:
            last[1].close()

    def _file(self, k: int, whole: bool) -> tuple[tifffile.TiffFile, _Layout]:
        """File k opened and checked against the first file; it stays open until another file is read. With
        `whole`, a file that is not open yet is read through first: its one plane is wanted, which is the file, so
        header and pixels come in one request (kept in the job's block cache) and not in one each."""
        if self._last is not None and self._last[0] == k:
            return self._last[1], self._last[2]
        if self._last is not None:
            self._last[1].close()
            self._last = None
        url = self._urls[k]
        try:
            try:
                fh = self._io.open(url)
                if whole:
                    while fh.read(RUN):
                        pass
                    fh.seek(0)
                tif = tifffile.TiffFile(fh)
            except NeedsFetch:      # a deflated zip member, or a server without Range: stage the whole file
                tif = tifffile.TiffFile(self._io.fetch(url))
        except tifffile.TiffFileError as e:
            raise ValueError(f"{url} is not a TIFF file ({e}); give urls that match the TIFF files of the array "
                             "only") from None
        try:
            layout = _layout(tif, url)
            if self._first is not None:
                self._agree(url, layout, self._first)
        except BaseException:
            tif.close()
            raise
        self._last = (k, tif, layout)
        return tif, layout

    def _agree(self, url: str, layout: _Layout, first: _Layout) -> None:
        """An array has one shape, one dtype and one pixel size: a file that differs from the first in size or
        type, or states another pixel size than the first, raises. Grey and palette files may follow each other."""
        head = f"{url} differs from the first file {self._urls[0]}"
        if (layout.height, layout.width, layout.dtype) != first[:3]:
            raise ValueError(f"{head}: it is {layout.offer()} and the first is {first.offer()}. The files of one "
                             "array must agree, since an array has one shape and dtype. Give urls that match the "
                             "files of one size and type, one array per size and type")
        a, b = layout.pixel_nm, first.pixel_nm
        if a is not None and b is not None and any(abs(p - q) > 1e-6 * q for p, q in zip(a, b)):
            raise ValueError(f"{head}: its ImageJ calibration gives a pixel of {a} nm (y, x) and the first file's "
                             f"{b} nm. The array states one pixel size, the first file's, so the files that state "
                             "one must agree on it. Give urls that match the files of one pixel size")

    def _rows(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0:y1 and columns x0:x1 of file k, as stored."""
        first = self._first
        tif, layout = self._file(k, first is not None and (y0, y1, x0, x1) == (0, first.height, 0, first.width))
        if layout.offset is None:
            return _box(tif.pages[0], y0, y1, x0, x1)
        stored = layout.dtype.newbyteorder(tif.byteorder)
        row = layout.width * stored.itemsize
        fh = tif.filehandle
        fh.seek(layout.offset + y0 * row)
        buf = fh.read((y1 - y0) * row)      # whole rows: the transport reads in 1 MiB blocks, so columns save nothing
        if len(buf) != (y1 - y0) * row:
            raise ValueError(f"{self._urls[k]}: the file ends inside its pixel data")
        return np.frombuffer(buf, stored).reshape(y1 - y0, layout.width)[:, x0:x1].astype(layout.dtype, copy=False)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        zs, rows, cols = (np.atleast_1d(a) for a in asked)
        out = np.empty((len(zs), len(rows), len(cols)), self.dtype)
        if out.size:
            y0, y1, x0, x1 = int(rows.min()), int(rows.max()) + 1, int(cols.min()), int(cols.max()) + 1
            for i, k in enumerate(zs.tolist()):
                out[i] = self._rows(k, y0, y1, x0, x1)[np.ix_(rows - y0, cols - x0)]
        return out[tuple(0 if a.ndim == 0 else slice(None) for a in asked)]


def _files(urls: list[str], io: IO, count: int | None) -> list[str]:
    """The files that the urls stand for, in the urls' order, a glob's files sorted by name."""
    files: list[str] = []
    for url in urls:
        try:
            files += io.expand(url)
        except ValueError as e:     # a glob that matches nothing
            raise ValueError(f"urls: {e}") from None
    if len(set(files)) != len(files):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    if count is not None and len(files) != count:
        raise ValueError(f"the urls stand for {len(files)} files ({_listed(files)}), not params.count {count}: the "
                         "listing changed, or the binding is wrong")
    return files


def open_array(src: Source, io: IO) -> Array:
    count = src.params.get("count")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if not src.urls:
        raise ValueError("no urls: each url is a TIFF file or a glob over them, e.g. '<zip url>::masks/*.tif'")
    return _Planes(io, _files(list(src.urls), io, count))
