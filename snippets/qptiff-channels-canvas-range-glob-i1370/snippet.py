"""PerkinElmer/Akoya QPTIFF files of differing height and width, one per field of view (inForm component files of
tissue microarray cores), chosen by glob over an HTTP directory index: one file per z plane on a canvas, the
file's full-resolution channel pages as channels, `zcyx`.

A QPTIFF says what each page is in the page's ImageDescription, an XML document `PerkinElmer-QPI-ImageDescription`
with an `ImageType`: the `FullResolution` pages come first, one per channel, each with the channel's `Name`; a
`Thumbnail` (RGB) follows, and in larger files one `ReducedResolution` page per channel. This snippet reads the
FullResolution pages and nothing else of a file. The files of one set differ in more than size: small ones keep
a page in strips of 16 rows, larger ones in tiles of 512x512, and both are read here.

An array has one shape, so every plane is a canvas (height, width): a file's pixels sit unchanged in the centre of
its plane, at row (height - h) // 2 and column (width - w) // 2, and the rest of the plane is 0. That is where
tiff-zip-channel-canvas-glob-i479 places a file, so masks read by it on the same canvas lie on their image.

Nothing is fetched whole. `open_array` lists the directory and reads the header of the FIRST file only when
`params.canvas` is given (the IFDs of these files lie in their first 128 KiB); the other files are checked as
they are read. Without `canvas` it reads the header of every file, side by side, and takes the largest height and
width. `read` asks for the strips or tiles of the channels and rows it is asked for, in one `io.read_many`, and
decodes those.
"""
from collections import OrderedDict
from typing import NamedTuple
from xml.etree import ElementTree

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

HEAD = 1 << 17              # bytes from the start of a file asked for ahead of its IFDs when every file is measured
QPI = "PerkinElmer-QPI-ImageDescription"    # the root of a QPTIFF page's ImageDescription
UNIT_NM = {2: 25.4e6, 3: 1e7}               # TIFF ResolutionUnit: 2 inch, 3 centimetre, in nm
PIXEL_TOLERANCE = 1e-3      # relative difference in pixel size that counts as another pixel size
KEPT = 4                    # files whose headers stay open
OTHERS = ("multi-page TIFFs of one series without QPI descriptions are read on a canvas by "
          "tiff-zip-channel-canvas-glob-i479, and QPTIFFs of one shape by tiff-channels-glob")


class _Kind(NamedTuple):
    """What every file of one array has in common: its channels, sample type and pixel size."""
    names: tuple[str, ...]              # the Name of each FullResolution page, in page order
    dtype: str
    pixel_nm: tuple[float, float] | None        # (y, x)

    def offer(self) -> str:
        names = ", ".join(f"{i} {n!r}" for i, n in enumerate(self.names))
        size = "no pixel size" if self.pixel_nm is None else "pixels of {:.6g} x {:.6g} nm".format(*self.pixel_nm)
        return f"{len(self.names)} channels of {self.dtype} ({names}), {size}"


class _Header(NamedTuple):
    """One file's header: its channel pages, its size and what it must share with the other files."""
    tif: tifffile.TiffFile
    pages: tuple[tifffile.TiffPage, ...]
    height: int
    width: int
    kind: _Kind


def _qpi(page: tifffile.TiffPage) -> ElementTree.Element | None:
    """The QPI description of a page, or None for a page that has none."""
    text = page.description or ""
    if QPI not in text:
        return None
    if text.lstrip().startswith("<?xml"):       # the declaration names utf-16, which the tag's ASCII text is not
        text = text[text.find("?>") + 2:]
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError:
        return None
    return root if root.tag == QPI else None


def _pixel_nm(page: tifffile.TiffPage) -> tuple[float, float] | None:
    """(y, x) pixel size in nm from Y/XResolution, which a QPTIFF defines as the scanner's pixels per unit."""
    unit = UNIT_NM.get(int(page.tags["ResolutionUnit"].value)) if "ResolutionUnit" in page.tags else None
    out = []
    for name in ("YResolution", "XResolution"):
        num, den = page.tags[name].value if name in page.tags else (0, 0)
        if not (unit and num and den):
            return None
        out.append(unit * den / num)
    return out[0], out[1]


