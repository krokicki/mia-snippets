"""One OME-TIFF time-lapse file at a plain URL, presented whole as one array with a t axis, opened by range and
staged whole with `io.fetch` at its first pixel read.

The array's axes are t, c, z, y, x in that order: t always (the OME-XML's SizeT), c and z where the file has more
than one channel or plane (SizeC, SizeZ). A movie of four channels is tcyx, a label movie tyx.

The order of the frames is the file's own. The OME-XML in the first page's ImageDescription says which page (IFD)
holds which plane: its `TiffData` elements (IFD, FirstT, FirstC, FirstZ, PlaneCount) and the `DimensionOrder` in
which the planes of one such block follow each other. Frame i of the array is the planes whose T index is i; no
name and no page is sorted or counted by this reader in any other way.

A TIFF has no table of its pages: each IFD points at the next, and in a file written page after page they lie
between the pages' data. Finding the page of a late frame by range requests is one request per 1 MiB block in
front of it, one after the other. So this reader never looks a page up by range. Opening reads the first page's
tags and the OME-XML by range and stages nothing; the first read of pixels stages the file whole (requests of
8 MiB, several at once, tried again when the transfer is cut) and every read walks the IFDs of the local copy and
decodes of each page only the strips or tiles its box touches."""
from __future__ import annotations

import operator
import threading
import time
from pathlib import Path
from typing import Callable, TypeVar
from xml.etree import ElementTree

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "ome-tiff-time-series-staged-i1716"
ORDERS = ("XYZCT", "XYZTC", "XYCZT", "XYCTZ", "XYTZC", "XYTCZ")       # what OME's DimensionOrder may be
TYPES = {"int8": "int8", "int16": "int16", "int32": "int32", "uint8": "uint8", "uint16": "uint16",
         "uint32": "uint32", "float": "float32", "double": "float64", "bit": "bool"}     # OME Pixels Type -> numpy
NM = {"pm": 1e-3, "Å": 0.1, "nm": 1.0, "µm": 1e3, "μm": 1e3, "um": 1e3, "mm": 1e6, "cm": 1e7, "m": 1e9}
JPEG = (6, 7, 33007, 34892)     # compressions whose segments need the page's tables: such a page is decoded whole
WAITS = (15.0, 60.0, 120.0)     # seconds before each further try of a staging that failed in transit
T = TypeVar("T")


def _transient(e: Exception) -> bool:
    """A failure worth asking again for: the HTTP client's transport errors (a timeout, a connection dropped or
    cut inside a body, a proxy's 502) and 5xx/429 answers. Told by class name, since a snippet may not import
    the client."""
    names = {c.__name__ for c in type(e).__mro__}
    status = getattr(getattr(e, "response", None), "status_code", None)
    return "TransportError" in names or ("HTTPStatusError" in names and isinstance(status, int)
                                         and (status >= 500 or status == 429))


def _retry(step: Callable[[], T]) -> T:
    """`step()`, tried again after each of WAITS while it fails in transit; any other error (the byte cap, a
    host that is not allowed, a 404) is raised at once, and so is the failure of the last try."""
    for wait in WAITS:
        try:
            return step()
        except Exception as e:
            if not _transient(e):
                raise
            time.sleep(wait)
    return step()


def _local(tag: str) -> str:
    """An element's name without its XML namespace."""
    return tag.rsplit("}", 1)[-1]


def _children(element: ElementTree.Element, name: str) -> list[ElementTree.Element]:
    return [child for child in element if _local(child.tag) == name]


def _span(key: int | slice, n: int) -> tuple[int, int, int | slice]:
    """The indices lo..hi-1 that `key` needs of an axis of n, and `key` as an index into those."""
    if isinstance(key, slice):
        idx = range(n)[key]
        if not len(idx):
            return 0, 0, slice(0, 0)
        lo, hi = min(idx[0], idx[-1]), max(idx[0], idx[-1]) + 1
        stop = idx.stop - lo
        return lo, hi, slice(idx.start - lo, stop if stop >= 0 else None, idx.step)
    i = operator.index(key)
    i += n if i < 0 else 0
    if not 0 <= i < n:
        raise IndexError(f"index {key} out of range for an axis of {n}")
    return i, i + 1, 0


def _describe(i: int, image: ElementTree.Element) -> str:
    """One line on an OME Image, for an error that lists what the file holds."""
    pixels = _children(image, "Pixels")
    a = pixels[0].attrib if pixels else {}
    sizes = " ".join(f"{letter}={a.get('Size' + letter, '?')}" for letter in "TCZYX")
    name = "".join(ch if ch.isprintable() else "?" for ch in image.attrib.get("Name") or image.attrib.get("ID")
                   or "(unnamed)")[:60]
    return f"{i}: {name!r} {sizes} {a.get('Type', '?')}"


