"""Single-page TIFFs chosen by glob from the members of a zip (or from an HTTP directory, or listed one by one),
one file per z plane in plain name order (`zyx`): a grey page (one sample a pixel, photometric MINISBLACK), an RGB
page whose three samples are copies of each other (a grey image saved as RGB), and such an RGB page with an opaque
alpha sample beside them. It is tiff-grey-rgb-zip-glob-i400 with the header an FEI / Thermo Fisher electron
microscope writes into its TIFFs (tag 34682, or 34680) read as well.

Such a microscope saves the scan and, below it in the same page, a data bar: a strip of text (date, detector,
voltage, magnification, working distance, a micron bar, the laboratory's name) that is drawn, not measured. The
header gives the scan's size as [Image] ResolutionX and ResolutionY; the page is as wide and higher by the bar
(943 rows for a scan of 884 in the files this was written for). The array is the scan: the rows below it are not
part of it unless `databar` is 'keep'. The header's [Scan] PixelWidth and PixelHeight, in metres, are the array's
pixel size. A file without the header is its whole page and states no pixel size, as in the snippet before.

As there, the layout is each file's own: a grey page is returned as stored, and an RGB page as the one value its
three colour samples share. An RGB pixel whose samples differ is a colour, which has no such value, and raises; so
does a pixel whose alpha is not opaque. Nothing is averaged or weighted. What the files of one array must share is
the height of what is read (the scan, or the page), width, type and, where the array states one, pixel size.

`open_array` reads the first file's tags; `read` reads, of each file it is asked for, the strips (or tiles) that
hold the rows and columns asked for, and checks the file against the first.
"""
import math
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-grey-rgb-fei-scan-zip-glob-i1079"
BITS = (8, 16, 32, 64)      # whole-byte samples; a 1-bit mask is tiff-zip-member-bilevel-i335's
OFFERED = 40                # folder and extension patterns an error lists before it only counts the rest
ALPHA = (1, 2)              # ExtraSamples values that make a fourth sample an alpha: associated, unassociated
FEI = (34680, 34682)        # the TIFF tags of an FEI header (FEI_SFEG, FEI_HELIOS): ini text, sections of key=value
DATABAR = ("drop", "keep")
PIXEL_SIZE = ("header", "none")
Pixel = tuple[float, float]     # the (height, width) of a pixel in nm
READS = ("one sample a pixel under photometric MINISBLACK (grey, returned as stored), or three samples a pixel "
         "under photometric RGB (returned as the one value the three share), or those three and one alpha "
         "sample (the same, where the alpha is opaque)")


class _Layout(NamedTuple):
    """What the files of one array share. The number of samples is not part of it: it is each file's own. The
    height is that of what is read of a file: its scan, or its page."""
    height: int
    width: int
    dtype: np.dtype

    def __str__(self) -> str:
        return f"{self.dtype} {self.height}x{self.width} (height x width)"


def _choice(params: dict, key: str, choices: tuple[str, ...]) -> str:
    """The value of a param that is one of a few words, the first being the default."""
    value = params.get(key, choices[0])
    if not isinstance(value, str) or value not in choices:
        raise ValueError(f"params.{key} is {value!r}; it is one of {', '.join(map(repr, choices))} "
                         f"(default {choices[0]!r})")
    return value