def _header(tif: tifffile.TiffFile, url: str) -> _Header:
    """The FullResolution channel pages of an opened file; a file that is not what this snippet reads raises and
    says what it is."""
    first = tif.pages[0]
    if _qpi(first) is None:
        raise ValueError(f"{url} is not a QPTIFF: its first page ({first.imagelength}x{first.imagewidth}, "
                         f"{first.samplesperpixel} sample(s) of {first.dtype}, {len(tif.pages)} page(s) in the file) "
                         f"has no {QPI} as its description. This snippet reads PerkinElmer/Akoya QPTIFFs; {OTHERS}")
    pages: list[tifffile.TiffPage] = []
    names: list[str] = []
    types: list[str] = []
    for i in range(len(tif.pages)):
        page = tif.pages[i]
        root = _qpi(page) if isinstance(page, tifffile.TiffPage) else None
        types.append("no QPI description" if root is None else str(root.findtext("ImageType")))
        if root is None or types[-1] != "FullResolution":
            break
        pages.append(page)
        names.append((root.findtext("Name") or "").strip() or f"unnamed page {i}")
    if not pages:
        raise ValueError(f"{url}: its first page is of ImageType {types[0]!r}, not 'FullResolution'; this snippet "
                         "reads the FullResolution pages that a QPTIFF starts with, one per channel")
    key = pages[0]
    dtype = np.dtype(key.dtype).newbyteorder("=")
    for i, page in enumerate(pages):
        grey = page.samplesperpixel == 1 and int(page.photometric) == 1 and page.imagedepth == 1
        if not grey or dtype.kind not in "uif" or np.dtype(page.dtype) != np.dtype(key.dtype) or (
                page.imagelength, page.imagewidth) != (key.imagelength, key.imagewidth):
            raise ValueError(
                f"{url}: FullResolution page {i} ({names[i]!r}) is {page.imagelength}x{page.imagewidth}, "
                f"{page.samplesperpixel} sample(s) per pixel of {page.dtype}, photometric {page.photometric!r}, "
                f"and page 0 ({names[0]!r}) {key.imagelength}x{key.imagewidth} of {key.dtype}; this snippet reads "
                "QPTIFFs whose FullResolution pages are grey channels of one size and type (fluorescence and "
                "unmixed component files), not the RGB page of a brightfield scan")
    return _Header(tif, tuple(pages), key.imagelength, key.imagewidth, _Kind(tuple(names), dtype.name, _pixel_nm(key)))


