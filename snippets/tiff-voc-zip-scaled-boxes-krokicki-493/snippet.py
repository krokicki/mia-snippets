"""Single-page TIFF images in one folder of a zip and the Pascal VOC XML (labelImg) of each image's file name in
another, whose `<size>` and box corners may be on a coarser or finer grid than the image: one image per z plane,
and its `<object>` boxes scaled onto the image's grid and rasterised on the same plane.

The urls are member globs of one zip (`<zip>::<glob>`), so each file is read by itself and the zip never whole.
An array without `params.boxes` is the images (grey `zyx`, or `zcyx` with the samples as c); its
`params.annotations`, a pattern over the zip's member names, keeps only the images that have an XML of their
file name. An array with `params.boxes` is the boxes of the XMLs its urls match, on the grid of the images that
`params.images` matches. Both take the file names that have an image and an XML, sorted, as their z planes, so
an image array and a box array that name each other's files hold the same file in the same plane.

A box is scaled by image size / `<size>`, read from the files. Where the two sides of `<size>` give different
factors (a `<size>` of 1080x540 beside a 1080x1080 image) `params.scale_by` names the side that counts; without
it such a set raises with what the files state. A box that reaches past the image is cut to it.

`open_array` reads the zip's directory and the first image's header; for boxes also every XML. `read` decodes
the strips of the images it is asked for.
"""
from collections import Counter
from fnmatch import fnmatchcase
from fractions import Fraction
from io import BufferedReader, RawIOBase
from math import ceil, floor
from pathlib import Path
from typing import BinaryIO
from xml.etree import ElementTree
from zipfile import ZipFile

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
SIDES = ("height", "width")
GLOB_CHARS = "*?["
SHOWN = 40              # names, patterns, sizes or classes listed in an error before it is cut
XML_MAX = 1 << 24       # bytes of the longest XML that is parsed

# class name, then the corners as the XML gives them, in the frame of its <size>: xmin, ymin, xmax, ymax
Corners = tuple[str, Fraction, Fraction, Fraction, Fraction]
# class name, then the pixels painted on the image grid: columns [x0, x1) and rows [y0, y1)
Box = tuple[str, int, int, int, int]


def _split(url: str) -> tuple[str, str | None]:
    """A url as (file url, zip member or None): the member is what follows `::` after the host."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return (url, None) if at < 0 else (url[:at], url[at + 2:])


def _stem(name: str) -> str:
    """A member's file name without its folder and extension: `a/brightfield/f01.tiff` and `a/trainval/f01.xml`
    both give f01."""
    base = name.rpartition("/")[2]
    stem, dot, _ = base.rpartition(".")
    return stem if dot and stem else base


def _cut(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _offers(names: list[str]) -> str:
    """What the zip holds, as patterns a binding can use: one per folder and extension, with its file count."""
    count: Counter[str] = Counter()
    for name in names:
        folder, slash, base = name.rpartition("/")
        ext = base.rpartition(".")[2] if "." in base[1:] else ""
        count[f"{folder}{slash}*" + (f".{ext}" if ext else "")] += 1
    return _cut([f"'{pattern}' ({n})" for pattern, n in sorted(count.items())])


def _by_stem(members: list[str], said: str, zip_url: str, names: list[str]) -> dict[str, str]:
    """Members by file name. Two members of one name raise: the planes are told apart by file name."""
    by_stem: dict[str, str] = {}
    for name in sorted(members):
        if _stem(name) in by_stem:
            raise ValueError(f"{said} match two files named {_stem(name)!r} ({by_stem[_stem(name)]}, {name}); a "
                             "plane is the image and the XML of one file name, so one array holds one folder of "
                             f"each. {zip_url} holds: {_offers(names)}")
        by_stem[_stem(name)] = name
    return by_stem


def _own(urls: tuple[str, ...], io: IO) -> tuple[str, list[str]]:
    """The zip the urls lie in and the members they stand for (each url a member or a member glob of that zip)."""
    zips, members = set(), []
    for url in urls:
        zip_url, member = _split(url)
        if member is None:
            raise ValueError(f"{url} is not a zip member: this snippet takes `<zip url>::<member or glob>` urls, "
                             "the images for an image array and the XMLs for a box array, and reads each member "
                             "by itself")
        zips.add(zip_url)
        members += [_split(u)[1] for u in io.expand(url)]       # raises when a glob matches nothing
    if len(zips) != 1:
        raise ValueError(f"the urls lie in {len(zips)} zips ({_cut(sorted(zips))}); the images and their XMLs are "
                         "paired inside one zip, so one array takes the urls of one")
    if len(set(members)) != len(members):
        raise ValueError("the urls (after glob expansion) name the same member twice")
    return zips.pop(), members


def _partner(names: list[str], pattern: object, param: str, what: str, zip_url: str) -> list[str]:
    """The members of the zip that `pattern` matches. A missing pattern, a url in its place and one that matches
    nothing raise, naming what the zip holds."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"params.{param} is required here: an fnmatch pattern over the zip's member names for "
                         f"{what}. {zip_url} holds: {_offers(names)}")
    if "::" in pattern or "://" in pattern:
        raise ValueError(f"params.{param} {pattern!r} is a url; it is a pattern over the member names of the "
                         f"urls' zip, without `<zip url>::`. {zip_url} holds: {_offers(names)}")
    found = [n for n in names if fnmatchcase(n, pattern)]
    if not found:
        raise ValueError(f"params.{param} {pattern!r} matches no member of {zip_url}, which holds: "
                         f"{_offers(names)}")
    return found


