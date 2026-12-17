"""A time series kept as one multi-page TIFF volume per time point (pages = z planes), as one `tzyx` array, and
the TGMM tracking documents of such a series (`GMEMfinalResult_frame####.xml`, one per time point) as the `tzyx`
instance label on its grid.

What the urls hold decides which of the two an array is:

    only TIFF stacks (.tif, .tiff)          the raw: frame i is the pixels of one file
    TIFF stacks and TGMM documents (.xml)   the label: frame i is the nuclei of one document, on the stacks' grid

**Frame order is the number in the name**, never the place in the sorted urls: a stack is numbered by the one
`_t<digits>_` field of its name, a document by `frame<digits>.xml`. The numbers of an array must be a run without a
gap or a duplicate, and its files must differ in that number alone; frame i is the file with the i-th number. A
label's documents and stacks must carry the same numbers, so frame i of the label is the document numbered as the
stack that is frame i of a raw bound with the same stack urls.

`open_array` lists the urls and takes the grid (planes, rows, columns, dtype) from the first stack alone, staged
whole: a multi-page TIFF has one IFD per page, spread through the file, so its page count is not known from less.
No other file is touched at open. A read names one frame: it stages that frame's stack (the raw) or reads that
frame's document (the label), checks it against the grid, and returns the box asked for, decoding only the strips
the box covers.

A nucleus is painted as tgmm-xml-points-tiff-stack-krokicki-126 paints it: the centroid `m` is row, column, 0-based
page (TGMM's x runs down the rows of a TIFF page), each rounded to the nearest; the voxel holds the element's 1-based
position in its own document, so a number is per frame and is not kept along a track. A document without elements
is a frame of zeros.
"""
import math
import re
import xml.etree.ElementTree as ElementTree
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-timepoint-volumes-tgmm-points-krokicki-593"
STACK = re.compile(r"\.tiff?$", re.IGNORECASE)
DOCUMENT = re.compile(r"\.xml$", re.IGNORECASE)
TIME = re.compile(r"_t([0-9]+)(?=[_.])")                    # ..._p00_c00_t0012_reg_preview.ome.tif
FRAME = re.compile(r"frame([0-9]+)(?=\.xml$)", re.IGNORECASE)   # GMEMfinalResult_frame0012.xml
ROOT, NUCLEUS = "document", "GaussianMixtureModel"
XML_MAX = 256 << 20                     # a nucleus is about 450 bytes; more than this is not one frame's document
SHOWN = 12                              # entries listed in an error at most
NUMBER = re.compile(r"[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?")
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
JPEG = (6, 7, 34892)     # compressions whose strips are not decoded from their own bytes alone (the page's tables)
NAMES = ("a stack is named with one _t<digits>_ field (..._c00_t0012_reg_preview.ome.tif), a document "
         "frame<digits>.xml (GMEMfinalResult_frame0012.xml)")
Index = int | slice
Grid = tuple[int, int, int, np.dtype]       # planes, rows, columns and dtype of a stack


def _name(url: str) -> str:
    """The file's own name: what follows the last `/`, and the `::` of a zip member kept at its zip's root."""
    return url.rsplit("/", 1)[-1].rsplit("::", 1)[-1]


def _some(items: list, show: int = SHOWN) -> str:
    return ", ".join(str(i) for i in items[:show]) + (f", ... ({len(items)} in all)" if len(items) > show else "")


def _runs(numbers: list[int]) -> str:
    """Sorted numbers as their runs: 0..30, 32."""
    out: list[str] = []
    start = prev = numbers[0]
    for n in numbers[1:] + [None]:
        if n is None or n != prev + 1:
            out.append(str(start) if start == prev else f"{start}..{prev}")
            start = n
        prev = n
    return _some(out)


