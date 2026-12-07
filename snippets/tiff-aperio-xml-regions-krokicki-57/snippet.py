"""Single-page TIFF images, one file per z plane, or the regions of the Aperio ImageScope annotation XML written
for each of them, filled on that image's grid as instance ids.

Image form (no params): the urls are the TIFFs (zip members, plain urls or globs). A colour file's samples are a
`c` axis (`zcyx`), a grey file gives `zyx`; values as stored. A file is one page, or an Aperio file whose first
page is the image (ImageScope's extracted regions, which carry thumbnail, label and macro pages after it).

Label form (`params.images`): the urls are the annotation files, `<Annotations MicronsPerPixel=...>` holding
`<Annotation>` layers of `<Region>` elements whose `<Vertex X= Y=>` children outline one object each, in pixels
of the image. The XML states no image size, so each file is painted on the grid of the TIFF of the same stem (the
name without folders and extension), which `params.images` names: the planes are those images in that order.
A region is filled with its 1-based position among the regions of its file (ids restart in every file), 0 is
background, and where regions overlap the earlier one keeps the pixel, as MoNuSeg's own conversion script
does. `open_array` parses every XML and reads the first TIFF's header; no pixel is decoded for a label.
"""
import math
from collections import Counter
from typing import BinaryIO
from xml.etree import ElementTree

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NEGATIVE = ("fill", "skip")
Selection = int | slice


def _file(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url).open("rb")


def _series(tif: tifffile.TiffFile, url: str) -> tifffile.TiffPageSeries:
    """The file's image: its one page of grey (YX) or colour (YXS, SYX) samples, or the first page of an Aperio
    file (a region ImageScope extracted: the image, then its thumbnail, label and macro pages)."""
    series = tif.series
    if not series or series[0].axes not in ("YX", "YXS", "SYX") or (len(tif.pages) != 1 and not tif.is_svs):
        first = f"the first with axes {series[0].axes!r} {tuple(series[0].shape)}" if series else "none to read"
        raise ValueError(f"{url}: the TIFF has {len(tif.pages)} page(s) in {len(series)} series, {first}; this "
                         "snippet reads a single-page YX or YXS (RGB) image, or the first page of an Aperio file")
    return series[0]


def _header(io: IO, url: str) -> tuple[tuple[int, ...], np.dtype]:
    """((Y, X) or (C, Y, X), dtype) of a TIFF as `_image` returns it, from its tags; no pixel is decoded."""
    try:
        with _file(io, url) as fh, tifffile.TiffFile(fh) as tif:
            s = _series(tif, url)
            shape = tuple(int(n) for n in s.shape)
            return (shape[2:] + shape[:2] if s.axes == "YXS" else shape), np.dtype(s.dtype)
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url}: not a TIFF file ({e}); the image form reads TIFFs, and annotation XML files "
                         "are read with params.images naming the TIFFs they were drawn on") from None


def _image(io: IO, url: str) -> np.ndarray:
    """A TIFF's pixels as stored, (Y, X) or with the samples first (C, Y, X)."""
    with _file(io, url) as fh, tifffile.TiffFile(fh) as tif:
        s = _series(tif, url)
        a = np.asarray(s.asarray())
        return np.ascontiguousarray(np.moveaxis(a, 2, 0)) if s.axes == "YXS" else a


def _outline(region: ElementTree.Element, url: str) -> np.ndarray:
    """The vertices of one <Region> as (n, 2) x, y in pixels of the image."""
    try:
        xy = np.array([[float(v.get("X", "")), float(v.get("Y", ""))] for v in region.findall("Vertices/Vertex")],
                      np.float64).reshape(-1, 2)
    except ValueError:
        xy = np.full((1, 2), np.nan)
    if not np.isfinite(xy).all():
        raise ValueError(f"{url}: <Region Id={region.get('Id')!r}> has a <Vertex> whose X and Y are not numbers")
    return xy