def _planes(images: dict[str, str], xmls: dict[str, str], zip_url: str, names: list[str]) -> list[str]:
    """The file names that are planes, sorted: those with an image and an XML. An image without XML is left out
    (it has no boxes to pair with); an XML without image raises, as boxes with no pixels under them point to
    patterns that do not belong together."""
    lone = sorted(set(xmls) - set(images))
    if lone:
        raise ValueError(f"{zip_url}: {len(lone)} of {len(xmls)} XMLs have no image of their file name among the "
                         f"{len(images)} images ({_cut(lone)}). A plane is an image and the XML of its name; an "
                         "image without XML is left out, but an XML without image has no pixels to lie on. Give "
                         f"patterns that belong together. The zip holds: {_offers(names)}")
    stems = sorted(set(images) & set(xmls))
    if not stems:      # cannot happen while every XML has an image and a pattern matches a file
        raise ValueError(f"{zip_url}: no file name has both an image and an XML")
    return stems


def _source(io: IO, url: str) -> BinaryIO | Path:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated member: this one member is staged whole
        return io.fetch(url)


class _Xmls:
    """The bytes of the zip's XMLs.

    A member that `io.open` hands out is read through it: a stored one, or one that a fetch extracted for a job
    without network. A deflated one would be a request each through `io.fetch`, and a host that limits requests
    makes that minutes for a thousand small XMLs (figshare answers 429 after about a hundred a minute). Those
    are read through the zip's own range file instead, in the 1 MiB blocks `io` keeps, where a folder of XMLs is
    a few blocks; zipfile inflates each member and checks its CRC. The images are not read this way: each is
    one `io.fetch` of its member, when `read` asks for it."""

    def __init__(self, io: IO, zip_url: str):
        self._io, self._zip_url = io, zip_url
        self._zip: ZipFile | None = None

    def read(self, member: str) -> bytes:
        url = f"{self._zip_url}::{member}"
        try:
            with self._io.open(url) as fh:
                data = fh.read(XML_MAX + 1)
        except NeedsFetch:
            if self._zip is None:
                try:
                    raw = self._io.open(self._zip_url)
                except NeedsFetch:      # the zip itself cannot be read by range: the member, as `io` gets it
                    path = self._io.fetch(url)
                    self._checked(path.stat().st_size, url)
                    return path.read_bytes()
                # zipfile reads a member in many small pieces; one buffer of a block serves a run of small members
                self._zip = ZipFile(BufferedReader(raw, 1 << 20) if isinstance(raw, RawIOBase) else raw)
            self._checked(self._zip.getinfo(member).file_size, url)      # before it is inflated
            data = self._zip.read(member)
        self._checked(len(data), url)
        return data

    @staticmethod
    def _checked(size: int, url: str) -> None:
        if size > XML_MAX:
            raise ValueError(f"{url}: more than the {XML_MAX} bytes this snippet reads of one XML")

    def close(self) -> None:
        if self._zip is not None:
            self._zip.close()       # leaves the range file to `io`; the directory's entries are let go
            self._zip = None