def _number(section: object, key: str) -> float:
    """A number of one section of the FEI header, nan when the header does not have it."""
    value = section.get(key) if isinstance(section, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return math.nan
    return float(value)


def _scan(page: tifffile.TiffPage, url: str, keep_bar: bool) -> tuple[int, Pixel | None, str]:
    """(the rows of the page that are read, the pixel size its header states or None, the header in words).

    An FEI header names the scan's size as [Image] ResolutionX and ResolutionY: the page is as wide and at least
    as high, the rows below the scan being the data bar, and [Scan] PixelWidth and PixelHeight are the pixel size
    in metres. A header whose size does not fit the page (a picture resized or cut after the microscope wrote it)
    does not say where its data bar is: the file raises, and with `databar: keep` is its whole page without a
    pixel size. A page without the header is read whole."""
    height, width = int(page.imagelength), int(page.imagewidth)
    fei: dict = {}
    for code in FEI:
        value = page.tags.valueof(code)
        if isinstance(value, dict):
            fei.update(value)
    if not fei:
        return height, None, "no FEI header (TIFF tag 34682 or 34680)"
    wide, high = _number(fei.get("Image"), "ResolutionX"), _number(fei.get("Image"), "ResolutionY")
    bar = _number(fei.get("PrivateFei"), "DatabarHeight")
    says = (f"an FEI header with [Image] ResolutionX {wide:g} and ResolutionY {high:g}"
            f"{'' if math.isnan(bar) else f', [PrivateFei] DatabarHeight {bar:g}'}")
    if wide != width or not 0 < high <= height or high != int(high):
        if keep_bar:
            return height, None, says
        raise ValueError(
            f"{url}: the page is {height}x{width} (height x width) and has {says} (nan: not stated). {NAME} "
            "takes the scan to be the page's first ResolutionY rows where the header's ResolutionX is the page's "
            "width and its ResolutionY at most the page's height; this header does not fit the page (a picture "
            "resized or cut after the microscope wrote it), so it does not say which rows are the data bar. "
            "`databar: keep` reads such a file as its whole page, stating no pixel size; look at the picture "
            "before binding it so (a data bar is then part of what is read)")
    dy, dx = _number(fei.get("Scan"), "PixelHeight") * 1e9, _number(fei.get("Scan"), "PixelWidth") * 1e9
    pixel = (dy, dx) if math.isfinite(dy) and math.isfinite(dx) and dy > 0 and dx > 0 else None
    return (height if keep_bar else int(high)), pixel, says


def _nm(pixel: Pixel | None) -> str:
    return "no pixel size" if pixel is None else f"a pixel of {pixel[0]!r} x {pixel[1]!r} nm (height x width)"


def _holds(page: tifffile.TiffPage, pages: int) -> str:
    """What a TIFF holds, for an error: its pages and the first page's layout."""
    samples = page.samplesperpixel
    stored = "" if samples == 1 else (", one plane per sample (planar)" if page.planarconfig == 2
                                      else ", interleaved (chunky)")
    extras = ", ".join(str(int(e)) for e in page.extrasamples)
    extra = f", {len(page.extrasamples)} of them extra (ExtraSamples {extras}; 1 and 2 are alpha)" if extras else ""
    cut = (f"tiles of {page.tilelength}x{page.tilewidth}" if page.is_tiled
           else f"strips of {page.rowsperstrip} row{'s' if page.rowsperstrip != 1 else ''}")
    depth = f", image depth {page.imagedepth}" if page.imagedepth != 1 else ""
    return (f"a TIFF of {pages} page{'s' if pages != 1 else ''}, the first {page.dtype} "
            f"{page.imagelength}x{page.imagewidth} (height x width){depth}, {page.bitspersample} bits a sample, "
            f"{samples} sample{'s' if samples != 1 else ''} a pixel{extra}{stored}, photometric "
            f"{page.photometric.name}, compression {page.compression.name}, in {cut}")


@contextmanager
def _tiff(io: IO, url: str) -> Iterator[tifffile.TiffPage]:
    """The one page of the single-page grey or RGB TIFF at `url`, open for reading; any other file raises, saying
    what it holds. A file that can be read by range is read by range; a deflated zip member (or a server without
    Range) is staged whole."""
    handle: BinaryIO | None = None
    source: BinaryIO | Path
    try:
        handle = source = io.open(url)
    except NeedsFetch:
        source = io.fetch(url)
    try:
        with tifffile.TiffFile(source) as tif:
            pages = len(tif.pages)
            page = tif.pages[0]
            if not isinstance(page, tifffile.TiffPage):
                raise ValueError(f"{url}: the first page of the TIFF has no tags of its own")
            kind = (page.photometric.name, int(page.samplesperpixel), tuple(int(e) for e in page.extrasamples))
            kinds = [("MINISBLACK", 1, ()), ("RGB", 3, ())] + [("RGB", 4, (alpha,)) for alpha in ALPHA]
            if (pages != 1 or page.imagedepth != 1 or page.dtype is None or page.dtype.kind not in "uif"
                    or page.bitspersample not in BITS or kind not in kinds
                    or page.is_subsampled or not page.imagelength or not page.imagewidth):
                raise ValueError(f"{url}: {_holds(page, pages)}. {NAME} reads single-page TIFFs of "
                                 f"{', '.join(map(str, BITS))} bits a sample that hold {READS}, only. A stack of "
                                 "pages is tiff-zip-member's, a 1-bit mask tiff-zip-member-bilevel-i335's, and "
                                 "a colour picture with its samples as a c axis tiff-rgb-zip-sizes-glob-i412's")
            yield page
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url}: tifffile cannot read it as a TIFF ({e}); the urls must stand for TIFFs only, so "
                         "end the glob in the files' extension and anchor it at their folder (a bare '*.tif' "
                         "also matches macOS sidecars such as '__MACOSX/images/._a.tif')") from None
    finally:
        if handle is not None:
            handle.close()


