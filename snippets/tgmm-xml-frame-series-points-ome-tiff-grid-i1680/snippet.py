"""A label only: a series of TGMM tracking documents (`GMEMfinalResult_frame####.xml`, one per time point: a
`<document>` of `<GaussianMixtureModel .../>` elements, one per tracked nucleus) as ONE array with a t axis, the
nuclei of each document marked as instance ids on the grid of the OME-TIFF time-lapse file they were tracked on.

`urls` are the documents (plain urls, zip members, or a glob over a directory or a zip) and the OME-TIFF, in any
order. A document is a url whose name ends in `frame<number>.xml`; the one url that is not is the OME-TIFF, of which
the first page's tags and the OME-XML are read, never a pixel: SizeT, SizeZ, SizeY and SizeX are the array's shape
(axes t, z, y, x; no z where SizeZ is 1; never c).

The order of the frames is the number in each document's name, compared as a number: the document numbered n is
frame n, the planes of the OME-TIFF with T index n. Every T index must have exactly one document.

Nothing but the directory listing and the OME-TIFF's header is read at open. A document is read, whole, when a
region of its frame is read, and checked then. Each element marks one voxel with its 1-based position in its
document; every other voxel is 0, and a document without elements is a frame of zeros. The centroid is the attribute
`m`, three numbers in voxels of the grid, each rounded to the nearest whole number. Which number is the column, the
row and the plane is `params.m_order`: `xyz` (the default, TGMM's own names: column x, row y, plane z) or another
order where the stacks were stored otherwise. With `radius`, every voxel within that many voxels of an element's
voxel is marked too (a ball).
"""
from __future__ import annotations

import math
import operator
import re
import threading
from collections import OrderedDict
from typing import BinaryIO
from xml.etree import ElementTree

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tgmm-xml-frame-series-points-ome-tiff-grid-i1680"
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
ROOT, NUCLEUS = "document", "GaussianMixtureModel"
XML_MAX = 256 << 20                     # a nucleus is about 450 bytes; more than this is not one frame's document
SHOWN = 20                              # entries listed in an error at most
HELD = 4                                # frames whose centroids are kept in memory once read
NUMBER = re.compile(r"[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?")
FRAME = re.compile(r"frame([0-9]+)\.xml$", re.IGNORECASE)   # GMEMfinalResult_frame0012.xml
ORDERS = ("xyz", "xzy", "yxz", "yzx", "zxy", "zyx")
NM = {"pm": 1e-3, "Å": 0.1, "nm": 1.0, "µm": 1e3, "μm": 1e3, "um": 1e3, "mm": 1e6, "cm": 1e7, "m": 1e9}
READS = (f"{NAME} reads a series of TGMM tracking documents (<document> holding one <GaussianMixtureModel "
         "m=\"x y z\" dims=\"3\" scale=\"1 1 1\" .../> per nucleus), one per time point, each named "
         "...frame<number>.xml, and the one OME-TIFF time-lapse file they were tracked on")
Index = int | slice
Points = tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]   # number, plane, row, column of each nucleus, ascending
WEIGHT = ("nu", "beta", "alpha")        # all three 0: a Gaussian that TGMM fitted to nothing, which is no nucleus


def _file(io: IO, url: str) -> BinaryIO:
    """The file, seekable: by range, or staged whole when ranges will not do."""
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range
        return open(io.fetch(url), "rb")


def _name(url: str) -> str:
    """The file name of a url or of a zip member, without a query or a fragment."""
    return re.split(r"[?#]", url.rsplit("::", 1)[-1].rsplit("/", 1)[-1])[0]


def _runs(numbers: list[int]) -> str:
    """Whole numbers as their runs: 0-30, 32, 40-41; at most SHOWN runs."""
    runs: list[list[int]] = []
    for n in sorted(set(numbers)):
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    text = ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in runs[:SHOWN])
    return text + (f", ... ({len(runs) - SHOWN} more runs)" if len(runs) > SHOWN else "")


def _local(tag: str) -> str:
    """An element's name without its XML namespace."""
    return tag.rsplit("}", 1)[-1]