class _Series:
    access = "file"         # a read of pixels costs the file: its pages are found on a local copy only

    def __init__(self, head: tifffile.TiffFile, url: str, io: IO, image: int | None):
        """`head` is the file as it was opened (by range, where the host serves ranges): of it only the first
        page's tags and its ImageDescription are read, and it is not kept."""
        self._url, self._io = url, io
        self._tif: tifffile.TiffFile | None = None      # the staged copy, from the first read of pixels on
        self._pages: dict[int, tifffile.TiffPage] = {}  # page index -> the page, once read and checked
        self._lock = threading.Lock()       # one plane at a time: looking a page up moves the file's position
        self._xml = head.pages[0].description or ""
        root = self._ome()
        images = _children(root, "Image")
        listed = "; ".join(_describe(i, im) for i, im in enumerate(images))
        if not images:
            other = _children(root, "BinaryOnly")
            where = (f": it is a BinaryOnly file whose metadata is in {other[0].attrib.get('MetadataFile')!r}, "
                     "which this reader does not take") if other else ""
            raise ValueError(f"{url}: the OME-XML holds no Image{where}")
        if image is None:
            if len(images) > 1:
                raise ValueError(f"{url}: the file holds {len(images)} OME Images; set params.image, the 0-based "
                                 f"index of the one to present (with a reason in the binding): {listed}")
            image = 0
        elif not 0 <= image < len(images):
            raise ValueError(f"{url}: params.image {image} is not an Image of the file, which holds "
                             f"{len(images)} (image is 0..{len(images) - 1}): {listed}")
        what = f"OME Image {_describe(image, images[image])}"
        pixels = _children(images[image], "Pixels")
        if len(pixels) != 1:
            raise ValueError(f"{url}: {what} has {len(pixels)} Pixels elements, not one")
        a = pixels[0].attrib
        try:
            sizes = {letter: int(a["Size" + letter]) for letter in "TCZYX"}
        except (KeyError, ValueError) as e:
            raise ValueError(f"{url}: {what}: the Pixels element does not give SizeT, SizeC, SizeZ, SizeY and "
                             f"SizeX as whole numbers ({type(e).__name__}: {e})") from None
        order = a.get("DimensionOrder")
        if order not in ORDERS or min(sizes.values()) < 1:
            raise ValueError(f"{url}: {what}: DimensionOrder {order!r} and sizes {sizes} are not what OME allows "
                             f"(one of {', '.join(ORDERS)}; every size at least 1)")
        if a.get("Type") not in TYPES:
            raise ValueError(f"{url}: {what}: this reader does not read pixels of OME Type {a.get('Type')!r} "
                             f"(it reads {', '.join(TYPES)})")
        samples = [c.attrib.get("SamplesPerPixel", "1") for c in _children(pixels[0], "Channel")]
        if any(s != "1" for s in samples):
            raise ValueError(f"{url}: {what}: its channels have SamplesPerPixel {samples}: several channels lie in "
                             "one page (RGB), and this reader reads pages of one sample per pixel")
        self.dtype = np.dtype(TYPES[a["Type"]])
        self._sizes = sizes
        self.axes = "".join(letter.lower() for letter in "TCZYX" if letter in "TYX" or sizes[letter] > 1)
        self.shape = tuple(sizes[letter.upper()] for letter in self.axes)
        self._what = what
        self._ifd = self._planes(root, pixels[0], order)        # (T, C, Z) -> index of the page, -1 where none
        self.voxel_size_nm = self._voxel_size(a)

    def __del__(self) -> None:      # the harness never closes arrays; the staged file's handle goes with the array
        tif = getattr(self, "_tif", None)
        if tif is not None:
            tif.close()

    def _ome(self) -> ElementTree.Element:
        """The root of the OME-XML in the first page's ImageDescription."""
        try:
            root = ElementTree.fromstring(self._xml)
        except ElementTree.ParseError as e:
            root, why = None, f"it is not XML ({e})"
        else:
            why = f"its root element is {_local(root.tag)!r}"
        if root is None or _local(root.tag) != "OME":
            start = " ".join(self._xml[:120].split())
            raise ValueError(f"{self._url}: not an OME-TIFF: the first page's ImageDescription is not OME-XML "
                             f"({why}; it starts {start!r}). {NAME} takes the order of the frames from OME-XML "
                             "and reads no other TIFF")
        return root

    def _planes(self, root: ElementTree.Element, pixels: ElementTree.Element, order: str) -> np.ndarray:
        """Which page (IFD of the file's main chain) holds plane (t, c, z), from the TiffData elements. A block
        starts at its First indices on page `IFD` and its planes follow in DimensionOrder, whose third letter runs
        fastest; PlaneCount is 1 when only IFD is given and all the planes that follow when neither is."""
        slow_first = order[:1:-1]                                # XYZCT -> "TCZ": the slowest index first
        shape = tuple(self._sizes[letter] for letter in slow_first)
        total = int(np.prod(shape))
        ifd = np.full(total, -1, np.int64)
        blocks = _children(pixels, "TiffData")
        if not blocks:
            raise ValueError(f"{self._url}: {self._what} has no TiffData element: the OME-XML does not say that "
                             "its planes are pages of this file")
        parts = self._url.split("/")
        own = {part.lower() for part in parts[-2:]}     # .../files/<name>/content (Zenodo's API) or .../<name>
        for block in blocks:
            b = block.attrib
            for uuid in _children(block, "UUID")[:1]:
                name = uuid.attrib.get("FileName", "")
                here = (uuid.text or "").strip() == root.attrib.get("UUID") or name.rsplit("/", 1)[-1].lower() in own
                if not here:
                    raise ValueError(f"{self._url}: {self._what} has planes in another file ({name!r}): a "
                                     "multi-file OME-TIFF, which this reader of one file does not join")
            try:
                first = [int(b.get("First" + letter, 0)) for letter in slow_first]
                page = int(b.get("IFD", 0))
                count = int(b["PlaneCount"]) if "PlaneCount" in b else 1 if "IFD" in b else None
            except ValueError:
                raise ValueError(f"{self._url}: {self._what}: a TiffData element has attributes that are not "
                                 f"whole numbers: {dict(b)}") from None
            if page < 0 or any(not 0 <= i < n for i, n in zip(first, shape)):
                continue        # a block for planes the Pixels element does not have (ImageJ leaves them on a crop)
            start = int(np.ravel_multi_index(first, shape))
            count = total - start if count is None else min(count, total - start)
            ifd[start:start + count] = np.arange(page, page + count)
        return np.moveaxis(ifd.reshape(shape), [slow_first.index(letter) for letter in "TCZ"], [0, 1, 2])

    def _voxel_size(self, a: dict[str, str]) -> dict[str, float] | None:
        """PhysicalSizeX/Y/Z in nm, per spatial axis of the array; an axis the OME-XML gives no positive length
        in a unit of length for (a missing value, 'pixel', 'reference frame') has no entry."""
        out: dict[str, float] = {}
        for axis in (axis for axis in "zyx" if axis in self.axes):
            unit = NM.get(a.get(f"PhysicalSize{axis.upper()}Unit", "µm"))
            try:
                size = float(a[f"PhysicalSize{axis.upper()}"])
            except (KeyError, ValueError):
                continue
            if unit and 0 < size < float("inf"):
                out[axis] = size * unit
        return out or None

    def _staged(self) -> tifffile.TiffFile:
        """The file's local copy, staged whole at the first read of pixels and kept open. It is the file that was
        opened: its first page carries the OME-XML the array was built from."""
        if self._tif is None:
            path: Path = _retry(lambda: self._io.fetch(self._url))
            tif = tifffile.TiffFile(path)
            try:
                same = (tif.pages[0].description or "") == self._xml
            except BaseException:
                tif.close()
                raise
            if not same:
                tif.close()
                raise ValueError(f"{self._url}: the file as staged does not carry the OME-XML it was opened with: "
                                 "it changed at its host between the open and the read")
            self._tif = tif
        return self._tif

    def _page(self, index: int, at: str) -> tifffile.TiffPage:
        """Page `index` of the staged file with all its tags, checked against the OME-XML: found by following
        the IFDs on disk from the last one seen."""
        if index not in self._pages:
            tif = self._staged()
            try:
                page = tif.pages[index]
            except IndexError:
                raise ValueError(f"{at} is page {index} by the OME-XML, and the file has no such page (it has "
                                 f"{len(tif.pages)})") from None
            height, width = self._sizes["Y"], self._sizes["X"]
            if not isinstance(page, tifffile.TiffPage) or page.samplesperpixel != 1 or page.imagedepth != 1 \
                    or (page.imagelength, page.imagewidth) != (height, width) or page.dtype != self.dtype:
                has = (f"{page.imagelength}x{page.imagewidth} {page.dtype}, {page.samplesperpixel} sample(s) per "
                       f"pixel" if isinstance(page, tifffile.TiffPage) else type(page).__name__)
                raise ValueError(f"{at}: page {index} is {has}, not the {height}x{width} {self.dtype.name} of one "
                                 f"sample per pixel that the OME-XML states")
            self._pages[index] = page
        return self._pages[index]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region {sorted(region)} names axes the array ({self.axes}) does not have")
        outer = tuple(region.get(axis, slice(None)) if axis in self.axes else 0 for axis in "tcz")
        where = np.arange(self._ifd.size).reshape(self._ifd.shape)[outer]      # the planes asked for, by position
        y0, y1, ykey = _span(region.get("y", slice(None)), self._sizes["Y"])
        x0, x1, xkey = _span(region.get("x", slice(None)), self._sizes["X"])
        inner = np.empty((y1 - y0, x1 - x0), self.dtype)[ykey, xkey].shape
        out = np.empty((int(np.size(where)),) + inner, self.dtype)
        for i, plane in enumerate(np.ravel(where)):
            out[i] = self._box(int(plane), y0, y1, x0, x1)[ykey, xkey]
        return out.reshape(np.shape(where) + inner)

    def _box(self, plane: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1-1 and columns x0..x1-1 of one plane, decoded from the strips or tiles that hold them."""
        t, c, z = (int(i) for i in np.unravel_index(plane, self._ifd.shape))
        index = int(self._ifd[t, c, z])
        at = f"{self._url}: plane t={t} c={c} z={z}"
        if index < 0:
            raise ValueError(f"{at}: no TiffData element of {self._what} names a page for it")
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        with self._lock:
            page = self._page(index, at)
            height, width = self._sizes["Y"], self._sizes["X"]
            if not out.size:
                return out
            if page.compression in JPEG:
                return np.asarray(page.asarray())[y0:y1, x0:x1]
            if page.is_tiled:
                across = -(-width // page.tilewidth)
                segments = [row * across + col for row in range(y0 // page.tilelength, (y1 - 1) // page.tilelength + 1)
                            for col in range(x0 // page.tilewidth, (x1 - 1) // page.tilewidth + 1)]
            else:
                rows = min(int(page.rowsperstrip), height)
                segments = list(range(y0 // rows, (y1 - 1) // rows + 1))
            offsets, counts = page.dataoffsets, page.databytecounts
            if len(offsets) != len(counts) or segments[-1] >= len(offsets):
                raise ValueError(f"{at}: page {index} lists {len(offsets)} strip or tile offsets and {len(counts)} "
                                 f"byte counts, and the box needs number {segments[-1]}")
            fh = self._staged().filehandle
            for i in segments:
                data = None
                if offsets[i] and counts[i]:        # a segment without bytes is one that was never written: zeros
                    fh.seek(offsets[i])
                    data = fh.read(counts[i])
                    if len(data) != counts[i]:
                        raise OSError(f"{at}: page {index}, segment {i}: {len(data)} of {counts[i]} bytes read")
                segment, (_, _, top, left, _), _ = page.decode(data, i)
                if segment is None:
                    continue
                part = np.asarray(segment)[0, :height - top, :width - left, 0]     # (depth, rows, columns, samples)
                a0, a1 = max(top, y0), min(top + part.shape[0], y1)
                b0, b1 = max(left, x0), min(left + part.shape[1], x1)
                if a0 < a1 and b0 < b1:
                    out[a0 - y0:a1 - y0, b0 - x0:b1 - x0] = part[a0 - top:a1 - top, b0 - left:b1 - left]
        return out


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, the whole series of one OME-TIFF, got {len(src.urls)} urls; "
                         "a series in several files is another reader's")
    url = src.urls[0]
    if "::" in url:
        raise ValueError(f"{NAME} reads one OME-TIFF at a plain URL, not a zip member or a glob: {url} "
                         "(ome-tiff-time-series-i1290 reads a zip member)")
    image = src.params.get("image")
    if image is not None and (isinstance(image, bool) or not isinstance(image, int)):
        raise ValueError(f"{url}: params.image must be an integer (0-based), got {image!r}")
    try:                    # the first page's tags and the OME-XML, by range: nothing is staged to open
        source = io.open(url)
        try:
            with tifffile.TiffFile(source) as head:
                return _Series(head, url, io, image)
        finally:
            source.close()
    except NeedsFetch:      # a host without Range or a length: nothing of the file can be read in part
        with tifffile.TiffFile(_retry(lambda: io.fetch(url))) as head:
            return _Series(head, url, io, image)
