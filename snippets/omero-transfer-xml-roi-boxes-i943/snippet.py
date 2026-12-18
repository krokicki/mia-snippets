"""The Rectangle ROIs of an OMERO transfer pack's `transfer.xml`, each filled on the z plane of its image's file.

omero-cli-transfer packs a dataset as one OME-XML document, `transfer.xml`, beside the pixel files. The document
has no pixels (`<MetadataOnly/>`); it states for every image

    <Image ID="Image:7912" Name="well_000_t0_x411.15_y3403.08">
      <Pixels SizeX="136" SizeY="146" SizeZ="1" SizeC="1" SizeT="1" .../>
      <ROIRef ID="lsid:10505"/>
      <AnnotationRef ID="Annotation:...510"/>      -> <CLITransferServerPath><Path>pixel_images/7912.tiff</Path>
    </Image>

and, at the top level, the ROIs the images refer to:

    <ROI ID="lsid:10505"><Union>
      <Rectangle Text="spheroid" X="67.43" Y="76.39" Width="43.16" Height="44.33" TheZ="0" TheT="0" TheC="0"/>
    </Union></ROI>

The urls are `transfer.xml` and then the image files, written as the raw array's urls, so the planes are the
raw's planes in the raw's order. A plane's image is the `<Image>` whose `<Path>`, taken from the folder of
`transfer.xml`, is the plane's file; the grid is that image's SizeY x SizeX. Files and images must pair one to
one. An image without `<ROIRef>` is an all-background plane.

`open_array` reads `transfer.xml` whole and the names of the image files (a zip's directory); no image file is
opened. `read` paints from memory.
"""
import math
from typing import NamedTuple
from xml.etree import ElementTree

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SNIPPET = "omero-transfer-xml-roi-boxes-i943"
GLOB_CHARS = "*?["
SHOWN = 8                   # names, images or boxes quoted in an error
MODES = ("semantic", "instance")
MAX_VALUE = int(np.iinfo(np.uint32).max)
Region = dict[str, int | slice]


class _Image(NamedTuple):
    """What transfer.xml states of one image."""
    id: str                         # 'Image:7912'
    grid: tuple[int, int]           # SizeY, SizeX
    path: str                       # its pixel file, from the folder of transfer.xml
    rois: list[str]                 # the IDs of its ROIRef elements, in file order


class _Rect(NamedTuple):
    """One Rectangle of a ROI."""
    text: str | None                # its Text, the class
    x: float
    y: float
    width: float
    height: float

    def edges(self) -> str:
        return f"X {self.x:g} Y {self.y:g} Width {self.width:g} Height {self.height:g}"


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or glob, or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _local(tag: str) -> str:
    """An element's name without its namespace."""
    return tag.rsplit("}", 1)[-1]


def _some(items: list[str]) -> str:
    """The first SHOWN of a list, for an error."""
    return "; ".join(items[:SHOWN]) + (f"; ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _counted(count: dict[str, int]) -> str:
    """Names with how often each occurs, the most frequent first, for an error."""
    shown = [f"{name!r} ({n})" for name, n in sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))]
    return ", ".join(shown[:40]) + (f", ... ({len(shown)} in all)" if len(shown) > 40 else "")


def _tally(names: list[str]) -> dict[str, int]:
    count: dict[str, int] = {}
    for name in names:
        count[name] = count.get(name, 0) + 1
    return count


def _children(node: ElementTree.Element, name: str) -> list[ElementTree.Element]:
    return [child for child in node if _local(child.tag) == name]


def _fetch_bytes(io: IO, url: str) -> bytes:
    """The whole file: read by range, or staged where ranges will not do (a deflated zip member)."""
    try:
        with io.open(url) as fh:
            return fh.read()
    except NeedsFetch:
        return io.fetch(url).read_bytes()


