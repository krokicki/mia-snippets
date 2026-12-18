"""Small Aperio SVS files of differing height and width (regions cut from slides with ImageScope), one file per z
plane on a canvas the binding gives, or the regions of the Aperio ImageScope annotation XML written for each of
them, painted on the same plane as instance ids or as the class ids of their layers.

Image form (no `images`): the urls are the SVS files (zip members, plain urls or globs). The first page of a file
is its image, three 8-bit samples kept as `c` (`zcyx`, c = red, green, blue); its thumbnail, label and macro pages
are not read. A file sits unchanged at the top left of its plane and the rest of the plane is 0.

Label form (`params.images`): the urls are the annotation files, `<Annotations MicronsPerPixel=...>` holding
`<Annotation>` layers, each with one `<Attributes><Attribute Name=...>` that names the class of its regions and
`<Regions><Region>` elements whose `<Vertex X= Y=>` children outline one object each, in pixels of the image. The
regions of every layer a file has are read, whatever the layers' Ids. The XML states no image size: each file is
painted on the plane of the SVS of the same stem, which `params.images` names, and never beyond that image.
Without `classes` a region is filled with its 1-based position among the regions of its file; with `classes` with
the 1-based position of its layer's class name in that list. Where regions overlap the smaller outline is on top.

`open_array` reads the first page's tags of every image (a file's size is stated nowhere else) and, for a label,
every annotation file of its planes; no pixel is decoded before `read`.
"""
import math
import re
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NEGATIVE = ("fill", "skip")
Selection = int | slice
Size = tuple[int, int]                                   # (height, width)
Sheet = tuple[list[np.ndarray], list[str | None], float | None]   # one annotation file: outlines, class names, µm/px


# -- images

def _page(tif: tifffile.TiffFile, url: str) -> tifffile.TiffPage:
    """The image of an Aperio SVS file: its first page, tiled, of three samples a pixel."""
    page = tif.pages[0]
    if not (tif.is_svs and page.is_tiled and page.axes == "YXS" and page.shape[2] == 3 and page.planarconfig == 1):
        raise ValueError(f"{url}: the first page is {page.axes} {tuple(page.shape)} {page.dtype}, "
                         f"{'tiled' if page.is_tiled else 'in strips'}, and its description starts "
                         f"{(page.description or '')[:24]!r}; this snippet reads the first page of an Aperio SVS "
                         "file (description 'Aperio ...', tiled, three samples a pixel)")
    return page


def _header(io: IO, url: str) -> tuple[Size, np.dtype, float | None]:
    """((height, width), dtype, the µm per pixel its description states as `MPP = `, or None) of an SVS file's
    first page, from its tags; no pixel is decoded."""
    try:
        with tifffile.TiffFile(io.fetch(url)) as tif:
            page = _page(tif, url)
            stated = re.search(r"\|\s*MPP\s*=\s*([0-9.]+)", page.description or "")
            return (int(page.shape[0]), int(page.shape[1])), np.dtype(page.dtype), _positive(stated and stated.group(1))
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url}: not a TIFF file ({e}); the image form reads Aperio SVS files, and annotation XML "
                         "files are read with params.images naming the SVS files they were drawn on") from None


def _positive(text: str | None) -> float | None:
    try:
        value = float(text or "")
    except ValueError:
        return None
    return value if math.isfinite(value) and value > 0 else None