def _children(element: ElementTree.Element, name: str) -> list[ElementTree.Element]:
    return [child for child in element if _local(child.tag) == name]


def _describe(i: int, image: ElementTree.Element) -> str:
    """One line on an OME Image, for an error that lists what the file holds."""
    pixels = _children(image, "Pixels")
    a = pixels[0].attrib if pixels else {}
    sizes = " ".join(f"{letter}={a.get('Size' + letter, '?')}" for letter in "TCZYX")
    return f"{i}: {image.attrib.get('Name') or image.attrib.get('ID') or '(unnamed)'!r} {sizes} {a.get('Type', '?')}"


def _grid(io: IO, url: str, image: int | None) -> tuple[dict[str, int], dict[str, float] | None]:
    """SizeT, SizeZ, SizeY and SizeX of one Image of an OME-TIFF and its voxel size in nm, from the OME-XML in the
    first page's ImageDescription. No other page is looked at and no pixel is read."""
    with _file(io, url) as fh:
        head = fh.read(4)
        if head not in TIFF:
            raise ValueError(f"{url}: not a TIFF (it starts {head!r}); {READS}. A document's name ends in "
                             "frame<number>.xml, and the one url that is not a document must be the OME-TIFF")
        fh.seek(0)
        with tifffile.TiffFile(fh) as tif:
            text = tif.pages[0].description or ""
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as e:
        root, why = None, f"it is not XML ({e})"
    else:
        why = f"its root element is {_local(root.tag)!r}"
    if root is None or _local(root.tag) != "OME":
        raise ValueError(f"{url}: not an OME-TIFF: the first page's ImageDescription is not OME-XML ({why}; it "
                         f"starts {' '.join(text[:120].split())!r}). {NAME} takes the grid and the number of "
                         "frames from the OME-XML's SizeT, SizeZ, SizeY and SizeX, and reads no other TIFF")
    images = _children(root, "Image")
    listed = "; ".join(_describe(i, im) for i, im in enumerate(images[:SHOWN]))
    if not images:
        raise ValueError(f"{url}: the OME-XML holds no Image")
    if image is None:
        if len(images) > 1:
            raise ValueError(f"{url}: the file holds {len(images)} OME Images; set params.image, the 0-based index "
                             f"of the one the raw is bound with (with a reason in the binding): {listed}")
        image = 0
    elif not 0 <= image < len(images):
        raise ValueError(f"{url}: params.image {image} is not an Image of the file, which holds {len(images)} "
                         f"(image is 0..{len(images) - 1}): {listed}")
    what = f"OME Image {_describe(image, images[image])}"
    pixels = _children(images[image], "Pixels")
    if len(pixels) != 1:
        raise ValueError(f"{url}: {what} has {len(pixels)} Pixels elements, not one")
    a = pixels[0].attrib
    try:
        sizes = {letter: int(a["Size" + letter]) for letter in "TZYX"}
    except (KeyError, ValueError) as e:
        raise ValueError(f"{url}: {what}: the Pixels element does not give SizeT, SizeZ, SizeY and SizeX as whole "
                         f"numbers ({type(e).__name__}: {e})") from None
    if min(sizes.values()) < 1:
        raise ValueError(f"{url}: {what}: sizes {sizes} are not what OME allows (every size at least 1)")
    voxel: dict[str, float] = {}
    for axis in (axis for axis in "zyx" if axis != "z" or sizes["Z"] > 1):
        unit = NM.get(a.get(f"PhysicalSize{axis.upper()}Unit", "µm"))    # µm is OME's default
        try:
            size = float(a[f"PhysicalSize{axis.upper()}"])
        except (KeyError, ValueError):
            continue
        if unit and 0 < size < float("inf"):        # 'pixel' and 'reference frame' are no lengths: no entry
            voxel[axis] = size * unit
    return sizes, voxel or None


def _numbers(text: str | None, count: int) -> list[float] | None:
    """`count` numbers separated by blanks, or None when the text is anything else."""
    fields = (text or "").split()
    if len(fields) != count or not all(NUMBER.fullmatch(field) for field in fields):
        return None
    return [float(field) for field in fields]