def _document(url: str, data: bytes) -> ElementTree.Element:
    """The root of transfer.xml, an <OME> element."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{url}: XML with a DOCTYPE or entity declaration is refused")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{url} is not an XML document ({e}; it starts {data[:16]!r}): the first url must be the "
                         "transfer.xml of an OMERO transfer pack, the urls after it the image files") from None
    if _local(root.tag) != "OME":
        raise ValueError(f"{url}: root element <{_local(root.tag)}>, not <OME>: this snippet reads the OME-XML "
                         "document of an OMERO transfer pack (omero-cli-transfer's transfer.xml)")
    return root


def _paths(root: ElementTree.Element) -> dict[str, str]:
    """Annotation ID -> the pixel file it states: <XMLAnnotation><Value><CLITransferServerPath><Path>."""
    paths: dict[str, str] = {}
    for group in _children(root, "StructuredAnnotations"):
        for annotation in group:
            for node in annotation.iter():
                if _local(node.tag) == "CLITransferServerPath":
                    for path in _children(node, "Path"):
                        text = (path.text or "").strip().replace("\\", "/")
                        if text:
                            paths[annotation.get("ID", "")] = text[2:] if text.startswith("./") else text
    return paths


def _images(url: str, root: ElementTree.Element) -> list[_Image]:
    """The images of the document, in file order."""
    paths = _paths(root)
    images: list[_Image] = []
    for node in _children(root, "Image"):
        image_id = node.get("ID", "")
        where = f"{url} <Image ID={image_id!r} Name={node.get('Name', '')[:60]!r}>"
        pixels = _children(node, "Pixels")
        if len(pixels) != 1:
            raise ValueError(f"{where}: {len(pixels)} <Pixels> elements; an image has one, which states its size")
        try:
            nx, ny, nz, nt = (int(pixels[0].get(key, "")) for key in ("SizeX", "SizeY", "SizeZ", "SizeT"))
        except ValueError:
            raise ValueError(f"{where}: its <Pixels> does not state SizeX, SizeY, SizeZ and SizeT as whole "
                             f"numbers: {dict(pixels[0].attrib)}") from None
        if nx < 1 or ny < 1:
            raise ValueError(f"{where}: its <Pixels> states the size {ny} x {nx} (SizeY x SizeX)")
        if nz != 1 or nt != 1:
            raise ValueError(f"{where}: SizeZ {nz} and SizeT {nt}; this snippet reads images of one plane, each "
                             "a z plane of the array, and has no place for the planes of a stack or a series")
        refs = [ref.get("ID", "") for ref in _children(node, "AnnotationRef")]
        stated = sorted({paths[ref] for ref in refs if ref in paths})
        if len(stated) != 1:
            raise ValueError(f"{where}: {len(stated)} pixel files stated ({', '.join(stated) or 'none'}) by its "
                             f"{len(refs)} annotations; this snippet finds an image's file by the one "
                             "<CLITransferServerPath><Path> among the annotations it refers to, as "
                             f"omero-cli-transfer writes it. {len(paths)} annotations of the document state a "
                             "path")
        images.append(_Image(image_id, (ny, nx), stated[0], [ref.get("ID", "") for ref in _children(node, "ROIRef")]))
    if not images:
        raise ValueError(f"{url}: no <Image> element; the document's elements are "
                         f"{_counted(_tally([_local(child.tag) for child in root]))}")
    return images


def _number(node: ElementTree.Element, key: str, where: str) -> float:
    try:
        value = float(node.get(key, ""))
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise ValueError(f"{where}: {key} {node.get(key)!r} is not a number")
    return value


def _rois(url: str, root: ElementTree.Element) -> dict[str, list[_Rect]]:
    """ROI ID -> its rectangles. A ROI is the shapes of its <Union>, and every shape must be a Rectangle on the
    one plane of its image, without a Transform."""
    rois: dict[str, list[_Rect]] = {}
    other: dict[str, int] = {}
    for node in _children(root, "ROI"):
        roi_id = node.get("ID", "")
        if roi_id in rois:
            raise ValueError(f"{url}: two <ROI> elements have the ID {roi_id!r}; an image refers to its ROIs by ID")
        rects: list[_Rect] = []
        for union in _children(node, "Union"):
            for shape in union:
                kind = _local(shape.tag)
                where = f"{url} <ROI ID={roi_id!r}> <{kind} ID={shape.get('ID', '')!r}>"
                if kind != "Rectangle":
                    other[kind] = other.get(kind, 0) + 1
                    continue
                if shape.get("Transform") is not None or _children(shape, "Transform"):
                    raise ValueError(f"{where}: a Rectangle with a Transform is not a box along the image's rows "
                                     "and columns; this snippet fills X, Y, Width and Height as they stand")
                for key in ("TheZ", "TheT"):
                    if shape.get(key) not in (None, "0"):
                        raise ValueError(f"{where}: {key} {shape.get(key)!r}, on an image of one plane")
                x, y, width, height = (_number(shape, key, where) for key in ("X", "Y", "Width", "Height"))
                if width <= 0 or height <= 0:
                    raise ValueError(f"{where}: Width {width:g} and Height {height:g}; a box without area "
                                     "encloses no pixel")
                rects.append(_Rect(shape.get("Text"), x, y, width, height))
        rois[roi_id] = rects
    if other:
        raise ValueError(f"{url}: its ROIs hold shapes that are not Rectangle: {_counted(other)}, beside "
                         f"{sum(len(r) for r in rois.values())} Rectangle. This snippet fills boxes; outlines, "
                         "points and masks need a snippet that draws them")
    return rois


def _expand(urls: list[str], io: IO) -> list[str]:
    """The image files the urls stand for, in plane order: the urls in binding order, a glob's files sorted by
    name (`io.expand`), which is the order of tiff-single-plane-glob-i540 and the other one-file-per-plane
    readers. Nothing is left out, so the planes are the raw's whatever the glob matches."""
    files: list[str] = []
    for url in urls:
        try:
            files += io.expand(url)
        except ValueError as e:     # a glob that matches nothing
            raise ValueError(f"the image urls: {e}") from None
    if len(set(files)) != len(files):
        raise ValueError("the image urls (after glob expansion) name the same file twice; a plane is one file")
    return files