def _numbered(files: list[str], field: re.Pattern, what: str) -> dict[int, str]:
    """The files by the number in their names, checked to be one series: every name has the field once, the names
    differ in that number alone, and the numbers are a run without a duplicate or a gap."""
    by_stem: dict[str, list[tuple[int, str]]] = {}
    for url in files:
        found = list(field.finditer(_name(url)))
        if len(found) != 1:
            raise ValueError(f"{url}: the name has {len(found)} fields that number its time point; {NAMES}. "
                             f"{NAME} takes the order of the frames from that number and from nothing else")
        m = found[0]
        stem = _name(url)[:m.start(1)] + "#" + _name(url)[m.end(1):]
        by_stem.setdefault(stem, []).append((int(m.group(1)), url))
    if len(by_stem) > 1:
        listed = "; ".join(f"{stem} ({len(group)} file(s), # = {_runs(sorted(n for n, _ in group))})"
                           for stem, group in sorted(by_stem.items())[:SHOWN])
        raise ValueError(f"the urls hold the {what}s of {len(by_stem)} series, names that differ in more than the "
                         f"number of the time point: {listed}. One array is one series: bind each with a glob that "
                         "matches its names alone")
    group = sorted(next(iter(by_stem.values())))
    numbers = [n for n, _ in group]
    twice = [f"{n} ({_name(a)}, {_name(b)})" for (n, a), (m, b) in zip(group, group[1:]) if n == m]
    if twice:
        raise ValueError(f"{len(twice)} time point(s) are named by more than one {what}: {_some(twice, 4)}. A "
                         "frame is one file: bind each file once")
    missing = sorted(set(range(numbers[0], numbers[-1] + 1)) - set(numbers))
    if missing:
        raise ValueError(f"the {what}s are numbered {_runs(numbers)}: {len(missing)} time point(s) between the "
                         f"first and the last have no file ({_runs(missing)}). {NAME} presents a run of time "
                         "points without a gap, frame i being the i-th number; bind a run")
    return dict(group)


def _file(io: IO, url: str) -> BinaryIO:
    """The file, seekable: by range, or staged whole when ranges will not do."""
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range
        return open(io.fetch(url), "rb")


def _planes_are_z(tif: tifffile.TiffFile, url: str, has: str) -> None:
    """Raises ValueError when the file itself says its pages are not the z planes of one time point: an ImageJ
    hyperstack with channels or frames, an ImageJ stack kept behind one IFD, an OME-TIFF whose pages are more
    than its SizeZ."""
    n = len(tif.pages)
    if tif.is_ome:
        images = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        images = images if isinstance(images, list) else [images]
        px = images[0]["Pixels"]
        c, z, t = (int(px.get(f"Size{a}", 1)) for a in "CZT")
        if len(images) > 1 or ((c > 1 or t > 1) and n != z):
            raise ValueError(f"{url}: OME-TIFF with {len(images)} image(s), the first SizeC {c}, SizeZ {z}, SizeT "
                             f"{t} ({has}): its pages are not the z planes of one time point of one channel, "
                             f"which is what {NAME} reads a file as")
    elif tif.is_imagej:
        ij = tif.imagej_metadata or {}
        c, t, images = int(ij.get("channels", 1)), int(ij.get("frames", 1)), int(ij.get("images", 1))
        if c > 1 or t > 1 or (n == 1 and images > 1):
            raise ValueError(f"{url}: ImageJ stack with channels={c}, slices={ij.get('slices', 1)}, frames={t}, "
                             f"images={images} ({has}): its pages are not the z planes of one time point of one "
                             f"channel, a page each, which is what {NAME} reads a file as")