def _page(tif: tifffile.TiffFile, url: str) -> tifffile.TiffPage:
    """The one page of a single-page grey (YX) or interleaved colour (YXS) TIFF."""
    series = tif.series[0]
    if len(tif.pages) != 1 or len(tif.series) != 1 or series.axes not in ("YX", "YXS"):
        raise ValueError(f"{url}: tifffile axes {series.axes!r} {tuple(series.shape)} in {len(tif.pages)} pages and "
                         f"{len(tif.series)} series; this snippet reads single-page YX or YXS TIFFs only")
    page = tif.pages[0]
    if page.photometric == tifffile.PHOTOMETRIC.PALETTE:
        raise ValueError(f"{url}: a palette (colour-mapped) TIFF; its values are colour indices, not intensities")
    return page


def _open_tiff(io: IO, url: str) -> tifffile.TiffFile:
    try:
        return tifffile.TiffFile(_source(io, url))
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url} is not a TIFF ({e}); an image array's urls (and a box array's params.images) "
                         "match the TIFF images") from None


def _number(node: ElementTree.Element | None, tag: str, name: str) -> Fraction:
    """A number of the XML as it is written (12, 12.5, 1e2), exactly."""
    text = node.findtext(tag) if node is not None else None
    try:
        return Fraction((text or "").strip())
    except (ValueError, ZeroDivisionError):
        raise ValueError(f"{name}: <{tag}> is missing or not a number: {text!r}") from None


def _voc(data: bytes, name: str) -> tuple[tuple[int, int], list[Corners]]:
    """(height, width) from <size> and the <object> boxes of a Pascal VOC annotation, in file order."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{name}: XML with a DOCTYPE or entity declaration is refused")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{name}: not an XML file ({e}); a box array's urls (and an image array's "
                         "params.annotations) match the Pascal VOC XMLs") from None
    if root.tag != "annotation":
        raise ValueError(f"{name}: root element <{root.tag}>, not a Pascal VOC <annotation>")
    size = root.find("size")
    ny, nx = _number(size, "height", name), _number(size, "width", name)
    if ny <= 0 or nx <= 0 or ny.denominator != 1 or nx.denominator != 1:
        raise ValueError(f"{name}: <size> {nx}x{ny} (width x height) is not an image size")
    boxes: list[Corners] = []
    for obj in root.findall("object"):
        label = (obj.findtext("name") or "").strip()
        if not label:
            raise ValueError(f"{name}: object {len(boxes) + 1} has no <name>")
        bb = obj.find("bndbox")
        xmin, ymin, xmax, ymax = (_number(bb, t, name) for t in ("xmin", "ymin", "xmax", "ymax"))
        if xmax <= xmin or ymax <= ymin:
            raise ValueError(f"{name}: box {len(boxes) + 1} ({label!r}, x {float(xmin):g}..{float(xmax):g}, "
                             f"y {float(ymin):g}..{float(ymax):g}) has no area")
        boxes.append((label, xmin, ymin, xmax, ymax))
    return (int(ny), int(nx)), boxes


def _factor(size: tuple[int, int], image: tuple[int, int], scale_by: str | None) -> Fraction | None:
    """What a corner of an XML with this <size> (height, width) is multiplied by to lie on the image (height,
    width): image side / <size> side, of the side `scale_by` names, for both axes. Without `scale_by` the two
    sides must give one factor; None when they do not."""
    by = {"height": Fraction(image[0], size[0]), "width": Fraction(image[1], size[1])}
    if scale_by is not None:
        return by[scale_by]
    return by["height"] if by["height"] == by["width"] else None


def _place(corners: list[Corners], factor: Fraction, image: tuple[int, int], name: str) -> list[Box]:
    """The boxes on the image grid. A corner is a position in 0-based coordinates of the XML's frame, pixel
    (y, x) being the unit square from (x, y) to (x + 1, y + 1); scaled by `factor` it is a position on the image,
    and a box is every image pixel it touches: xmin and ymin are floored, xmax and ymax ceiled (with whole
    corners and a whole factor, columns [xmin * f, xmax * f) and rows [ymin * f, ymax * f)). The part of a box
    beyond an edge of the image is cut. A box with no pixel left raises."""
    ny, nx = image
    boxes: list[Box] = []
    for i, (label, xmin, ymin, xmax, ymax) in enumerate(corners):
        x0, y0 = max(floor(xmin * factor), 0), max(floor(ymin * factor), 0)
        x1, y1 = min(ceil(xmax * factor), nx), min(ceil(ymax * factor), ny)
        if x0 >= x1 or y0 >= y1:
            raise ValueError(f"{name}: box {i + 1} ({label!r}, x {float(xmin):g}..{float(xmax):g}, "
                             f"y {float(ymin):g}..{float(ymax):g}), scaled by {_ratio(factor)}, lies outside the "
                             f"{nx}x{ny} (width x height) image; if that factor is wrong, params.scale_by "
                             f"chooses the side of <size> it is taken from ({' or '.join(SIDES)})")
        boxes.append((label, x0, y0, x1, y1))
    return boxes


def _ratio(f: Fraction) -> str:
    return str(f.numerator) if f.denominator == 1 else f"{f.numerator}/{f.denominator} ({float(f):.4g})"


def _relative(rows: range, first: int) -> slice:
    """The rows `rows` (of the image) as a slice of a block that starts at row `first`."""
    stop = rows.start - first + len(rows) * rows.step
    return slice(rows.start - first, stop if stop >= 0 else None, rows.step)


class _Stack:
    """One file per z plane."""
    access = "plane"            # a region costs its file: every member is deflated or one strip in the example
    voxel_size_nm = None        # the TIFF resolution tags are a print size, and VOC XML has none

    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def _rows(self, k: int, lo: int, hi: int) -> tuple[np.ndarray, int]:
        """Rows of plane k that hold [lo, hi), as ([c,] rows, x), and the number of the first of them."""
        raise NotImplementedError

    def _part(self, k: int, region: dict[str, int | slice]) -> np.ndarray:
        """The region's part of plane k: ([c,] y, x) without the axes the region gives as a number."""
        ny = self.shape[-2]
        y = region.get("y", slice(None))
        rows = range(ny)[y] if isinstance(y, slice) else range(range(ny)[y], range(ny)[y] + 1)
        rest = tuple(region.get(a, slice(None)) for a in self.axes[1:-2])      # (c,) or ()
        x = region.get("x", slice(None))
        if not rows:
            return np.empty((*self.shape[1:-2], 0, self.shape[-1]), self.dtype)[(*rest, slice(None), x)]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        block, first = self._rows(k, lo, hi)
        within = _relative(rows, first) if isinstance(y, slice) else rows[0] - first
        return block[(*rest, within, x)].copy()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._part(range(self.shape[0])[z], region)      # IndexError when out of range, like numpy
        planes = [self._part(k, region) for k in range(self.shape[0])[z]]
        if not planes:      # an empty z range, as numpy
            idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)