def _regions(data: bytes, url: str, layers: list[int] | None,
             negative: str | None) -> tuple[list[np.ndarray], float | None]:
    """(the outlines of the regions of one annotation file, in document order, a region that is left out as an
    outline without vertices; its MicronsPerPixel, or None when it states none)."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{url}: XML with a DOCTYPE or entity declaration is refused")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{url}: not an XML file: {e}") from None
    if root.tag != "Annotations":
        raise ValueError(f"{url}: root element <{root.tag}>, not the <Annotations> of an Aperio ImageScope "
                         "annotation file")
    found = [(a, a.findall("Regions/Region")) for a in root.findall("Annotation")]
    if sum(len(regions) for _, regions in found) != sum(1 for _ in root.iter("Region")):
        raise ValueError(f"{url}: holds <Region> elements outside <Annotations>/<Annotation>/<Regions>; this "
                         "snippet does not leave them out silently")
    offer = "; ".join(f"Id {a.get('Id')} (Name {a.get('Name', '')!r}, {len(regions)} regions)"
                      for a, regions in found[:20])
    if layers is None:
        if sum(1 for _, regions in found if regions) > 1:
            raise ValueError(f"{url}: more than one <Annotation> layer holds regions; set params.layers to the "
                             f"Ids of the layers to fill. Layers: {offer}")
    else:
        missing = sorted(set(layers) - {int(a.get("Id", "")) for a, _ in found if a.get("Id", "").isdigit()})
        if missing:
            raise ValueError(f"{url}: no <Annotation> layer with Id {missing} (params.layers). Layers: {offer}")
        found = [(a, regions) for a, regions in found if a.get("Id", "").isdigit() and int(a.get("Id")) in layers]
    regions = [region for _, some in found for region in some]
    types = Counter(r.get("Type", "0") for r in regions)
    if set(types) - {"0"}:
        raise ValueError(f"{url}: regions of Type: count = {dict(types)}; this snippet fills the outlines of "
                         "Type 0 (freehand or polygon) only and does not leave other regions out silently")
    marked = [k for k, r in enumerate(regions) if r.get("NegativeROA", "0") != "0"]
    if marked and negative is None:
        raise ValueError(f"{url}: {len(marked)} of {len(regions)} regions are marked NegativeROA (drawn with "
                         f"ImageScope's negative pen), the first is region {marked[0] + 1}; set params.negative "
                         f"to one of {NEGATIVE}: 'fill' paints them as objects like any other region, 'skip' "
                         "leaves them out")
    try:
        microns = float(root.get("MicronsPerPixel", ""))
    except ValueError:
        microns = 0.0
    outlines = [_outline(r, url) for r in regions]
    if negative == "skip":
        for k in marked:
            outlines[k] = outlines[k][:0]       # keeps its number, fills nothing
    return outlines, microns if math.isfinite(microns) and microns > 0 else None


def _inside(xy: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> tuple[int, int, np.ndarray]:
    """(row, column, mask): the pixels of rows y0..y1 and columns x0..x1 whose centres lie inside the closed
    outline `xy` by the even-odd rule, as a mask over the outline's bounding rows and columns within that window,
    whose first are `row` and `column`. Pixel (i, j) covers x in [j, j + 1) and y in [i, i + 1)."""
    if len(xy) < 3:
        return y0, x0, np.zeros((0, 0), bool)
    r0, r1 = max(math.floor(xy[:, 1].min()), y0), min(math.ceil(xy[:, 1].max()), y1)
    c0, c1 = max(math.floor(xy[:, 0].min()), x0), min(math.ceil(xy[:, 0].max()), x1)
    if r1 <= r0 or c1 <= c0:
        return y0, x0, np.zeros((0, 0), bool)
    a, b = xy, np.roll(xy, -1, axis=0)
    yc = np.arange(r0, r1)[:, None] + 0.5                               # pixel-centre rows
    ri, ei = np.nonzero((a[:, 1] <= yc) != (b[:, 1] <= yc))             # the edges crossing each row
    xc = a[ei, 0] + (yc[ri, 0] - a[ei, 1]) * (b[ei, 0] - a[ei, 0]) / (b[ei, 1] - a[ei, 1])
    first = np.clip(np.ceil(xc - 0.5) - c0, 0, c1 - c0).astype(np.int64)    # first pixel centre right of the edge
    count = np.zeros((r1 - r0, c1 - c0 + 1), np.int32)
    np.add.at(count, (ri, first), 1)
    return r0, c0, (np.cumsum(count, axis=1)[:, :-1] & 1).astype(bool)


def _paint(outlines: list[np.ndarray], y0: int, y1: int, x0: int, x1: int, dtype: np.dtype) -> np.ndarray:
    """Rows y0..y1 and columns x0..x1 of a plane: each outline filled with its 1-based position, 0 elsewhere.
    Where outlines overlap the earlier one keeps the pixel, so a window holds what the whole plane holds there."""
    out = np.zeros((y1 - y0, x1 - x0), dtype)
    for k in reversed(range(len(outlines))):
        r0, c0, mask = _inside(outlines[k], y0, y1, x0, x1)
        out[r0 - y0:r0 - y0 + mask.shape[0], c0 - x0:c0 - x0 + mask.shape[1]][mask] = k + 1
    return out


def _span(sel: Selection, n: int) -> tuple[int, int, Selection]:
    """(lo, hi, the selection within lo..hi) for an index or slice along an axis of length n."""
    if not isinstance(sel, slice):
        k = range(n)[sel]                   # IndexError when out of range, like numpy
        return k, k + 1, 0
    picked = range(n)[sel]
    if not picked:
        return 0, 0, slice(0, 0)
    lo, hi = min(picked[0], picked[-1]), max(picked[0], picked[-1]) + 1
    stop = picked[-1] - lo + (1 if picked.step > 0 else -1)
    return lo, hi, slice(picked[0] - lo, stop if stop >= 0 else None, picked.step)


class _Planes:
    """One image per z plane. Images: (Y, X) or (C, Y, X) per file, axes z[c]yx, as stored. Labels (`outlines`
    set): (Y, X) uint16 or uint32 instance ids per image, axes zyx, painted from its annotation file."""

    def __init__(self, io: IO, images: list[str], outlines: list[list[np.ndarray]] | None,
                 microns: list[float | None]):
        self._io, self._images, self._outlines = io, images, outlines
        self._last: tuple[int, np.ndarray] | None = None    # the last image decoded: its c planes are read in turn
        self._sized: set[int] = {0}                         # the planes whose TIFF header was checked for a label
        self._file_shape, dtype = _header(io, images[0])    # (Y, X) or (C, Y, X): every file must match
        if outlines is None:
            self.axes = "zcyx" if len(self._file_shape) == 3 else "zyx"
            self.shape: tuple[int, ...] = (len(images),) + self._file_shape
            self.dtype = dtype
            self.voxel_size_nm: dict[str, float] | None = None      # resolution tags of a plain TIFF: a print size
        else:
            self.axes = "zyx"
            self.shape = (len(images),) + self._file_shape[-2:]
            self.dtype = np.dtype("uint16" if max(map(len, outlines)) <= 65535 else "uint32")
            one = microns[0] if len(set(microns)) == 1 else None    # one size for the array, or none
            self.voxel_size_nm = None if one is None else {"y": one * 1000.0, "x": one * 1000.0}
        self.access = "plane"       # an image region costs its whole file; a label plane costs no bytes

    def read(self, region: dict[str, Selection]) -> np.ndarray:
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._images))[z], region)     # IndexError when out of range, like numpy
        planes = [self._plane(k, region) for k in range(len(self._images))[z]]
        if planes:
            return np.stack(planes)
        inner = tuple(region.get(a, slice(None)) for a in self.axes[1:])
        return np.zeros((0,) + np.empty(self.shape[1:], bool)[inner].shape, self.dtype)

    def _plane(self, k: int, region: dict[str, Selection]) -> np.ndarray:
        """The region's part of plane k, without z."""
        if self._outlines is None:
            return self._decoded(k)[tuple(region.get(a, slice(None)) for a in self.axes[1:])]
        ny, nx = self.shape[1:]
        if k not in self._sized:
            shape = _header(self._io, self._images[k])[0][-2:]
            if shape != (ny, nx):
                raise ValueError(f"{self._images[k]}: {shape} (height, width), not the first image's {(ny, nx)}; "
                                 "all images of one array must have one size")
            self._sized.add(k)
        (y0, y1, ys), (x0, x1, xs) = _span(region.get("y", slice(None)), ny), _span(region.get("x", slice(None)), nx)
        return _paint(self._outlines[k], y0, y1, x0, x1, self.dtype)[ys, xs]

    def _decoded(self, k: int) -> np.ndarray:
        """Image k as (Y, X) or (C, Y, X), checked against the first file."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        a = _image(self._io, self._images[k])
        if a.shape != self._file_shape or a.dtype != self.dtype:
            raise ValueError(f"{self._images[k]}: {a.dtype} {a.shape} differs from the first file's {self.dtype} "
                             f"{self._file_shape}; all files of one array must agree")
        self._last = (k, a)
        return a


def _expand(urls: list[str], io: IO, what: str) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) as its matching files, sorted by name as `io.expand`
    sorts them; other urls pass through. The order of the urls is kept."""
    out = [u for url in urls for u in io.expand(url)]
    if not out:
        raise ValueError(f"{what} name no file")
    if len(set(out)) != len(out):
        raise ValueError(f"{what} (after glob expansion) name the same file twice")
    return out