def _voxel_size(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """From OME PhysicalSize*, or from an ImageJ description's unit and spacing with X/YResolution; None when the
    file doesn't say (a plain TIFF's resolution tags describe print size, not voxels)."""
    out: dict[str, float] = {}
    if tif.is_ome:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        for a in "zyx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if v and unit in NM:
                out[a] = float(v) * NM[unit]
    elif tif.is_imagej and (tif.imagej_metadata or {}).get("unit") in NM:
        scale, tags = NM[tif.imagej_metadata["unit"]], tif.pages[0].tags
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = tags[tag].value if tag in tags else (0, 0)
            if num:
                out[a] = den / num * scale
        if tif.imagej_metadata.get("spacing"):
            out["z"] = float(tif.imagej_metadata["spacing"]) * scale
    return out or None


def _stack(io: IO, url: str) -> tuple[tifffile.TiffFile, list[tifffile.TiffPage], Grid]:
    """One time point's file, staged whole and opened: its pages, each one z plane, and their grid. Every page is a
    grey plane of the same rows, columns and dtype, or the file is refused with what it holds."""
    path = io.fetch(url)        # whole: the IFDs lie between the pages' data, so the pages are not found by less
    try:
        tif = tifffile.TiffFile(path)
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url}: not a TIFF file ({e}); {NAME} reads a multi-page TIFF per time point") from None
    try:
        pages = [tif.pages[k] for k in range(len(tif.pages))]      # walks every IFD, on disk
        first = pages[0]
        has = f"{len(pages)} page(s), page 0 {tuple(first.shape)} {first.axes!r} {first.dtype}"
        if first.dtype is None or len(first.shape) != 2 or first.samplesperpixel != 1:
            raise ValueError(f"{url}: {has}; {NAME} reads a stack of grey planes, one page per z plane of one "
                             "time point")
        _planes_are_z(tif, url, has)
        kinds: dict[tuple, list[int]] = {}      # (shape, dtype) -> the pages that have it
        for k, page in enumerate(pages):
            kinds.setdefault((tuple(page.shape), str(page.dtype)), []).append(k)
        if len(kinds) > 1:
            listed = "; ".join(f"{len(ks)} page(s) {shape} {dtype} (first: page {ks[0]})"
                               for (shape, dtype), ks in kinds.items())
            raise ValueError(f"{url}: the pages are not the planes of one stack: {listed}")
        return tif, pages, (len(pages), int(first.shape[0]), int(first.shape[1]), np.dtype(first.dtype))
    except BaseException:
        tif.close()
        raise


def _strips(page: tifffile.TiffPage) -> int | None:
    """Rows per strip of a grey page whose strips can be decoded one by one, each a run of whole rows: not tiled,
    one plane, every strip present, and no JPEG (its strips need the page's tables). None for any other page, which
    is decoded whole."""
    if page.is_tiled or page.imagedepth != 1 or page.compression in JPEG or page.shape[0] != page.imagelength:
        return None
    rps = min(int(page.rowsperstrip), page.imagelength)
    offsets, counts = page.dataoffsets, page.databytecounts
    if rps < 1 or len(offsets) != len(counts) or len(offsets) != -(-page.imagelength // rps):
        return None
    if not all(offsets) or not all(counts):
        return None
    return rps


def _numbers(text: str | None, count: int) -> list[float] | None:
    """`count` numbers separated by blanks, or None when the text is anything else."""
    fields = (text or "").split()
    if len(fields) != count or not all(NUMBER.fullmatch(field) for field in fields):
        return None
    return [float(field) for field in fields]


def _nuclei(data: bytes, url: str) -> list[tuple[str, float, float, float]]:
    """The nuclei of one document, in document order, as (id attribute, m's three numbers), each checked: three
    dimensions, a scale of 1 1 1 and a centroid of three numbers. A document without elements has none."""
    reads = (f"{NAME} reads TGMM tracking documents: <{ROOT}> holding one <{NUCLEUS} m=\"x y z\" dims=\"3\" "
             "scale=\"1 1 1\" .../> per tracked nucleus, or none")
    if len(data) > XML_MAX:
        raise ValueError(f"{url}: more than {XML_MAX} bytes, not one frame's TGMM document")
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{url}: the document declares a DOCTYPE or an entity, which a TGMM document does not; it "
                         "is not parsed")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{url}: does not parse as XML ({e}): starts {data[:40]!r}; {reads}") from None
    tags: dict[str, int] = {}
    for child in root:
        tags[child.tag] = tags.get(child.tag, 0) + 1
    if root.tag != ROOT or set(tags) - {NUCLEUS}:
        found = ", ".join(f"<{tag}> ({n})" for tag, n in sorted(tags.items())[:SHOWN]) or "no elements"
        raise ValueError(f"{url}: the root element is <{root.tag}> and holds {found}; {reads}")
    nuclei: list[tuple[str, float, float, float]] = []
    for number, e in enumerate(root, 1):
        ident = e.get("id", "?")
        what = f"{url}: element {number} of {len(root)} (id {ident[:40]!r})"
        m = _numbers(e.get("m"), 3)
        if e.get("dims", "3").strip() != "3" or m is None:
            raise ValueError(f"{what} has dims {e.get('dims')!r} and m {str(e.get('m'))[:80]!r}; a nucleus has "
                             f"dims=\"3\" and a centroid m of three numbers; {reads}")
        if e.get("scale") is not None and _numbers(e.get("scale"), 3) != [1.0, 1.0, 1.0]:
            raise ValueError(f"{what} has scale {str(e.get('scale'))[:80]!r}; {NAME} reads documents whose scale "
                             "is 1 1 1, where m is in voxels of the stack. With another scale it is not known "
                             "whether m counts voxels or scaled units, and no file with one was seen")
        nuclei.append((ident, m[0], m[1], m[2]))
    return nuclei


