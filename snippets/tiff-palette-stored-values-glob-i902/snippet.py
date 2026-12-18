"""Palette TIFF files that hold ONE plane each, chosen by glob (or listed one by one), one file per z plane, as
zyx: the indices the files store, chosen by value. The colormap is never applied.

A palette file (photometric PALETTE) stores an index per pixel and a ColorMap that says how a viewer shows each
index. Where the indices are classes, the colormap is only their look, and it may turn them round: ImageJ's
inverting grey LUT shows a stored 0 as white and a stored 255 as black. So this snippet returns what is stored and
the binding says which stored values it takes:

- `values` lists every value the files store. A region that holds another raises when it is read, with the values
  of its file, so nothing a file stores is read as a class unseen.
- `keep` names the stored values of the labelled class: their pixels stay as stored and every other pixel is 0.
  Without it the array holds every listed value as stored.
- Without `values`, open decodes a few files spread through the stack and fails with the values they store: the
  pixels of each, how many lie on the border of their plane, and the colour the colormap shows each in. The
  binding's values are chosen from that list, and it says whether a number read elsewhere is a stored value or a
  displayed grey.

`open_array` lists the files and reads the first file's header. `read` reads, of each file it needs, the header
and the rows of the region: by range where the pixels are stored raw in one run, else the strips or tiles that
the region meets. A deflated zip member is staged whole (`io.fetch`), as the zip format makes it.
"""
from typing import NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

LISTED = 12                 # file names an error lists
OFFERED = 40                # stored values an error lists
SURVEY = 5                  # files decoded for the listing of an open without params.values
# what one ImageJ `unit` is in nm; tifffile hands on ImageJ's own escape of the micro sign
UNITS_NM = {"nm": 1.0, "um": 1e3, "micron": 1e3, "microns": 1e3, "\u00b5m": 1e3, "\u03bcm": 1e3, "\\u00b5m": 1e3,
            "mm": 1e6, "cm": 1e7}
READS = ("this snippet reads palette files (photometric PALETTE, with a ColorMap) that hold ONE plane: one page of "
         "one unsigned sample of 8 or 16 bits per pixel, whose series is YX or has only axes of length 1 before YX. "
         "It returns the stored indices and applies no colormap. A grey plane whose samples are intensities "
         "(MINISBLACK) is another snippet's, and so is a stack of several planes in one file")


class _Layout(NamedTuple):
    """What the one page of a file holds."""
    height: int
    width: int
    dtype: np.dtype                 # native byte order
    offset: int | None              # where the pixels start when they are stored raw in one run, rows in order
    colormap: np.ndarray            # (3, entries) of 16 bits: red, green and blue of each stored value
    pixel_nm: tuple[float, float] | None    # (y, x) from the ImageJ calibration, where the file has one

    def offer(self) -> str:
        return f"{self.dtype.name} {self.height}x{self.width} (height x width)"


def _name(url: str) -> str:
    """The file name of a plain or member url: what follows its last `/` (or the `::` of a top-level member)."""
    return url.rsplit("/", 1)[-1].rsplit("::", 1)[-1]


def _some(items: list, limit: int, sep: str = ", ") -> str:
    return sep.join(str(i) for i in items[:limit]) + (f"{sep}... ({len(items)} in all)" if len(items) > limit else "")


def _shown(colormap: np.ndarray, value: int) -> str:
    """How a viewer that applies the colormap shows a stored value: its entry, as 8 bits a colour."""
    if value >= colormap.shape[1]:
        return "no colormap entry"
    r, g, b = (int(c) >> 8 for c in colormap[:, value])
    return f"grey {r}" if r == g == b else f"colour ({r}, {g}, {b})"