def _by_stem(urls: list[str], what: str) -> dict[str, str]:
    """Files by stem, the name without folders and extension, in the given order; two of one stem raise."""
    out: dict[str, str] = {}
    for url in urls:
        stem = url.rpartition("/")[2].rpartition("::")[2].rpartition(".")[0]
        if not stem:
            raise ValueError(f"{url}: {what} needs a name and an extension to be paired by")
        if stem in out:
            raise ValueError(f"{url} and {out[stem]} have the same stem; {what}s are paired by stem")
        out[stem] = url
    return out


def _pairs(urls: list[str], images: list[str], io: IO) -> list[tuple[str, str]]:
    """(image, annotation file) per plane: the images in the order `images` gives them, each with the annotation
    file of its stem. An image without an annotation file, or the reverse, raises."""
    xmls = _by_stem(_expand(urls, io, "the urls"), "an annotation file")
    tiffs = _by_stem(_expand(images, io, "params.images"), "an image")
    if xmls.keys() != tiffs.keys():
        lone = sorted(xmls[k] for k in xmls.keys() - tiffs.keys())
        bare = sorted(tiffs[k] for k in tiffs.keys() - xmls.keys())
        raise ValueError(f"params.images and the urls do not pair one to one by stem: {len(lone)} annotation "
                         f"file(s) without an image {lone[:3]}, {len(bare)} image(s) without an annotation file "
                         f"{bare[:3]}")
    return [(tiff, xmls[stem]) for stem, tiff in tiffs.items()]