def _decode(path: Path, url: str, y0: int, y1: int, x0: int, x1: int, kept: dict[int, np.ndarray]) -> np.ndarray:
    """Rows y0..y1 and columns x0..x1 of an SVS file's first page as (rows, columns, 3). Only the tiles that
    meet them are decoded; `kept` holds the tiles of this file decoded so far."""
    with tifffile.TiffFile(path) as tif:
        page = _page(tif, url)
        th, tw = int(page.tilelength), int(page.tilewidth)
        across = -(-int(page.imagewidth) // tw)
        out = np.empty((y1 - y0, x1 - x0, 3), page.dtype)
        for row in range(y0 // th, -(-y1 // th)):
            for col in range(x0 // tw, -(-x1 // tw)):
                index = row * across + col
                if index not in kept:
                    tif.filehandle.seek(page.dataoffsets[index])
                    tile = page.decode(tif.filehandle.read(page.databytecounts[index]), index)[0]
                    if tile is None or tile.shape[-3:] != (th, tw, 3):
                        raise ValueError(f"{url}: tile {index} of the first page did not decode to {(th, tw, 3)}")
                    kept[index] = tile.reshape(th, tw, 3)
                top, left = row * th, col * tw
                a, b, c, d = max(y0, top), min(y1, top + th), max(x0, left), min(x1, left + tw)
                out[a - y0:b - y0, c - x0:d - x0] = kept[index][a - top:b - top, c - left:d - left]
        return out


# -- annotation files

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


def _sheet(data: bytes, url: str, negative: str | None) -> Sheet:
    """(the outlines of the regions of one annotation file, through all its layers in document order, a region
    that is left out as an outline without vertices; the class name of each region, which is the Name of the one
    <Attribute> of its layer, '' for a layer that states none and None for one that states several; the file's
    MicronsPerPixel, or None when it states none)."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{url}: XML with a DOCTYPE or entity declaration is refused")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{url}: not an XML file: {e}") from None
    if root.tag != "Annotations":
        raise ValueError(f"{url}: root element <{root.tag}>, not the <Annotations> of an Aperio ImageScope "
                         "annotation file")
    regions: list[ElementTree.Element] = []
    names: list[str | None] = []
    for layer in root.findall("Annotation"):
        stated = sorted({a.get("Name", "").strip() for a in layer.findall("Attributes/Attribute")} - {""})
        found = layer.findall("Regions/Region")
        regions += found
        names += [stated[0] if len(stated) == 1 else None if stated else ""] * len(found)
    if len(regions) != sum(1 for _ in root.iter("Region")):
        raise ValueError(f"{url}: holds <Region> elements outside <Annotations>/<Annotation>/<Regions>; this "
                         "snippet does not leave them out silently")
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
    outlines = [_outline(r, url) for r in regions]
    if negative == "skip":
        for k in marked:
            outlines[k] = outlines[k][:0]       # keeps its number, fills nothing
    return outlines, names, _positive(root.get("MicronsPerPixel"))


def _class_ids(sheets: list[Sheet], urls: list[str], classes: list) -> list[np.ndarray]:
    """The class id of every region of every file: the 1-based position in `classes` of its layer's class name.
    A name that `classes` does not list raises with the names the files have."""
    ids: dict[str, int] = {}
    for position, entry in enumerate(classes):
        for name in [entry] if isinstance(entry, str) else entry:
            if name.strip() in ids:
                raise ValueError(f"params.classes names {name.strip()!r} twice")
            ids[name.strip()] = position + 1
    regions: Counter = Counter()
    files: Counter = Counter()
    several = []
    for (_, names, _), url in zip(sheets, urls):
        regions.update("" if n is None else n for n in names)
        files.update({"" if n is None else n for n in names})
        several += [url] if None in names else []
    if several:
        raise ValueError(f"{several[0]}: an <Annotation> layer that holds regions states several <Attribute> "
                         f"names, so its regions have no one class ({len(several)} such file(s)); this snippet "
                         "reads them as instance ids only (no params.classes)")
    if set(regions) - set(ids):
        offer = ", ".join(f"{n!r} ({regions[n]} regions in {files[n]} files)" for n in sorted(regions))
        raise ValueError(f"params.classes does not list {sorted(set(regions) - set(ids))}. The {len(sheets)} "
                         f"annotation files have these class names (the <Attribute Name> of an <Annotation> layer "
                         f"that holds regions; '' is a layer that states none): {offer}. List every one of them, "
                         "spelled as the files spell it, in id order (the first is id 1); the names of one class "
                         "go in one entry, as a list")
    return [np.array([ids[n] for n in names], np.uint8) for _, names, _ in sheets]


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


def _order(outlines: list[np.ndarray]) -> list[int]:
    """The regions in painting order, the one painted last being on top: by the area their outlines enclose
    (shoelace formula), the largest first, and of equal ones the later in the file first. It depends on the
    outlines alone, so a window of a plane holds what the whole plane holds there."""
    def area(xy: np.ndarray) -> float:
        nxt = np.roll(xy, -1, axis=0)
        return abs(float(np.sum(xy[:, 0] * nxt[:, 1] - nxt[:, 0] * xy[:, 1]))) / 2
    areas = [area(xy) for xy in outlines]
    return sorted(range(len(outlines)), key=lambda k: (-areas[k], -k))


def _paint(outlines: list[np.ndarray], order: list[int], values: np.ndarray, y0: int, y1: int, x0: int,
           x1: int) -> np.ndarray:
    """Rows y0..y1 and columns x0..x1 of an image: each outline filled with its value, in `order`, 0 elsewhere."""
    out = np.zeros((y1 - y0, x1 - x0), values.dtype)
    for k in order:
        r0, c0, mask = _inside(outlines[k], y0, y1, x0, x1)
        out[r0 - y0:r0 - y0 + mask.shape[0], c0 - x0:c0 - x0 + mask.shape[1]][mask] = values[k]
    return out


# -- the array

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
    """One image per z plane, at the top left of a canvas. Images: axes zcyx, the first page's samples as c.
    Labels (`painted` set): axes zyx, the regions of each image's annotation file painted on its plane."""

    def __init__(self, io: IO, images: list[str], sizes: list[Size], canvas: Size, dtype: np.dtype,
                 microns: list[float | None],
                 painted: list[tuple[list[np.ndarray], list[int], np.ndarray]] | None):
        self._io, self._images, self._sizes, self._painted = io, images, sizes, painted
        self._tiles: tuple[int, dict[int, np.ndarray]] = (-1, {})   # the tiles decoded of the last image read
        self.axes = "zcyx" if painted is None else "zyx"
        self.shape: tuple[int, ...] = (len(images),) + ((3,) if painted is None else ()) + canvas
        self.dtype = dtype
        one = microns[0] if len(set(microns)) == 1 else None        # one size for the array, or none
        self.voxel_size_nm: dict[str, float] | None = None if one is None else {"y": one * 1000.0, "x": one * 1000.0}
        self.access = "plane"       # a region of an image costs fetching its file; a label plane costs no bytes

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
        """The region's part of plane k, without z: the image's own pixels or regions, and 0 beyond the image."""
        (y0, y1, ys), (x0, x1, xs) = (_span(region.get(a, slice(None)), n) for a, n in zip("yx", self.shape[-2:]))
        bottom, right = min(y1, self._sizes[k][0]), min(x1, self._sizes[k][1])
        on_image = bottom > y0 and right > x0
        if self._painted is not None:
            out = np.zeros((y1 - y0, x1 - x0), self.dtype)
            if on_image:
                outlines, order, values = self._painted[k]
                out[:bottom - y0, :right - x0] = _paint(outlines, order, values, y0, bottom, x0, right)
            return np.ascontiguousarray(out[ys, xs])
        out = np.zeros((y1 - y0, x1 - x0, 3), self.dtype)
        if on_image:
            if self._tiles[0] != k:
                self._tiles = (k, {})
            url = self._images[k]
            out[:bottom - y0, :right - x0] = _decode(self._io.fetch(url), url, y0, bottom, x0, right, self._tiles[1])
        return np.ascontiguousarray(np.moveaxis(out, 2, 0)[region.get("c", slice(None))][..., ys, xs])


# -- which files, and on which canvas

def _offer(sizes: list[Size]) -> str:
    """What a set of files offers a canvas: its sizes with their numbers of files, or, for many sizes, the files
    by the squares they fit."""
    count = Counter(sizes)
    top = (max(h for h, _ in sizes), max(w for _, w in sizes))

    def share(group: list[Size], canvas: Size) -> str:
        return f"{round(100 * sum(h * w for h, w in group) / (len(group) * canvas[0] * canvas[1]))}% of it image"

    text = (f"{len(sizes)} files of {len(count)} sizes [height, width]; the canvas that holds them all is "
            f"{list(top)} ({share(sizes, top)}, the rest fill)")
    if len(count) <= 12:
        return text + ": " + ", ".join(f"{list(s)} ({n} file(s))" for s, n in sorted(count.items()))
    text += (f", the smallest file is {list(min(sizes, key=lambda s: s[0] * s[1]))}. To fill less, bind several "
             "arrays by size, e.g. by the squares the files fit")
    bounds, edge = [0], 256
    while 2 * edge < max(top):                              # 256, 512, ... below half the largest side
        bounds.append(edge)
        edge *= 2
    for low, high in zip(bounds, bounds[1:] + [max(top)]):
        group = [s for s in sizes if low < max(s) <= high]
        if group:
            canvas = (max(h for h, _ in group), max(w for _, w in group))
            text += (f"; canvas {list(canvas)}"
                     + (f", skip_fitting {[low, low]}" if min(map(max, sizes)) <= low else "")
                     + (", skip_larger true" if high < max(top) else "")
                     + f": {len(group)} file(s) ({share(group, canvas)})")
    return text


def _choose(sizes: list[Size], canvas: Size | None, skip_larger: bool,
            skip_fitting: Size | None) -> tuple[list[int], Size]:
    """(the files of the array, by position; its canvas). An array has one shape, so files of differing sizes need
    `canvas`; every error states what the files offer."""
    kept = list(range(len(sizes)))
    if skip_fitting is not None:
        kept = [k for k in kept if sizes[k][0] > skip_fitting[0] or sizes[k][1] > skip_fitting[1]]
        if len(kept) == len(sizes):
            raise ValueError(f"params.skip_fitting {list(skip_fitting)} leaves no file out: none is that small. "
                             f"The urls stand for {_offer(sizes)}")
    if canvas is None:
        if skip_larger:
            raise ValueError("params.skip_larger needs params.canvas, the size no file of the array may pass")
        if len({sizes[k] for k in kept}) > 1:
            raise ValueError("the files differ in height and width and an array has one shape: set params.canvas "
                             "[height, width], the size of every plane (a file sits at its top left, the rest is "
                             f"0). The urls stand for {_offer(sizes)}")
        canvas = sizes[kept[0]] if kept else (0, 0)
    larger = [k for k in kept if sizes[k][0] > canvas[0] or sizes[k][1] > canvas[1]]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} file(s) are larger than params.canvas {list(canvas)}, the first is "
                         f"{list(sizes[larger[0]])}: give a canvas that holds them, or set params.skip_larger "
                         f"true to leave them to another array. The urls stand for {_offer(sizes)}")
    if skip_larger and not larger:
        raise ValueError(f"params.skip_larger is true and no file is larger than params.canvas {list(canvas)}: "
                         f"drop it. The urls stand for {_offer(sizes)}")
    kept = [k for k in kept if k not in set(larger)]
    if not kept:
        raise ValueError(f"params.canvas, skip_larger and skip_fitting leave no file. The urls stand for "
                         f"{_offer(sizes)}")
    return kept, canvas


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
    svss = _by_stem(_expand(images, io, "params.images"), "an image")
    if xmls.keys() != svss.keys():
        lone = sorted(xmls[k] for k in xmls.keys() - svss.keys())
        bare = sorted(svss[k] for k in svss.keys() - xmls.keys())
        raise ValueError(f"params.images and the urls do not pair one to one by stem: {len(lone)} annotation "
                         f"file(s) without an image {lone[:3]}, {len(bare)} image(s) without an annotation file "
                         f"{bare[:3]}")
    return [(svs, xmls[stem]) for stem, svs in svss.items()]


def _size(value: object, name: str) -> Size | None:
    if value is None:
        return None
    if (not isinstance(value, list) or len(value) != 2
            or not all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in value)):
        raise ValueError(f"params.{name} must be [height, width] in pixels, two whole numbers above 0, got {value!r}")
    return value[0], value[1]


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    images, classes, negative = params.get("images"), params.get("classes"), params.get("negative")
    canvas, skip_fitting = _size(params.get("canvas"), "canvas"), _size(params.get("skip_fitting"), "skip_fitting")
    skip_larger = params.get("skip_larger", False)
    if not isinstance(skip_larger, bool):
        raise ValueError(f"params.skip_larger must be true or false, got {skip_larger!r}")
    if images is None:
        if classes is not None or negative is not None:
            raise ValueError("params.classes and params.negative belong to the label form; set params.images "
                             "with them (the SVS files the annotation files were drawn on), or drop them for images")
        urls, xmls = _expand(list(src.urls), io, "the urls"), None
    else:
        if not isinstance(images, list) or not images or not all(isinstance(u, str) and u for u in images):
            raise ValueError("params.images must be the list of the urls (globs included) of the SVS files the "
                             f"annotation files were drawn on, as the image array's binding lists them, got {images!r}")
        if negative is not None and negative not in NEGATIVE:
            raise ValueError(f"params.negative must be one of {NEGATIVE}, got {negative!r}")
        if classes is not None and (not isinstance(classes, list) or not 1 <= len(classes) <= 255 or not all(
                isinstance(e, str) or (isinstance(e, list) and e and all(isinstance(n, str) for n in e))
                for e in classes)):
            raise ValueError("params.classes must be a list of 1 to 255 class names in id order, an entry being "
                             f"one name or the list of the names that spell one class, got {classes!r}")
        pairs = _pairs(list(src.urls), images, io)
        urls, xmls = [svs for svs, _ in pairs], [xml for _, xml in pairs]
    headers = [_header(io, url) for url in urls]
    if len({str(dtype) for _, dtype, _ in headers}) > 1:
        raise ValueError(f"the files differ in sample type {sorted({str(dtype) for _, dtype, _ in headers})}; an "
                         "array has one")
    kept, canvas = _choose([size for size, _, _ in headers], canvas, skip_larger, skip_fitting)
    urls, sizes = [urls[k] for k in kept], [headers[k][0] for k in kept]
    if xmls is None:
        return _Planes(io, urls, sizes, canvas, headers[0][1], [headers[k][2] for k in kept], None)
    xmls = [xmls[k] for k in kept]
    sheets = [_sheet(io.fetch(xml).read_bytes(), xml, negative) for xml in xmls]
    if classes is None:
        most = max(len(outlines) for outlines, _, _ in sheets)
        dtype = np.dtype("uint16" if most <= 65535 else "uint32")
        values = [np.arange(1, len(outlines) + 1, dtype=dtype) for outlines, _, _ in sheets]
    else:
        dtype, values = np.dtype("uint8"), _class_ids(sheets, xmls, classes)
    painted = [(outlines, _order(outlines), ids) for (outlines, _, _), ids in zip(sheets, values)]
    return _Planes(io, urls, sizes, canvas, dtype, [microns for _, _, microns in sheets], painted)