def _look(colormap: np.ndarray) -> str:
    """The colormap in a sentence: which way its grey runs, since that decides what a number read elsewhere is."""
    shown = (colormap >> 8).astype(np.int64)
    last = colormap.shape[1] - 1
    ends = f"stored 0 is shown as {_shown(colormap, 0)} and stored {last} as {_shown(colormap, last)}"
    if not ((shown[0] == shown[1]).all() and (shown[1] == shown[2]).all()):
        return f"The colormap of {last + 1} entries holds colours ({ends})"
    step = np.diff(shown[0])
    if step.any() and (step <= 0).all():
        return (f"The colormap of {last + 1} entries is an INVERTING grey LUT: the grey falls as the stored value "
                f"rises ({ends}), so a value read off a display, or from a copy that applied the colormap, is not "
                "the stored one")
    if step.any() and (step >= 0).all():
        return (f"The colormap of {last + 1} entries is a grey LUT that rises with the stored value ({ends}): a "
                "viewer shows a larger stored value brighter")
    return f"The colormap of {last + 1} entries is grey, neither rising nor falling throughout ({ends})"


def _tally(img: np.ndarray) -> dict[int, int]:
    """The values an image stores and the number of pixels of each."""
    counts = np.bincount(img.ravel(), minlength=1)
    return {int(v): int(counts[v]) for v in np.flatnonzero(counts)}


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
    """The layout of a palette file that holds one plane; any other file raises with what tifffile reads in it."""
    page = tif.pages[0]
    several = tif.pages.is_multipage        # the first two IFDs at most: a long stack is not walked
    series = tif.series[0]
    h, w = page.imagelength, page.imagewidth
    lead = tuple(series.shape)[:-2]
    colormap = getattr(page, "colormap", None)
    one = (not several and len(tif.series) == 1 and page.samplesperpixel == 1 and series.axes[-2:] == "YX"
           and tuple(series.shape)[-2:] == (h, w) and all(n == 1 for n in lead))
    palette = (int(page.photometric) == 3 and colormap is not None and page.bitspersample in (8, 16)
               and page.dtype is not None and np.dtype(page.dtype).kind == "u")
    if not (one and palette):
        raise ValueError(
            f"{url}: a TIFF of {'several pages' if several else '1 page'} and {len(tif.series)} series, the first "
            f"with axes {series.axes!r} {tuple(series.shape)}, {page.dtype} samples of {page.bitspersample} bits, "
            f"{page.samplesperpixel} a pixel, photometric {page.photometric!r}, "
            f"{'with' if colormap is not None else 'without'} a ColorMap; {READS}")
    return _Layout(h, w, np.dtype(page.dtype).newbyteorder("="), _raw_offset(page),
                   np.asarray(colormap, np.uint16).reshape(3, -1), _pixel_nm(tif, page))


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
    access = "plane"            # one file per z plane: a region costs its file's header and the rows it spans

    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        self._last: tuple[int, tifffile.TiffFile, _Layout] | None = None    # the last file read, kept open
        self._first: _Layout | None = None
        first = self._file(0)[1]
        self._first = first
        self.shape = (len(urls), first.height, first.width)
        self.dtype = first.dtype
        # y and x as the first file's ImageJ calibration states them (every file read is checked against it); z is
        # the file index, which no file gives a length
        self.voxel_size_nm: dict[str, float] | None = (
            None if first.pixel_nm is None else {"y": first.pixel_nm[0], "x": first.pixel_nm[1]})
        self._values: list[int] = []
        self._listed = np.zeros(0, bool)                # by stored value: is it in params.values
        self._kept: np.ndarray | None = None            # by stored value: itself where kept, else 0

    def __del__(self) -> None:          # the harness never closes arrays; the last file's handle goes with it
        last = getattr(self, "_last", None)
        if last is not None:
            last[1].close()

    def choose(self, values: list[int], keep: list[int] | None) -> None:
        """The stored values the binding lists, and those it keeps."""
        size = 1 << 8 * self.dtype.itemsize
        over = [v for v in values + (keep or []) if v >= size]
        if over:
            raise ValueError(f"params.values and params.keep name stored values, and the files store {self.dtype.name}"
                             f" (0 to {size - 1}): {_some(sorted(set(over)), OFFERED)} cannot be stored")
        self._values = values
        self._listed = np.zeros(size, bool)
        self._listed[values] = True
        if keep is not None:
            self._kept = np.zeros(size, self.dtype)
            self._kept[keep] = keep

    def _file(self, k: int) -> tuple[tifffile.TiffFile, _Layout]:
        """File k opened and checked against the first file; it stays open until another file is read."""
        if self._last is not None and self._last[0] == k:
            return self._last[1], self._last[2]
        if self._last is not None:
            self._last[1].close()
            self._last = None
        url = self._urls[k]
        try:
            try:
                tif = tifffile.TiffFile(self._io.open(url))
            except NeedsFetch:      # a deflated zip member, or a server without Range: stage the whole file
                tif = tifffile.TiffFile(self._io.fetch(url))
        except tifffile.TiffFileError as e:
            raise ValueError(f"{url} is not a TIFF file ({e}); give urls that match the palette TIFF files "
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
        """An array has one shape, one dtype, one meaning of a stored value and one pixel size: a file that differs
        from the first in any of them raises."""
        head = f"{url} differs from the first file {self._urls[0]}"
        if (layout.height, layout.width, layout.dtype) != first[:3]:
            raise ValueError(f"{head}: it is {layout.offer()} and the first is {first.offer()}. The files of one "
                             "array must agree, since an array has one shape and dtype. Give urls that match the "
                             "files of one size, one array per size")
        if layout.colormap.shape != first.colormap.shape:
            raise ValueError(f"{head}: its colormap has {layout.colormap.shape[1]} entries and the first file's "
                             f"{first.colormap.shape[1]}")
        other = np.flatnonzero((layout.colormap != first.colormap).any(axis=0))
        if other.size:
            v = int(other[0])
            raise ValueError(
                f"{head}: their colormaps show {other.size} stored values differently, the lowest of them {v}, "
                f"which is {_shown(layout.colormap, v)} here and {_shown(first.colormap, v)} in the first file. "
                "params.values and params.keep name stored values for every file, and where the colormaps differ "
                "one stored value need not be one class in both: this snippet does not guess. Give urls that match "
                "the files of one colormap")
        a, b = layout.pixel_nm, first.pixel_nm
        if (a is None) != (b is None) or (a is not None and b is not None
                                           and any(abs(p - q) > 1e-6 * q for p, q in zip(a, b))):
            raise ValueError(f"{head}: its ImageJ calibration gives a pixel of {a} nm (y, x) and the first file's "
                             f"{b} nm. The array states one pixel size, the first file's, so the files of one "
                             "array must agree on it")

    def _rows(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0:y1 and columns x0:x1 of file k, as stored."""
        tif, layout = self._file(k)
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

    def _plane(self, k: int) -> np.ndarray:
        return self._rows(k, 0, self.shape[1], 0, self.shape[2])

    def _chosen(self, k: int, block: np.ndarray) -> np.ndarray:
        """A block of file k whose stored values are all listed; with `keep`, those values alone, 0 elsewhere."""
        if not self._listed[block].all():
            found = _tally(self._plane(k))      # the whole file, so that the error says all it stores
            other = sorted(set(found) - set(self._values))
            colormap = self._file(k)[1].colormap
            lines = [f"{v} ({n} pixels, shown as {_shown(colormap, v)})" for v, n in found.items()]
            raise ValueError(
                f"{self._urls[k]} stores {_some(lines, OFFERED)}, and {_some(other, OFFERED)} is not in "
                f"params.values {self._values}. List every value the files store, and in params.keep those that "
                "are the labelled class; an open without params.values lists the values of a few files")
        return block if self._kept is None else self._kept[block]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        zs, rows, cols = (np.atleast_1d(a) for a in asked)
        out = np.empty((len(zs), len(rows), len(cols)), self.dtype)
        if out.size:
            y0, y1, x0, x1 = int(rows.min()), int(rows.max()) + 1, int(cols.min()), int(cols.max()) + 1
            for i, k in enumerate(zs.tolist()):
                out[i] = self._chosen(k, self._rows(k, y0, y1, x0, x1)[np.ix_(rows - y0, cols - x0)])
        return out[tuple(0 if a.ndim == 0 else slice(None) for a in asked)]

    def survey(self) -> str:
        """A few files decoded whole, spread evenly through the stack: the values they store, with the pixels of
        each, how many of them lie on the border of their plane, and the colour the colormap shows each in."""
        n, (h, w) = len(self._urls), self.shape[1:]
        ks = sorted({round(i * (n - 1) / (SURVEY - 1)) for i in range(SURVEY)})
        edge = np.ones((h, w), bool)
        edge[1:-1, 1:-1] = False
        files: dict[int, list[int]] = {}
        pixels: dict[int, int] = {}
        border: dict[int, int] = {}
        for k in ks:
            img = self._plane(k)
            for v, count in _tally(img).items():
                files.setdefault(v, []).append(k)
                pixels[v] = pixels.get(v, 0) + count
            for v, count in _tally(img[edge]).items():
                border[v] = border.get(v, 0) + count
        colormap = self._file(ks[0])[1].colormap
        total, edges = len(ks) * h * w, len(ks) * int(edge.sum())
        lines = [f"{v}: in {len(files[v])} of the {len(ks)} files"
                 + (f" (first in {_name(self._urls[files[v][0]])})" if len(files[v]) < len(ks) else "")
                 + f", {pixels[v]} pixels ({pixels[v] / total:.2%}), {border.get(v, 0)} of the {edges} border "
                   f"pixels, shown as {_shown(colormap, v)}" for v in sorted(pixels)]
        return (f"These are the stored values (the palette indices, no colormap applied) of {len(ks)} of the {n} "
                f"files of {h}x{w}, spread evenly in plane order ({', '.join(_name(self._urls[k]) for k in ks)}), "
                "each with the files and pixels that hold it, how many of them lie on the border of their plane "
                "(the outermost rows and columns: what fills it is usually background) and how a viewer shows it: "
                + _some(lines, OFFERED, "; ") + f". {_look(colormap)}. params.values would be "
                f"{_some(sorted(pixels), OFFERED)} if the other files hold no more: each is checked when it is "
                "read, and a region that holds a value not listed raises with the values of its file")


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
        names = [_name(u) for u in files]
        raise ValueError(f"the urls stand for {len(files)} files ({_some(names, LISTED)}), not params.count {count}: "
                         "the listing changed, or the binding is wrong")
    return files


def _whole_numbers(value: object, what: str) -> list[int]:
    if not (isinstance(value, list) and len(set(value)) == len(value)
            and all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in value)):
        raise ValueError(f"params.{what} must be a list of different whole numbers from 0, the values the files "
                         f"store, got {value!r}")
    return list(value)


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    count = p.get("count")
    values = _whole_numbers(p["values"], "values") if p.get("values") is not None else None
    keep = _whole_numbers(p["keep"], "keep") if p.get("keep") is not None else None
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if not src.urls:
        raise ValueError("no urls: each url is a palette TIFF file or a glob over them, e.g. '<zip url>::masks/*.tif'")
    array = _Planes(io, _files(list(src.urls), io, count))
    if not values:
        # the listing comes before any complaint about keep: both are chosen from it
        raise ValueError(f"params.values is {'missing' if values is None else 'empty'}: it lists every value the "
                         "files store, 0 included, and params.keep those of them that are the labelled class (every "
                         f"other pixel is then 0). {array.survey()}")
    if keep is not None and (not keep or 0 in keep or set(keep) - set(values)):
        raise ValueError(f"params.keep {keep!r} must name some of params.values {values!r}, 0 not among them: the "
                         "stored values whose pixels stay as stored, where every other pixel becomes 0 (so a class "
                         "stored as 0 cannot be kept). An open without params.values lists what the files store")
    array.choose(values, keep)
    return array