def _centroids(data: bytes, url: str) -> list[tuple[int, str, list[float]]]:
    """The 1-based position, the id attribute and the centroid m of each nucleus of one document, in document order,
    each checked: three dimensions, a scale of 1 1 1 and three numbers. An element whose nu, beta and alpha are all 0
    is a Gaussian fitted to nothing (TGMM writes it with m="-1 1 1"): it is no nucleus and is left out, the others
    keeping their positions. A document without elements is an empty list: a frame in which no nucleus is tracked."""
    if len(data) > XML_MAX:
        raise ValueError(f"{url}: more than {XML_MAX} bytes, not one frame's TGMM document")
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{url}: the document declares a DOCTYPE or an entity, which a TGMM document does not; it "
                         "is not parsed")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{url}: does not parse as XML ({e}): starts {data[:40]!r}; {READS}") from None
    tags: dict[str, int] = {}
    for child in root:
        tags[child.tag] = tags.get(child.tag, 0) + 1
    if root.tag != ROOT or set(tags) - {NUCLEUS}:
        found = ", ".join(f"<{tag}> ({n})" for tag, n in sorted(tags.items())[:SHOWN]) or "no elements"
        raise ValueError(f"{url}: the root element is <{root.tag}> and holds {found}; {READS}")
    nuclei: list[tuple[int, str, list[float]]] = []
    for number, e in enumerate(root, 1):
        ident = e.get("id", "?")
        what = f"{url}: element {number} of {len(root)} (id {ident[:40]!r})"
        m = _numbers(e.get("m"), 3)
        if e.get("dims", "3").strip() != "3" or m is None:
            raise ValueError(f"{what} has dims {e.get('dims')!r} and m {str(e.get('m'))[:80]!r}; a nucleus has "
                             f"dims=\"3\" and a centroid m of three numbers; {READS}")
        if e.get("scale") is not None and _numbers(e.get("scale"), 3) != [1.0, 1.0, 1.0]:
            raise ValueError(f"{what} has scale {str(e.get('scale'))[:80]!r}; this snippet reads documents whose "
                             "scale is 1 1 1, where m is in voxels of the grid. With another scale it is not "
                             "known whether m counts voxels or scaled units, and no file with one was seen")
        if all(_numbers(e.get(name), 1) == [0.0] for name in WEIGHT):
            continue
        nuclei.append((number, ident, m))
    return nuclei