def _dtype(page: tifffile.TiffPage) -> np.dtype:
    return np.dtype(page.dtype).newbyteorder("=")


def _span(sel: int | slice, n: int) -> tuple[int, int, int | slice]:
    """The part [lo, hi) of an axis of length n that `sel` reads, and `sel` restated for that part alone."""
    if not isinstance(sel, slice):
        i = range(n)[sel]           # IndexError when out of range, like numpy
        return i, i + 1, 0
    r = range(n)[sel]
    if not len(r):
        return 0, 0, slice(0, 0)
    lo, hi = min(r[0], r[-1]), max(r[0], r[-1]) + 1
    return lo, hi, slice(r.start - lo, r.stop - lo if r.step > 0 else None, r.step)


def _box(page: tifffile.TiffPage, url: str, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """Rows y0..y1-1 and columns x0..x1-1 of the page as (samples, rows, columns), decoding only the strips or
    tiles that hold them."""
    height, width, dtype = int(page.imagelength), int(page.imagewidth), _dtype(page)     # the page, bar included
    samples = int(page.samplesperpixel)
    planar = samples > 1 and page.planarconfig == 2
    planes, within = (samples, 1) if planar else (1, samples)   # planes of segments, samples inside one segment
    name = "tile" if page.is_tiled else "strip"
    length, across_width = (page.tilelength, page.tilewidth) if page.is_tiled else (page.rowsperstrip, width)
    if length <= 0 or across_width <= 0:
        raise ValueError(f"{url}: the TIFF states {name}s of {length}x{across_width} pixels")
    down, across = -(-height // length), -(-width // across_width)
    expected = down * across * planes
    if len(page.dataoffsets) != expected or len(page.databytecounts) != expected:
        raise ValueError(f"{url}: the TIFF lists {len(page.dataoffsets)} offsets and {len(page.databytecounts)} "
                         f"byte counts of {name}s where its tags make it {expected} ({down} down, {across} across"
                         f"{f', {planes} planes' if planar else ''})")
    out = np.zeros((samples, y1 - y0, x1 - x0), dtype)
    filled = 0
    fh = page.parent.filehandle
    for plane in range(planes):
        for row in range(y0 // length, -(-y1 // length)):
            for col in range(x0 // across_width, -(-x1 // across_width)):
                index = (plane * down + row) * across + col
                count = int(page.databytecounts[index])
                fh.seek(int(page.dataoffsets[index]))
                data = fh.read(count)
                if not count or len(data) != count:
                    raise ValueError(f"{url}: {name} {index} of the TIFF is {count} bytes at offset "
                                     f"{int(page.dataoffsets[index])}, of which the file holds {len(data)}")
                segment, where, _ = page.decode(data, index)
                top, left = row * length, col * across_width
                if (segment is None or tuple(where[:4]) != (plane, 0, top, left) or segment.ndim != 4
                        or segment.shape[3] != within):
                    raise ValueError(f"{url}: {name} {index} of the TIFF decodes to "
                                     f"{None if segment is None else segment.shape} at {tuple(where)}, expected "
                                     f"{within} sample{'s' if within != 1 else ''} a pixel at sample plane "
                                     f"{plane}, row {top}, column {left}")
                part = segment[0, :height - top, :width - left]     # a tile may reach past the image
                a, b = max(top, y0), min(top + part.shape[0], y1)
                c, d = max(left, x0), min(left + part.shape[1], x1)
                piece = np.moveaxis(part[a - top:b - top, c - left:d - left], 2, 0)     # (within, rows, columns)
                out[plane:plane + within, a - y0:b - y0, c - x0:d - x0] = piece
                filled += within * max(b - a, 0) * max(d - c, 0)
    if filled != out.size:
        raise ValueError(f"{url}: the {name}s of the TIFF hold {filled // samples} of the {out.size // samples} "
                         f"pixels of rows {y0}..{y1 - 1}, columns {x0}..{x1 - 1}")
    return out


def _shared(box: np.ndarray, url: str, y0: int, x0: int) -> np.ndarray:
    """(samples, rows, columns) as (rows, columns): a grey page as stored, an RGB page as the value its three
    colour samples share. Pixels whose samples differ raise: they are colours, which have no such value. So do
    pixels of an RGBA page that are not opaque: what they show depends on what lies behind them."""
    if box.shape[0] == 1:
        return box[0]
    where = f"of rows {y0}..{y0 + box.shape[1] - 1}, columns {x0}..{x0 + box.shape[2] - 1}"
    if box.shape[0] == 4:
        alpha, box = box[3], box[:3]
        opaque = np.iinfo(alpha.dtype).max if alpha.dtype.kind in "ui" else 1
        clear = alpha != opaque
        if clear.any():
            raise ValueError(
                f"{url}: the alpha sample of this RGBA page is not opaque at {int(clear.sum())} of the "
                f"{clear.size} pixels {where}: it holds {alpha.min().item()}..{alpha.max().item()} where opaque "
                f"is {opaque}. {NAME} reads an RGB page with an alpha sample only where the alpha is opaque "
                "everywhere and so says nothing; it does not blend a pixel with a background or drop the alpha. "
                "Narrow the glob to leave this file out, or read it in an array of its own: tiff-zip-glob-rgb "
                "with `sample: <k>` gives one of its samples")
    differ = (box[1:] != box[0]).any(axis=0)
    if differ.any():
        row, col = (int(i) for i in np.argwhere(differ)[0])
        ranges = "; ".join(f"sample {s} holds {plane.min().item()}..{plane.max().item()}"
                           for s, plane in enumerate(box))
        raise ValueError(
            f"{url}: the three colour samples of this RGB page differ at {int(differ.sum())} of the {differ.size} "
            f"pixels {where}, first at row {y0 + row}, column {x0 + col} with samples "
            f"{', '.join(str(v.item()) for v in box[:, row, col])} ({ranges}). "
            f"{NAME} returns an RGB page as the one value its three colour samples share, which a grey "
            "image saved as RGB has at every pixel and a colour picture (or a grey one with a coloured scale bar "
            "or overlay) has not; it does not average or pick a sample. Narrow the glob to leave this file out, "
            "or read the colour files in an array of their own: tiff-rgb-zip-sizes-glob-i412 gives the samples "
            "as a c axis, tiff-zip-glob-rgb with `sample: <k>` one of them")
    return box[0]


class _Stack:
    axes = "zyx"                # z is there for one file too: a stack of separate images in name order, not depth
    access = "plane"            # one file per plane; a deflated zip member is staged whole whatever the region

    def __init__(self, io: IO, urls: list[str], layout: _Layout, keep_bar: bool, pixel: Pixel | None):
        self._io, self._urls, self._layout, self._keep_bar, self._pixel = io, urls, layout, keep_bar, pixel
        self.shape = (len(urls), layout.height, layout.width)
        self.dtype = layout.dtype
        # The first file's, from its FEI header; every other file is held to it when `read` reaches it. The
        # resolution tags of such files are a print size and are not read.
        self.voxel_size_nm = None if pixel is None else {"y": pixel[0], "x": pixel[1]}

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z, y, x = (region.get(k, slice(None)) for k in "zyx")
        if not isinstance(z, slice):
            return self._plane(range(len(self._urls))[z], y, x)     # IndexError when out of range, like numpy
        planes = [self._plane(k, y, x) for k in range(len(self._urls))[z]]
        if planes:
            return np.stack(planes)
        blank = np.empty(self.shape[1:], self.dtype)[y, x]          # an empty z range, as numpy
        return np.empty((0, *blank.shape), self.dtype)

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """`[y, x]` of file k as one grey plane; what is read of the file (its scan, or its page) must be of the
        first file's height, width and type, and of its pixel size where the array states one."""
        url = self._urls[k]
        y0, y1, ysel = _span(y, self._layout.height)
        x0, x1, xsel = _span(x, self._layout.width)
        with _tiff(self._io, url) as page:
            rows, pixel, says = _scan(page, url, self._keep_bar)
            if _Layout(rows, int(page.imagewidth), _dtype(page)) != self._layout:
                read = "the whole page is read" if rows == page.imagelength else f"its first {rows} rows are read"
                raise ValueError(f"{url}: {_holds(page, 1)}, with {says}, so {read}; of the array's first file "
                                 f"({self._urls[0]}) {self._layout} is read. The files of one array share the "
                                 "height of what is read, width and type (grey, RGB and RGBA pages may mix, and "
                                 "files with and without a data bar where their scans are of one size; sizes "
                                 "and types may not): narrow the glob to the files of one size and type and "
                                 "bind the others in an array of their own")
            if self._pixel is not None and pixel != self._pixel:
                raise ValueError(f"{url}: the file states {_nm(pixel)} ({says}; [Scan] PixelHeight and PixelWidth "
                                 f"in metres), the array's first file ({self._urls[0]}) {_nm(self._pixel)}. An "
                                 "array states one pixel size, the first file's, and a file of another "
                                 "magnification is not read under it. Bind the files of each pixel size in an "
                                 "array of their own by narrower globs, or set `pixel_size: none`: the array "
                                 "then states no pixel size and holds files of any")
            return _shared(_box(page, url, y0, y1, x0, x1), url, y0, x0)[ysel, xsel]


def _offers(names: list[str]) -> str:
    """What a zip or directory holds, short enough for an error: its files counted by folder and extension."""
    count: Counter[str] = Counter()
    sidecars = 0
    for n in names:
        if n.endswith("/"):
            continue
        if n.startswith("__MACOSX/"):
            sidecars += 1
            continue
        folder, _, base = n.rpartition("/")
        count[f"{folder + '/' if folder else ''}*{'.' + base.rpartition('.')[2] if '.' in base[1:] else ''}"] += 1
    lines = [f"{pattern} ({count[pattern]})" for pattern in sorted(count)]
    more = [f"and {len(lines) - OFFERED} more"] if len(lines) > OFFERED else []
    mac = [f"and {sidecars} macOS sidecars under __MACOSX/, which are not images"] if sidecars else []
    return ", ".join(lines[:OFFERED] + more + mac)


def _files(urls: tuple[str, ...], io: IO) -> list[str]:
    """The array's files in plane order: each url expanded (a glob's files sorted by name as strings), in binding
    order."""
    files: list[str] = []
    for url in urls:
        try:
            files += io.expand(url)
        except ValueError as e:         # a glob that matches nothing: say what there is to match
            container = url.split("::", 1)[0]
            raise ValueError(f"{e}. {container} holds {_offers(io.list(container))}") from None
    if not files:
        raise ValueError(f"{NAME} needs at least one url: a glob over a zip's members such as "
                         "'<zip url>::images/*/*.tif', or the files one by one")
    if len(set(files)) != len(files):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return files


def open_array(src: Source, io: IO) -> Array:
    keep_bar = _choice(src.params, "databar", DATABAR) == "keep"
    stated = _choice(src.params, "pixel_size", PIXEL_SIZE) == "header"
    files = _files(src.urls, io)
    with _tiff(io, files[0]) as page:
        rows, pixel, _ = _scan(page, files[0], keep_bar)
        layout = _Layout(rows, int(page.imagewidth), _dtype(page))
    return _Stack(io, files, layout, keep_bar, pixel if stated else None)