class _Series:
    """What the raw and the label share: `tzyx`, a frame a read."""
    axes: str = "tzyx"
    access: str = "frame"       # a read costs the file of the frame it lies in, whole
    shape: tuple[int, ...]
    dtype: np.dtype
    voxel_size_nm: dict[str, float] | None

    def _box(self, frame: int, sel: tuple[Index, Index, Index]) -> np.ndarray:
        raise NotImplementedError

    def read(self, region: dict[str, Index]) -> np.ndarray:
        sel = (region.get("z", slice(None)), region.get("y", slice(None)), region.get("x", slice(None)))
        t = region.get("t", slice(None))
        if not isinstance(t, slice):                    # what the harness asks for: one frame
            return self._box(range(self.shape[0])[t], sel)      # an index out of range raises
        frames = range(self.shape[0])[t]                # a range of frames is a frame after another
        if not frames:
            one = np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[sel]
            return np.empty((0,) + one.shape, self.dtype)
        return np.stack([self._box(k, sel) for k in frames])


class _Volumes(_Series):
    """The raw: frame i is the stack of the i-th number, staged when a read first names it. One stack is held
    open, the one last read."""

    def __init__(self, io: IO, files: list[str]) -> None:
        self._io, self._files = io, files
        self._held: tuple[int, tifffile.TiffFile, list[tifffile.TiffPage]] | None = None
        tif, pages, self._grid = _stack(io, files[0])
        self._held = (0, tif, pages)
        self.shape = (len(files),) + self._grid[:3]
        self.dtype = self._grid[3]
        self.voxel_size_nm = _voxel_size(tif)

    def __del__(self) -> None:      # the harness never closes arrays; the staged file's handle goes with the array
        if getattr(self, "_held", None) is not None:
            self._held[1].close()

    def _frame(self, k: int) -> tuple[tifffile.TiffFile, list[tifffile.TiffPage]]:
        if self._held is None or self._held[0] != k:
            if self._held is not None:
                self._held[1].close()
                self._held = None
            tif, pages, grid = _stack(self._io, self._files[k])
            if grid != self._grid:
                tif.close()
                nz, ny, nx, dtype = self._grid
                raise ValueError(f"{self._files[k]} (frame {k}): {grid[0]} planes of {grid[1]} rows by {grid[2]} "
                                 f"columns, {grid[3]}; the first stack of the series, {_name(self._files[0])}, has "
                                 f"{nz} planes of {ny} by {nx}, {dtype}. The frames of one array share a grid: this "
                                 "file is of another series, or the series changed its grid and is several arrays")
            self._held = (k, tif, pages)
        return self._held[1], self._held[2]

    def _box(self, frame: int, sel: tuple[Index, Index, Index]) -> np.ndarray:
        tif, pages = self._frame(frame)
        keys = np.arange(self.shape[1])[sel[0]]          # an int: one page, and no z axis
        if keys.ndim == 0:
            return self._page(tif, pages[int(keys)], frame, int(keys), sel[1:])
        if keys.size == 0:
            return np.empty((0,) + self.shape[2:], self.dtype)[(slice(None),) + sel[1:]]
        return np.stack([self._page(tif, pages[int(k)], frame, int(k), sel[1:]) for k in keys])

    def _page(self, tif: tifffile.TiffFile, page: tifffile.TiffPage, frame: int, k: int,
              sel: tuple[Index, ...]) -> np.ndarray:
        """`sel` (rows, columns) of one page: from the strips that hold the rows asked for when the page is stored
        in strips, else from the whole page as tifffile decodes it."""
        rps = _strips(page)
        if rps is None:
            return page.asarray()[sel]
        height = self.shape[2]
        picked = np.arange(height)[sel[0]]          # the page rows asked for, in the order asked; an int, one row
        if picked.size == 0:
            return np.empty((0, self.shape[3]), self.dtype)[(slice(None),) + sel[1:]]
        first, last = int(picked.min()) // rps, int(picked.max()) // rps
        fh, parts = tif.filehandle, []
        for i in range(first, last + 1):
            with fh.lock:
                fh.seek(page.dataoffsets[i])
                data = fh.read(page.databytecounts[i])
            rows = min(rps, height - i * rps)
            segment = page.decode(data, i)[0] if len(data) == page.databytecounts[i] else None
            if segment is None or np.asarray(segment).size != rows * self.shape[3]:
                raise ValueError(f"{self._files[frame]}: page {k} strip {i} ({len(data)} of "
                                 f"{page.databytecounts[i]} bytes read) does not decode to its {rows} rows")
            parts.append(np.asarray(segment).reshape(rows, self.shape[3]))
        block = np.concatenate(parts).astype(self.dtype, copy=False)        # native byte order, as asarray gives
        return block[picked - first * rps][(slice(None),) * picked.ndim + sel[1:]]