def _pair(xml_url: str, images: list[_Image], files: list[str]) -> list[_Image]:
    """The image of every plane file: the one whose Path, from the folder of transfer.xml, is the file. Files and
    images must pair one to one."""
    container, member = _split(xml_url)
    if member is None:
        folder = xml_url[:xml_url.rfind("/") + 1]
    else:
        folder = f"{container}::{member[:member.rfind('/') + 1]}"
    by_file: dict[str, _Image] = {}
    for image in images:
        other = by_file.setdefault(folder + image.path, image)
        if other is not image:
            raise ValueError(f"{xml_url}: <Image ID={other.id!r}> and <Image ID={image.id!r}> both state the "
                             f"pixel file {image.path!r}; a plane is one image")
    offered = (f"The urls after the first stand for {len(files)} files, {files[0]}"
               + (f" to {files[-1]}" if len(files) > 1 else "")
               + f"; the document states {len(images)} images, the first {images[0].id!r} with the file "
                 f"{folder + images[0].path}")
    lone = [url for url in files if url not in by_file]
    if lone:
        raise ValueError(f"{len(lone)} of the {len(files)} image files are the pixel file of no <Image> of "
                         f"{xml_url}: {_some(lone)}. Nothing states their boxes, or that they have none. "
                         f"{offered}. Give the urls of the files that the images' <Path> name, taken from the "
                         "folder of transfer.xml")
    have = set(files)
    missing = [f"{image.id} ({image.path})" for url, image in by_file.items() if url not in have]
    if missing:
        raise ValueError(f"{xml_url}: {len(missing)} of its {len(images)} images have no pixel file among the "
                         f"image urls: {_some(missing)}. {offered}. The planes must be the pack's images one "
                         "to one: give the urls that stand for every pixel file, as the raw array has them")
    return [by_file[url] for url in files]


def _strings(value: object, what: str) -> list[str]:
    if not (isinstance(value, list) and value and all(isinstance(v, str) and v for v in value)
            and len(set(value)) == len(value)):
        raise ValueError(f"params.{what} must be a list of different class names, got {value!r}")
    return list(value)