class _Series:
    """Instance ids on t, z, y, x: at the voxel of each nucleus of frame t's document (or in a ball around it) the
    element's 1-based position in that document; every other voxel 0."""
    access: str = "frame"       # a read costs the document of its frame, whole, and nothing of any other frame
    dtype: np.dtype = np.dtype("uint32")    # a frame's number of nuclei is not known before its document is read

    def __init__(self, io: IO, documents: list[str], sizes: dict[str, int], voxel: dict[str, float] | None,
                 order: str, radius: int) -> None:
        self._io, self._documents, self._order, self._radius = io, documents, order, radius
        self._grid = (sizes["Z"], sizes["Y"], sizes["X"])
        self.axes: str = "tzyx" if sizes["Z"] > 1 else "tyx"       # as ome-tiff-time-series-i1290 shapes the raw
        self.shape: tuple[int, ...] = (sizes["T"],) + (self._grid if sizes["Z"] > 1 else self._grid[1:])
        self.voxel_size_nm: dict[str, float] | None = voxel
        self._held: OrderedDict[int, Points] = OrderedDict()
        self._lock = threading.Lock()

    def frame_points(self, t: int) -> Points:
        """Number (the 1-based position in the document), plane, row and column of every nucleus of frame t's
        document. Reads the document, whole, unless it is one of the last HELD frames read."""
        with self._lock:
            if t in self._held:
                self._held.move_to_end(t)
                return self._held[t]
            url = self._documents[t]
            with _file(self._io, url) as fh:
                nuclei = _centroids(fh.read(XML_MAX + 1), url)
            # a voxel's centre is at its index: m rounds to the nearest whole number
            by = {letter: np.array([math.floor(m[i] + 0.5) for _, _, m in nuclei], np.int64)
                  for i, letter in enumerate(self._order)}
            z, y, x = by["z"], by["y"], by["x"]
            nz, ny, nx = self._grid
            outside = np.flatnonzero(~((z >= 0) & (z < nz) & (y >= 0) & (y < ny) & (x >= 0) & (x < nx)))
            if outside.size:
                number, ident, m = nuclei[int(outside[0])]
                is_ = {"x": f"a column from 0 to {nx - 1}", "y": f"a row from 0 to {ny - 1}",
                       "z": f"a plane from 0 to {nz - 1}"}
                raise ValueError(f"{url} (frame {t}): {outside.size} of the document's {len(nuclei)} nuclei lie "
                                 f"outside the grid's {nz} planes of {ny} rows and {nx} columns, the first element "
                                 f"{number} (id {ident[:40]!r}) with m {m[0]:g} {m[1]:g} {m[2]:g}. With params.m_order "
                                 f"{self._order!r} the first number of m is {is_[self._order[0]]}, the second "
                                 f"{is_[self._order[1]]} and the third {is_[self._order[2]]}, each rounded to the "
                                 "nearest. Either the documents were not tracked on this OME-TIFF's grid, or m_order "
                                 f"is another of {', '.join(ORDERS)}")
            self._held[t] = (np.array([number for number, _, _ in nuclei], np.int64), z, y, x)
            while len(self._held) > HELD:
                self._held.popitem(last=False)
            return self._held[t]

    def _paint(self, points: Points, out: np.ndarray, k: int, y0: int, x0: int) -> None:
        """Paint plane k of a frame into `out`, which is zeros and stands at row y0 and column x0 of the plane. A
        voxel in reach of several points takes the nearest, measured between voxels, and the lower id of two equally
        near (two nuclei at one voxel: the first): each voxel is decided alone, so a region reads as the same voxels
        of the array."""
        ids, pz, py, px = points
        r = self._radius
        y1, x1 = y0 + out.shape[0], x0 + out.shape[1]
        near = np.flatnonzero((np.abs(pz - k) <= r) & (py >= y0 - r) & (py < y1 + r) & (px >= x0 - r) & (px < x1 + r))
        if not near.size or not out.size:
            return
        # the part of `out` that these points reach: the distances are kept for that part only, not for a whole plane
        top, left = max(int(py[near].min()) - r, y0), max(int(px[near].min()) - r, x0)
        bottom, right = min(int(py[near].max()) + r + 1, y1), min(int(px[near].max()) + r + 1, x1)
        if top >= bottom or left >= right:
            return
        part = out[top - y0:bottom - y0, left - x0:right - x0]
        best = np.full(part.shape, np.iinfo(np.int64).max, np.int64)    # squared distance to the voxel's point
        for i in near.tolist():                                          # numbers ascend: the lower first
            dz, yc, xc = int(pz[i]) - k, int(py[i]), int(px[i])
            reach = math.isqrt(r * r - dz * dz)                          # the ball's radius on this plane
            ya, yb = max(yc - reach, top), min(yc + reach + 1, bottom)
            xa, xb = max(xc - reach, left), min(xc + reach + 1, right)
            if ya >= yb or xa >= xb:
                continue
            yy, xx = np.ogrid[ya - yc:yb - yc, xa - xc:xb - xc]
            d = yy * yy + xx * xx + dz * dz
            ys, xs = slice(ya - top, yb - top), slice(xa - left, xb - left)
            take = (d <= r * r) & (d < best[ys, xs])
            best[ys, xs][take] = d[take]
            part[ys, xs][take] = ids[i]

    def read(self, region: dict[str, Index]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region {sorted(region)} names axes the array ({self.axes}) does not have")
        picks: dict[str, int | range] = {}
        for axis, n in zip(self.axes, self.shape):
            key = region.get(axis, slice(None))
            picks[axis] = range(n)[key if isinstance(key, slice) else operator.index(key)]   # an int out of range raises
        shape = tuple(len(p) for p in picks.values() if isinstance(p, range))
        frames, planes, rows, cols = (p if isinstance(p, range) else range(p, p + 1)
                                      for p in (picks["t"], picks.get("z", 0), picks["y"], picks["x"]))
        out = np.zeros((len(frames), len(planes), len(rows), len(cols)), self.dtype)
        if not out.size:
            return out.reshape(shape)
        y0, y1 = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        x0, x1 = min(cols[0], cols[-1]), max(cols[0], cols[-1]) + 1
        whole = rows.step == 1 and cols.step == 1        # the region is the box itself: paint straight into it
        for i, t in enumerate(frames):                   # the harness names one frame a read (SPEC §2)
            points = self.frame_points(t)
            for n, k in enumerate(planes):
                if whole:
                    self._paint(points, out[i, n], k, y0, x0)
                else:                                   # a stepped or reversed region: paint its box, then pick
                    box = np.zeros((y1 - y0, x1 - x0), self.dtype)
                    self._paint(points, box, k, y0, x0)
                    out[i, n] = box[np.ix_(np.asarray(rows) - y0, np.asarray(cols) - x0)]
        return out.reshape(shape)


def open_array(src: Source, io: IO) -> Array:
    radius = src.params.get("radius", 0)
    if isinstance(radius, bool) or not isinstance(radius, int) or radius < 0:
        raise ValueError(f"params.radius must be a whole number of voxels >= 0, got {radius!r}")
    order = src.params.get("m_order", "xyz")
    if order not in ORDERS:
        raise ValueError(f"params.m_order must name what the three numbers of a centroid m are, in the document's "
                         f"order, as one of {', '.join(ORDERS)} (x a column, y a row, z a plane of the grid; xyz, "
                         f"TGMM's own names, when left out), got {order!r}")
    image = src.params.get("image")
    if image is not None and (isinstance(image, bool) or not isinstance(image, int)):
        raise ValueError(f"params.image must be an integer (0-based), got {image!r}")

    numbered: dict[int, list[str]] = {}
    others: list[str] = []
    for url in src.urls:
        for file in io.expand(url):             # a glob url as its files; any other url as itself
            found = FRAME.search(_name(file))
            if found:
                numbered.setdefault(int(found.group(1)), []).append(file)
            else:
                others.append(file)
    count = sum(len(files) for files in numbered.values())
    if len(others) != 1 or not numbered:
        raise ValueError(f"the urls are {count} document(s) named ...frame<number>.xml and {len(others)} other "
                         f"file(s); {READS}: bind the documents of one series (a glob over their directory or zip "
                         "stands for them) and the url the raw is bound with. Other files: "
                         + ("; ".join(others[:SHOWN]) or "none"))
    twice = {n: files for n, files in numbered.items() if len(files) > 1}
    if twice:
        n = min(twice)
        raise ValueError(f"{len(twice)} frame number(s) are the name of more than one document ({_runs(list(twice))}), "
                         f"frame {n} of {'; '.join(twice[n][:SHOWN])}: a frame has one document. Bind one series (one "
                         "directory or one zip), not two copies or two samples")

    sizes, voxel = _grid(io, others[0], image)
    frames = sizes["T"]
    missing = [t for t in range(frames) if t not in numbered]
    beyond = [n for n in numbered if n >= frames]
    if missing or beyond:
        raise ValueError(f"the {count} documents are numbered {_runs(list(numbered))} and the OME-TIFF "
                         f"({_name(others[0])}) has {frames} frames, T index 0-{frames - 1}: the document numbered n "
                         "is frame n, the planes with T index n, and every frame has one document. "
                         + (f"No document for T index {_runs(missing)}. " if missing else "")
                         + (f"No T index for document {_runs(beyond)}. " if beyond else "")
                         + "A frame without a document is not taken for a frame without nuclei (such a frame has a "
                         "document without elements); bind the series these documents were tracked on")
    return _Series(io, [numbered[t][0] for t in range(frames)], sizes, voxel, order, radius)