class _Images(_Stack):
    """The TIFFs: (Y, X) per plane for grey files, (S, Y, X) for colour ones (c = the samples, in file order)."""

    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        self._last: tuple[int, int, np.ndarray] | None = None       # plane, first row, the rows decoded last
        with _open_tiff(io, urls[0]) as tif:
            page = _page(tif, urls[0])
            self._file_shape, self.dtype = tuple(page.shape), np.dtype(page.dtype)
        ny, nx, *samples = self._file_shape
        self.axes = "zcyx" if samples else "zyx"
        self.shape = (len(urls), *samples, ny, nx)

    def _rows(self, k: int, lo: int, hi: int) -> tuple[np.ndarray, int]:
        if self._last is not None and self._last[0] == k and self._last[1] <= lo \
                and hi <= self._last[1] + self._last[2].shape[-2]:
            return self._last[2], self._last[1]     # the c planes of one image are read in turn: decoded once
        url = self._urls[k]
        with _open_tiff(self._io, url) as tif:
            page = _page(tif, url)
            if tuple(page.shape) != self._file_shape or np.dtype(page.dtype) != self.dtype:
                raise ValueError(f"{url}: {page.dtype} {tuple(page.shape)} differs from the first image's "
                                 f"{self.dtype} {self._file_shape}; all images of one array must agree, bind "
                                 "the others as another array")
            block, first = self._strips(tif, page, lo, hi)
        block = block.reshape(-1, *self._file_shape[1:]).astype(self.dtype, copy=False)     # native byte order
        block = np.ascontiguousarray(np.moveaxis(block, 2, 0)) if block.ndim == 3 else block
        self._last = (k, first, block)
        return block, first

    @staticmethod
    def _strips(tif: tifffile.TiffFile, page: tifffile.TiffPage, lo: int, hi: int) -> tuple[np.ndarray, int]:
        """The rows of the strips that hold rows [lo, hi) and the number of the first: a file is cut into strips
        of `rowsperstrip` rows, each compressed by itself, so only those are decoded. A tiled page, or one whose
        strips this cannot take one by one, is decoded whole."""
        per = page.rowsperstrip
        whole = (page.is_tiled or not per or page.imagedepth != 1 or page.is_subsampled
                 or (page.samplesperpixel > 1 and page.planarconfig != tifffile.PLANARCONFIG.CONTIG)
                 or len(page.dataoffsets) != -(-page.imagelength // per))
        if whole:
            return np.asarray(page.asarray()), 0
        parts = []
        for i in range(lo // per, (hi - 1) // per + 1):
            tif.filehandle.seek(page.dataoffsets[i])
            data, _, shape = page.decode(tif.filehandle.read(page.databytecounts[i]), i)
            rows = min(per, page.imagelength - i * per)
            if data is None or shape[1] < rows:
                raise ValueError(f"strip {i} decodes to {None if data is None else shape}, short of its {rows} rows")
            parts.append(np.asarray(data).reshape(shape[1], page.imagewidth, -1)[:rows])
        return np.concatenate(parts), lo // per * per


class _Boxes(_Stack):
    """The boxes of each XML painted on its plane: uint16, 0 where no box is."""

    def __init__(self, boxes: list[list[Box]], image: tuple[int, int], mode: str, classes: list[str]):
        self._boxes, self._mode = boxes, mode
        self._ids = {label: i + 1 for i, label in enumerate(classes)}
        self._last: tuple[int, np.ndarray] | None = None
        self.axes = "zyx"
        self.shape = (len(boxes), *image)
        self.dtype = np.dtype("uint16")

    def _rows(self, k: int, lo: int, hi: int) -> tuple[np.ndarray, int]:
        """Boxes filled over rows [y0, y1) and columns [x0, x1), largest first (by the pixels painted), so the
        smaller of two overlapping boxes is on top; file order breaks ties, the later box on top. instance:
        1-based object number in the file; semantic: 1-based index of the object's name in `classes`."""
        if self._last is None or self._last[0] != k:
            plane = np.zeros(self.shape[1:], self.dtype)
            boxes = self._boxes[k]
            order = sorted(range(len(boxes)), key=lambda i: -(boxes[i][3] - boxes[i][1]) * (boxes[i][4] - boxes[i][2]))
            for i in order:
                label, x0, y0, x1, y1 = boxes[i]
                plane[y0:y1, x0:x1] = i + 1 if self._mode == "instance" else self._ids[label]
            self._last = (k, plane)
        return self._last[1], 0


def _sizes_error(groups: dict[tuple[int, int], list[str]], reach: dict[tuple[int, int], tuple[Fraction, Fraction]],
                 image: tuple[int, int], zip_url: str) -> str:
    """What the XMLs state where the two sides of a <size> do not give one factor, so that scale_by can be chosen
    from it: each <size>, its files, the factor either side gives and how far its boxes reach."""
    said = []
    for (ny, nx), stems in sorted(groups.items(), key=lambda item: -len(item[1]))[:SHOWN]:
        by_h, by_w = Fraction(image[0], ny), Fraction(image[1], nx)
        far = (f"; its boxes reach x {float(reach[ny, nx][0]):g} and y {float(reach[ny, nx][1]):g}"
               if (ny, nx) in reach else "; it has no box")
        shown = ", ".join(stems[:3]) + (", ..." if len(stems) > 3 else "")
        said.append(f"<size> {nx}x{ny} in {len(stems)} files ({shown}): "
                    f"height gives {_ratio(by_h)}, width gives {_ratio(by_w)}{far}")
    return (f"{zip_url}: the images are {image[1]}x{image[0]} (width x height) and the XMLs state (width x height) "
            f"{' | '.join(said)}. A box is scaled onto the image by image side / <size> side, and here the two "
            "sides of a <size> give different factors. Set params.scale_by to 'height' or 'width': the side whose "
            "factor is used for both axes. The boxes' reach tells which: the side they fill is the frame they "
            "were drawn in (e.g. boxes that reach y 540 of a height of 540 but x 579 of a width of 1080 were drawn on "
            "a 540-wide image, so scale_by is height)")


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    mode, classes, scale_by = params.get("boxes"), params.get("classes"), params.get("scale_by")
    if mode is not None and mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (the array is then the boxes of the XMLs the "
                         f"urls match; leave it out for the images), got {mode!r}")
    if scale_by is not None and scale_by not in SIDES:
        raise ValueError(f"params.scale_by must be one of {SIDES}, got {scale_by!r}")
    if mode is None:
        given = [p for p in ("classes", "scale_by", "images") if params.get(p) is not None]
        if given:
            raise ValueError(f"params.{', params.'.join(given)} given without params.boxes: they belong to an array "
                             f"of boxes (boxes: {' or '.join(BOX_MODES)}, urls: the XMLs). An array of images "
                             "takes the images as urls and, to keep those with an XML, params.annotations")
    elif params.get("annotations") is not None:
        raise ValueError("params.annotations given with params.boxes: an array of boxes takes the XMLs as its "
                         "urls and the images' pattern as params.images")
    zip_url, own = _own(src.urls, io)
    names = [n for n in io.list(zip_url) if not n.endswith("/")]

    if mode is None:
        images = _by_stem(own, "the urls", zip_url, names)
        stems = sorted(images)
        if params.get("annotations") is not None:
            xmls = _by_stem(_partner(names, params["annotations"], "annotations", "the Pascal VOC XMLs", zip_url),
                            f"params.annotations {params['annotations']!r}", zip_url, names)
            stems = _planes(images, xmls, zip_url, names)
        return _Images(io, [f"{zip_url}::{images[stem]}" for stem in stems])

    xmls = _by_stem(own, "the urls", zip_url, names)
    images = _by_stem(_partner(names, params.get("images"), "images",
                               "the TIFF images the boxes lie on, e.g. 'folder/images/*.tiff'", zip_url),
                      f"params.images {params.get('images')!r}", zip_url, names)
    stems = _planes(images, xmls, zip_url, names)
    first = f"{zip_url}::{images[stems[0]]}"
    with _open_tiff(io, first) as tif:
        image = tuple(_page(tif, first).shape[:2])
    reader = _Xmls(io, zip_url)
    parsed: list[tuple[tuple[int, int], list[Corners]]] = []
    for stem in stems:
        parsed.append(_voc(reader.read(xmls[stem]), f"{zip_url}::{xmls[stem]}"))
    reader.close()

    used = Counter(label for _, corners in parsed for label, *_ in corners)
    offer = _cut([f"{label!r} ({n})" for label, n in used.most_common()]) or "no <object> at all"
    if not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
            and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes is required with params.boxes: every object <name> the XMLs use, as a "
                         f"list of distinct names in class id order, got {classes!r}. The {len(stems)} XMLs of "
                         f"this array use, with their object counts: {offer}")
    unknown = [label for label in used if label not in classes]
    if unknown:
        raise ValueError(f"params.classes {classes} lacks {unknown}, which the XMLs use. The {len(stems)} XMLs of "
                         f"this array use, with their object counts: {offer}")

    if any(_factor(size, image, scale_by) is None for size, _ in parsed):
        groups: dict[tuple[int, int], list[str]] = {}
        reach: dict[tuple[int, int], tuple[Fraction, Fraction]] = {}
        for stem, (size, corners) in zip(stems, parsed):
            groups.setdefault(size, []).append(stem)
            for _, _, _, xmax, ymax in corners:
                was = reach.get(size, (xmax, ymax))
                reach[size] = (max(was[0], xmax), max(was[1], ymax))
        raise ValueError(_sizes_error(groups, reach, image, zip_url))
    boxes = [_place(corners, _factor(size, image, scale_by), image, f"{zip_url}::{xmls[stem]}")
             for stem, (size, corners) in zip(stems, parsed)]
    most = max(range(len(stems)), key=lambda k: len(boxes[k]))
    if len(boxes[most]) > 65535:
        raise ValueError(f"{zip_url}::{xmls[stems[most]]}: {len(boxes[most])} objects exceed uint16 ids")
    return _Boxes(boxes, image, mode, classes)