def _roi_value(xml_url: str, roi_id: str) -> int:
    """The label value of a ROI's boxes in instance mode: the number of its ID ('lsid:10505' is 10505)."""
    digits = roi_id.rsplit(":", 1)[-1]
    if not (digits.isascii() and digits.isdigit()) or not 1 <= int(digits) <= MAX_VALUE:
        raise ValueError(f"{xml_url}: the ROI ID {roi_id!r} does not end in a whole number from 1 to {MAX_VALUE}; "
                         "boxes 'instance' fills a box with the number of its ROI's ID (10505 for 'lsid:10505')")
    return int(digits)


class _Boxes:
    """Filled boxes on the planes of a stack, each plane a (ny, nx) grid. A pixel holds the value of the smallest
    box of its plane that covers it (boxes are painted largest first, file order breaking ties); 0 where none
    does."""
    axes = "zyx"                # also for a pack of one image
    voxel_size_nm = None        # not read: the packs this was written for state no PhysicalSize
    access = "plane"            # the boxes are in memory after open: a whole plane costs no more than a part of it
    dtype = np.dtype("uint32")

    def __init__(self, n_planes: int, grid: tuple[int, int], planes: dict[int, list[tuple[int, int, int, int, int]]]):
        self.shape = (n_planes,) + grid
        self._planes: dict[int, np.ndarray] = {}        # plane: rows of y0, x0, y1, x1, value; largest box first
        for z, rows in planes.items():
            b = np.array(rows, np.int64)
            self._planes[z] = b[np.argsort(-(b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1]), kind="stable")]

    def _plane(self, z: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0:y1 and columns x0:x1 of plane z."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        for by0, bx0, by1, bx1, value in self._planes[z].tolist():
            if by0 < y1 and by1 > y0 and bx0 < x1 and bx1 > x0:
                out[max(by0, y0) - y0:min(by1, y1) - y0, max(bx0, x0) - x0:min(bx1, x1) - x0] = value
        return out

    def read(self, region: Region) -> np.ndarray:
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        zs, rows, cols = (np.atleast_1d(a) for a in asked)
        out = np.zeros((len(zs), len(rows), len(cols)), self.dtype)
        if out.size:
            y0, y1, x0, x1 = int(rows.min()), int(rows.max()) + 1, int(cols.min()), int(cols.max()) + 1
            for i, z in enumerate(zs.tolist()):
                if z in self._planes:
                    out[i] = self._plane(z, y0, y1, x0, x1)[np.ix_(rows - y0, cols - x0)]
        return out[tuple(0 if a.ndim == 0 else slice(None) for a in asked)]


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    mode, outside_declared = p.get("boxes"), p.get("outside_boxes", 0)
    classes = _strings(p["classes"], "classes") if p.get("classes") is not None else None
    if mode is not None and mode not in MODES:
        raise ValueError(f"params.boxes must be 'semantic' or 'instance', got {mode!r}")
    if isinstance(outside_declared, bool) or not isinstance(outside_declared, int) or outside_declared < 0:
        raise ValueError(f"params.outside_boxes must be a whole number, 0 or more, got {outside_declared!r}")
    if len(src.urls) < 2:
        raise ValueError(f"{SNIPPET} reads the transfer.xml of an OMERO transfer pack (the first url) and then "
                         "the image files the array is made of, one per z plane (the urls of the raw array, "
                         f"e.g. <zip url>::pixel_images/*.tiff), got {len(src.urls)} url(s)")
    xml_url = src.urls[0]
    if any(ch in (_split(xml_url)[1] or "") for ch in GLOB_CHARS):
        raise ValueError(f"the first url must be the one transfer.xml of the pack, not a glob: {xml_url}")

    root = _document(xml_url, _fetch_bytes(io, xml_url))
    images = _images(xml_url, root)
    rois = _rois(xml_url, root)

    # every ROI belongs to an image, and every image's ROIs are there
    referred = {ref for image in images for ref in image.rois}
    dangling = [f"{image.id} -> {ref}" for image in images for ref in image.rois if ref not in rois]
    if dangling:
        raise ValueError(f"{xml_url}: {len(dangling)} <ROIRef> name a ROI that the document does not hold: "
                         f"{_some(dangling)}")
    unused = [roi_id for roi_id in rois if roi_id not in referred]
    if unused:
        raise ValueError(f"{xml_url}: {len(unused)} of its {len(rois)} ROIs are referred to by no <Image>, so "
                         f"their boxes lie on no plane: {_some(unused)}")

    # the classes: what the Text of the rectangles offers
    texts = _tally([rect.text if rect.text is not None else "(no Text)" for rects in rois.values() for rect in rects])
    offer = (f"The Rectangle elements of {xml_url} have the Text values {_counted(texts)}" if texts
             else f"{xml_url} holds no Rectangle")
    if mode is None:
        raise ValueError("params.boxes is required: 'semantic' fills a box with the 1-based position of its Text "
                         "in params.classes, 'instance' with the number of its ROI's ID. " + offer)
    if mode == "semantic" and classes is None:
        raise ValueError("params.classes is required with boxes 'semantic': the Text values in class id order "
                         "(id = position, from 1). " + offer)
    if classes is not None:
        unlisted = {text: n for text, n in texts.items() if text not in classes}
        if unlisted:
            raise ValueError(f"params.classes {classes} does not list the Text of {sum(unlisted.values())} "
                             f"Rectangle elements: {_counted(unlisted)}. {offer}; a rectangle without Text has "
                             "no class")

    numbers: dict[str, int] = {}
    if mode == "instance":
        owner: dict[int, str] = {}
        for roi_id in rois:
            numbers[roi_id] = _roi_value(xml_url, roi_id)
            other = owner.setdefault(numbers[roi_id], roi_id)
            if other != roi_id:
                raise ValueError(f"{xml_url}: the ROIs {other!r} and {roi_id!r} have one number; boxes 'instance' "
                                 "fills a box with the number of its ROI's ID, which must be one ROI's")

    files = _expand(list(src.urls[1:]), io)
    planes_of = _pair(xml_url, images, files)
    grids = _tally([f"{ny} x {nx}" for ny, nx in (image.grid for image in planes_of)])
    if len(grids) != 1:
        raise ValueError(f"{xml_url}: its images are of several sizes (SizeY x SizeX, with the number of "
                         f"images): {_counted(grids)}. An array has one shape: give the urls of the files of one "
                         "size, one array per size")
    ny, nx = planes_of[0].grid

    # each plane's boxes on the grid
    planes: dict[int, list[tuple[int, int, int, int, int]]] = {}
    outside: list[str] = []
    for z, image in enumerate(planes_of):
        for roi_id in image.rois:
            for rect in rois[roi_id]:
                # edges, not pixel indices: pixel i spans i to i + 1, and a box holds every pixel its inside
                # reaches into
                x0, x1 = math.floor(rect.x), math.ceil(rect.x + rect.width)
                y0, y1 = math.floor(rect.y), math.ceil(rect.y + rect.height)
                if x1 <= 0 or y1 <= 0 or x0 >= nx or y0 >= ny:
                    outside.append(f"{image.id} {roi_id} Text {rect.text!r} {rect.edges()}")
                    continue
                value = numbers[roi_id] if classes is None or mode == "instance" else classes.index(rect.text) + 1
                # a box over the edge keeps its part inside
                planes.setdefault(z, []).append((max(y0, 0), max(x0, 0), min(y1, ny), min(x1, nx), value))
    if len(outside) != outside_declared:
        raise ValueError(f"{xml_url}: {len(outside)} boxes lie wholly outside their image of {ny} x {nx} (SizeY x "
                         f"SizeX), not params.outside_boxes {outside_declared}: {_some(outside)}. X and Y are a "
                         "box's left and top edge in pixels of its image. Such a box keeps no pixel and is left "
                         f"out; set params.outside_boxes to {len(outside)} when these are the pack's stray "
                         "boxes, so that none is left out unseen")
    return _Boxes(len(files), (ny, nx), planes)