class _Points(_Series):
    """The label: frame i is the nuclei of the document of the i-th number, read when a read first names it and
    kept (three numbers a nucleus). Each nucleus's number at its voxel, or in a ball around it; every other voxel
    0."""
    dtype: np.dtype = np.dtype("uint32")    # the same in every frame, whatever its document holds

    def __init__(self, io: IO, documents: list[str], stacks: list[str], radius: int) -> None:
        self._io, self._documents, self._stacks, self._radius = io, documents, stacks, radius
        tif, _, grid = _stack(io, stacks[0])    # the grid the nuclei are marked on: the raw's own first file
        self.voxel_size_nm = _voxel_size(tif)
        tif.close()
        self.shape = (len(documents),) + grid[:3]
        self._points: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}

    def _frame(self, k: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(z, y, x) of the nuclei of frame k, element n + 1 of its document at index n."""
        if k not in self._points:
            url = self._documents[k]
            with _file(self._io, url) as f:
                nuclei = _nuclei(f.read(XML_MAX + 1), url)
            _, nz, ny, nx = self.shape
            # TGMM's x is the row of a TIFF page and its y the column; a voxel's centre is at its index
            y = np.array([math.floor(n[1] + 0.5) for n in nuclei], np.int64)
            x = np.array([math.floor(n[2] + 0.5) for n in nuclei], np.int64)
            z = np.array([math.floor(n[3] + 0.5) for n in nuclei], np.int64)
            outside = np.flatnonzero(~((z >= 0) & (z < nz) & (y >= 0) & (y < ny) & (x >= 0) & (x < nx)))
            if outside.size:
                number = int(outside[0])
                ident, m0, m1, m2 = nuclei[number]
                raise ValueError(f"{url} (frame {k}): {outside.size} of the document's {len(nuclei)} nuclei lie "
                                 f"outside the stacks' {nz} planes of {ny} rows and {nx} columns "
                                 f"({_name(self._stacks[0])}), the first element {number + 1} (id {ident[:40]!r}) "
                                 f"with m {m0:g} {m1:g} {m2:g}. The first number of m is a row from 0 to {ny - 1}, "
                                 f"the second a column from 0 to {nx - 1} and the third a plane from 0 to "
                                 f"{nz - 1}, each rounded to the nearest; the documents are not of these stacks. "
                                 "Bind the stacks the nuclei were tracked on: the registered stacks of the "
                                 "documents' own sample")
            self._points[k] = (z, y, x)
        return self._points[k]

    def _paint(self, points: tuple[np.ndarray, np.ndarray, np.ndarray], out: np.ndarray, k: int, y0: int,
               x0: int) -> None:
        """Paint plane k into `out`, which is zeros and stands at row y0 and column x0 of the plane. A voxel in reach
        of several points takes the nearest, measured between voxels, and the lower number of two equally near (two
        nuclei at one voxel: the first): each voxel is decided alone, so a region reads as the same voxels of the
        array."""
        pz, py, px = points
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
        for i in near.tolist():                                          # numbers ascend: the lower number first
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
            part[ys, xs][take] = i + 1

    def _box(self, frame: int, sel: tuple[Index, Index, Index]) -> np.ndarray:
        points = self._frame(frame)
        picks = [range(n)[s] for s, n in zip(sel, self.shape[1:])]          # an int out of range raises
        shape = tuple(len(p) for p in picks if isinstance(p, range))
        planes, rows, cols = (p if isinstance(p, range) else range(p, p + 1) for p in picks)
        out = np.zeros((len(planes), len(rows), len(cols)), self.dtype)
        if not out.size or not points[0].size:
            return out.reshape(shape)
        y0, y1 = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        x0, x1 = min(cols[0], cols[-1]), max(cols[0], cols[-1]) + 1
        whole = rows.step == 1 and cols.step == 1        # the region is the box itself: paint straight into it
        for n, k in enumerate(planes):
            if whole:
                self._paint(points, out[n], k, y0, x0)
            else:                                       # a stepped or reversed region: paint its box, then pick
                box = np.zeros((y1 - y0, x1 - x0), self.dtype)
                self._paint(points, box, k, y0, x0)
                out[n] = box[np.ix_(np.asarray(rows) - y0, np.asarray(cols) - x0)]
        return out.reshape(shape)


def _whole(params: dict, name: str, least: int) -> int | None:
    v = params.get(name)
    if v is not None and (isinstance(v, bool) or not isinstance(v, int) or v < least):
        raise ValueError(f"params.{name} must be a whole number >= {least}, got {v!r}")
    return v


def open_array(src: Source, io: IO) -> Array:
    count, radius = _whole(src.params, "count", 1), _whole(src.params, "radius", 0)
    stacks: list[str] = []
    documents: list[str] = []
    for url in src.urls:
        for file in io.expand(url):             # a glob url as its files; any other url as itself
            if STACK.search(_name(file)):
                stacks.append(file)
            elif DOCUMENT.search(_name(file)):
                documents.append(file)
            else:
                raise ValueError(f"{file}: neither a TIFF stack (.tif, .tiff) nor a TGMM document (.xml) by its "
                                 f"name. {NAME} reads the stacks of a series, one per time point, as the raw, and "
                                 "its tracking documents together with those stacks as the label")
    if not stacks:
        raise ValueError(f"the urls hold no TIFF stack ({len(documents)} document(s)). The raw is the stacks of a "
                         "series; the label is its TGMM documents and the same stacks, whose grid the nuclei are "
                         "marked on: bind the label with the raw's stack urls beside the documents")
    by_time = _numbered(stacks, TIME, "stack")
    times = sorted(by_time)
    if documents:
        by_frame = _numbered(documents, FRAME, "document")
        if set(by_frame) != set(by_time):
            no_document = sorted(set(by_time) - set(by_frame))
            no_stack = sorted(set(by_frame) - set(by_time))
            both = sorted(set(by_frame) & set(by_time))
            raise ValueError(
                f"the label's documents are numbered {_runs(sorted(by_frame))} and its stacks {_runs(times)}, and a "
                "frame is a document with the stack of its own number. "
                f"Stacks without a document: {_runs(no_document) if no_document else 'none'}; documents without a "
                f"stack: {_runs(no_stack) if no_stack else 'none'}. "
                + (f"Both exist for {_runs(both)}: bind those stacks, in the raw and in the label, and those "
                   "documents" if both else "No number has both: the documents are not of these stacks"))
    elif radius is not None:
        raise ValueError("params.radius is set, but the urls hold no TGMM document (.xml): this array is the raw. "
                         "radius is the mark of a nucleus in the label; leave it out")
    if count is not None and count != len(times):
        raise ValueError(f"params.count is {count}, but the urls stand for {len(times)} time point(s), numbered "
                         f"{_runs(times)}: the listing changed, or the globs match other files than were meant. "
                         "count is the number of frames the array must have")
    ordered = [by_time[n] for n in times]
    if documents:
        return _Points(io, [by_frame[n] for n in times], ordered, radius or 0)
    return _Volumes(io, ordered)