class _Canvas:
    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        self._open: OrderedDict[int, _Header] = OrderedDict()   # the last KEPT files read, their headers open
        self._sizes: dict[int, tuple[int, int]] = {}            # (height, width) of each file checked so far
        self._canvas: tuple[int, int] | None = None             # set once it is known; files are checked from then on
        first = self._file(0)
        self._kind = first.kind
        self.axes = "zcyx"
        self.dtype = np.dtype(first.kind.dtype)
        size = first.kind.pixel_nm
        self.voxel_size_nm = None if size is None else {"y": size[0], "x": size[1]}     # z is a stack of images
        # a box costs the strips or tiles it meets; a page stored in one piece is read whole for any box
        self.access = "chunk" if all(len(p.dataoffsets) > 1 for p in first.pages) else "plane"
        self.shape: tuple[int, ...] = ()

    def set_canvas(self, canvas: tuple[int, int] | None) -> None:
        """The canvas the binding gives, or, without one, the largest height and width among the files, every
        file's header being read for it."""
        if canvas is None:
            many = getattr(self._io, "read_many", None)
            if many is not None and len(self._urls) > 1:       # the headers side by side; kept in the job's blocks
                many([(url, 0, HEAD) for url in self._urls])
            sizes = [self._size(k) for k in range(len(self._urls))]
            canvas = (max(h for h, _ in sizes), max(w for _, w in sizes))
        self._canvas = canvas
        for k in list(self._sizes):
            self._fits(k)
        self.shape = (len(self._urls), len(self._kind.names), *canvas)

    # -- headers

    def _file(self, k: int) -> _Header:
        """File k's header, read by range and checked against the first file and the canvas. The last KEPT stay
        open, so the reads of one crop cost one header."""
        if k in self._open:
            self._open.move_to_end(k)
            return self._open[k]
        url = self._urls[k]
        try:
            fh = self._io.open(url)
        except NeedsFetch as e:
            raise ValueError(f"{url} cannot be read by range ({e}); this snippet reads a file's header and the "
                             "strips or tiles under a region by range and takes no file whole") from None
        try:
            tif = tifffile.TiffFile(fh)
        except tifffile.TiffFileError as e:
            fh.close()
            raise ValueError(f"{url} is not a TIFF file ({e}); give urls that match the QPTIFF files only") from None
        try:
            header = _header(tif, url)
            if k and not self._same(header.kind):
                raise ValueError(f"the files of one array must have the same channels, type and pixel size, but "
                                 f"{url} has {header.kind.offer()} and {self._urls[0]} has {self._kind.offer()}; "
                                 "give urls that match the files of one kind")
            self._sizes[k] = (header.height, header.width)
            self._fits(k)
        except BaseException:
            tif.close()
            raise
        self._open[k] = header
        while len(self._open) > KEPT:
            self._open.popitem(last=False)[1].tif.close()
        return header

    def _same(self, kind: _Kind) -> bool:
        """Whether a file's kind is the first file's, its pixel size within PIXEL_TOLERANCE."""
        mine, theirs = self._kind.pixel_nm, kind.pixel_nm
        if (kind.names, kind.dtype) != (self._kind.names, self._kind.dtype) or (mine is None) != (theirs is None):
            return False
        return mine is None or all(abs(a - b) <= PIXEL_TOLERANCE * a for a, b in zip(mine, theirs))

    def _size(self, k: int) -> tuple[int, int]:
        """(height, width) of file k, its header read once."""
        if k not in self._sizes:
            self._file(k)
        return self._sizes[k]

    def _fits(self, k: int) -> None:
        if self._canvas is None:
            return
        (h, w), (H, W) = self._sizes[k], self._canvas
        if h > H or w > W:
            raise ValueError(f"{self._urls[k]}: the image is {h}x{w} (height x width), larger than params.canvas "
                             f"{H}x{W}; nothing is cropped, so give a canvas that holds the largest file, or leave "
                             "params.canvas out once and the snippet measures every file itself (the shape that "
                             "`harness smoke` then reports ends with it)")

    # -- pixels

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        H, W = self.shape[-2:]
        full = dict(zip(self.axes, self.shape))
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = {a: np.arange(full[a])[region.get(a, slice(None))] for a in self.axes}
        zs, cs, rows, cols = (np.atleast_1d(asked[a]) for a in self.axes)
        out = np.zeros((len(zs), len(cs), len(rows), len(cols)), self.dtype)
        for i, k in enumerate(zs.tolist() if out.size else []):
            h, w = self._size(k)            # its header, one range read: a region on the fill reads no pixel
            top, left = (H - h) // 2, (W - w) // 2
            on_y, on_x = (rows >= top) & (rows < top + h), (cols >= left) & (cols < left + w)
            if not (on_y.any() and on_x.any()):
                continue
            ys, xs = rows[on_y] - top, cols[on_x] - left
            y0, x0 = int(ys.min()), int(xs.min())
            box = self._box(k, cs.tolist(), y0, int(ys.max()) + 1, x0, int(xs.max()) + 1)
            out[i][:, np.flatnonzero(on_y)[:, None], np.flatnonzero(on_x)] = box[:, (ys - y0)[:, None], xs - x0]
        return out[tuple(0 if np.ndim(asked[a]) == 0 else slice(None) for a in self.axes)]

    def _box(self, k: int, channels: list[int], y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0:y1 and columns x0:x1 of the given channels of file k, as (channels, rows, columns): the strips
        or tiles that meet the box are asked for together and decoded, and nothing else of the file."""
        url, header = self._urls[k], self._file(k)
        out = np.zeros((len(channels), y1 - y0, x1 - x0), self.dtype)
        wanted: list[tuple[int, tifffile.TiffPage, int, int, int, int, int]] = []
        for j, c in enumerate(channels):
            page = header.pages[c]
            for i, (offset, count) in enumerate(zip(page.dataoffsets, page.databytecounts)):
                _, (_, _, y, x, _), (_, h, w, _) = page.decode(None, i)     # where segment i lies; nothing is decoded
                if count and y < y1 and y + h > y0 and x < x1 and x + w > x0:
                    wanted.append((j, page, i, y, x, offset, count))
        spans = [(url, offset, offset + count) for *_, offset, count in wanted]
        many = getattr(self._io, "read_many", None)       # absent from a harness pinned before it (SPEC 2)
        bodies = many(spans) if many is not None else [self._one(header, start, end) for _, start, end in spans]
        for (j, page, i, y, x, offset, count), data in zip(wanted, bodies):
            if data is None or len(data) != count:
                raise ValueError(f"{url}: channel page {page.index} states {count} bytes at {offset} for its "
                                 f"segment {i}, of which the host gave {0 if data is None else len(data)}")
            seg = page.decode(data, i)[0]       # (1, rows, columns, 1)
            if seg is None:
                continue
            seg = seg[0, :, :, 0]
            ya, yb, xa, xb = max(y, y0), min(y + seg.shape[0], y1), max(x, x0), min(x + seg.shape[1], x1)
            out[j, ya - y0:yb - y0, xa - x0:xb - x0] = seg[ya - y:yb - y, xa - x:xb - x]
        return out

    @staticmethod
    def _one(header: _Header, start: int, end: int) -> bytes:
        """Bytes start:end of an open file, one range read."""
        fh = header.tif.filehandle
        fh.seek(start)
        return fh.read(end - start)


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _files(urls: list[str], io: IO) -> list[str]:
    """The files that urls stand for; a glob that matches nothing, a zip member and a file named twice raise."""
    files: list[str] = []
    for url in urls:
        try:
            files += io.expand(url)
        except ValueError as e:     # a glob that matches nothing
            raise ValueError(f"urls: {e}") from None
    for url in files:
        if url.find("::", url.find("/", url.find("://") + 3)) >= 0:
            raise ValueError(f"{url} is a zip member (or a `<dir url>/::<name>` that is no glob): this snippet reads "
                             "files by range and takes plain urls and `<dir url>/::<glob>`")
    if len(set(files)) != len(files):
        raise ValueError("urls: the urls name a file twice")
    return files


def open_array(src: Source, io: IO) -> Array:
    canvas, suffix = src.params.get("canvas"), src.params.get("suffix")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2
                                   and all(_whole(v) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if suffix is not None and (not isinstance(suffix, str) or not suffix):
        raise ValueError(f"params.suffix must be the end of the file names, such as '_component_data.tif', got "
                         f"{suffix!r}")
    if not src.urls:
        raise ValueError("no urls: each url is a file or a glob over a directory index, e.g. "
                         "'<dir url>/::*_component_data.tif'")
    files = _files(list(src.urls), io)
    if suffix is not None:
        for url in [*src.urls, *files]:
            if not url.endswith(suffix):
                raise ValueError(f"params.suffix {suffix!r} is not the end of {url}; it is what follows an image's "
                                 "name in every url and file, e.g. '_component_data.tif' for "
                                 "'<dir url>/::*_component_data.tif'")
        files.sort(key=lambda url: url[:-len(suffix)])      # by image name, so a raw and its labels agree
    array = _Canvas(io, files)
    array.set_canvas(None if canvas is None else (canvas[0], canvas[1]))
    return array