def open_array(src: Source, io: IO) -> Array:
    images, layers, negative = src.params.get("images"), src.params.get("layers"), src.params.get("negative")
    if images is None:
        if layers is not None or negative is not None:
            raise ValueError("params.layers and params.negative belong to the label form; set params.images with "
                             "them (the TIFFs the annotation files were drawn on), or drop them for images")
        return _Planes(io, _expand(list(src.urls), io, "the urls"), None, [])
    if not isinstance(images, list) or not images or not all(isinstance(u, str) and u for u in images):
        raise ValueError("params.images must be the list of the urls (globs included) of the TIFFs the annotation "
                         f"files were drawn on, as the image array's binding lists them, got {images!r}")
    if layers is not None and (not isinstance(layers, list) or not layers
                               or not all(isinstance(k, int) and not isinstance(k, bool) for k in layers)):
        raise ValueError(f"params.layers must be a list of <Annotation> Ids (whole numbers), got {layers!r}")
    if negative is not None and negative not in NEGATIVE:
        raise ValueError(f"params.negative must be one of {NEGATIVE}, got {negative!r}")
    pairs = _pairs(list(src.urls), images, io)
    parsed = [_regions(io.fetch(xml).read_bytes(), xml, layers, negative) for _, xml in pairs]
    return _Planes(io, [tiff for tiff, _ in pairs], [outlines for outlines, _ in parsed],
                   [microns for _, microns in parsed])
