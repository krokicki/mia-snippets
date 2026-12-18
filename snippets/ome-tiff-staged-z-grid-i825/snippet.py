"""One single-channel OME-TIFF z stack at a plain URL, staged whole with `io.fetch`, presented on the z grid of
another OME-TIFF (`grid`, normally the raw it pairs with): a label volume kept on other z planes than its raw.

The label volumes of Zenodo 6560910 (simulated FISH spots) are isotropic, 99 planes of 0.161616 um, where their
raws have 80 planes of 0.2 um over the same 16 um; y and x agree. Both files say so in their OME-XML (SizeZ,
PhysicalSizeZ), so the array has the grid file's z planes, and plane k of it is the stored plane whose slab holds
the centre of grid plane k (nearest neighbour; both stacks start at the same face). Stored values are never
mixed, y and x are untouched, and `drop_values` reads chosen values as 0 (the worm body, 1, which is no spot).

Both files are staged whole: range reads of these Bio-Formats files from zenodo.org fail in tifffile with
`corrupted tag list` (issue 825), and a staging cut in transit is tried again.
"""
import time
from fractions import Fraction
from pathlib import Path
from typing import Callable, TypeVar
from xml.etree import ElementTree

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "ome-tiff-staged-z-grid-i825"
NM = {"nm": 1, "µm": 1000, "μm": 1000, "um": 1000, "mm": 1000000}   # micro sign and Greek mu both occur
JPEG = (6, 7, 34892)     # compressions whose strips are not decoded from their own bytes alone (the page's tables)
WAITS = (15.0, 60.0, 120.0)     # seconds before each further try of a staging that failed in transit
SAMPLED = 5              # stored planes whose values are counted when `drop_values` is given
LISTED = 12              # values an error message lists before it sums up the rest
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


def _tag(e: ElementTree.Element) -> str:
    """An element's name without its XML namespace."""
    return e.tag.rpartition("}")[2] if isinstance(e.tag, str) else ""


def _text(v: object) -> str:
    """A string a file states, cut and without control characters: it goes into an error message."""
    return "".join(ch if ch.isprintable() else "?" for ch in str(v))[:60]


class _Pixels:
    """What the Pixels element of the first Image of a file's OME-XML states: SizeX/Y/Z/C/T (None where it is not
    a positive integer) and PhysicalSizeX/Y/Z in nm as exact fractions of the text the file gives (None where
    absent, not a positive number, or in a unit that is not nm, µm or mm; µm when no unit is given, as OME
    defines)."""

    def __init__(self, tif: tifffile.TiffFile, url: str):
        self.url = url
        if not tif.is_ome:
            p = tif.pages[0]
            raise ValueError(f"{url}: not an OME-TIFF (page 0 {tuple(p.shape)} {p.axes!r} {p.dtype}, no OME-XML in "
                             f"its description). {NAME} takes z planes and pixel sizes from OME-XML")
        try:
            root = ElementTree.fromstring(tif.ome_metadata or "")
        except ElementTree.ParseError as e:
            raise ValueError(f"{url}: its OME-XML does not parse ({_text(e)})") from None
        image = next((e for e in root if _tag(e) == "Image"), None)
        px = next((e for e in image if _tag(e) == "Pixels"), None) if image is not None else None
        if px is None:
            raise ValueError(f"{url}: its OME-XML has no Image with a Pixels element")
        self.attrib = dict(px.attrib)
        self.size: dict[str, int | None] = {}
        for a in "XYZCT":
            v = self.attrib.get(f"Size{a}", "")
            self.size[a] = int(v) if v.isascii() and v.isdigit() and int(v) > 0 else None
        self.nm: dict[str, Fraction | None] = {}
        for a in "XYZ":
            unit = self.attrib.get(f"PhysicalSize{a}Unit", "µm")
            try:
                size = Fraction(self.attrib.get(f"PhysicalSize{a}", ""))
            except (ValueError, ZeroDivisionError):
                size = Fraction(0)
            self.nm[a] = size * NM[unit] if size > 0 and unit in NM else None

    def states(self) -> str:
        """The sizes as the file gives them, for an error message."""
        keys = [f"Size{a}" for a in "ZYXCT"] + [f"PhysicalSize{a}{u}" for a in "ZYX" for u in ("", "Unit")]
        said = ", ".join(f"{k} {_text(self.attrib[k])!r}" for k in keys if k in self.attrib)
        return f"{self.url} states {said or 'no sizes'}"


def _z_planes(own: _Pixels, grid: _Pixels) -> np.ndarray:
    """For each z plane of the grid file, the stored plane of the array's own file that is presented there: the
    one whose slab holds the grid plane's centre, both stacks starting at the same face. Raises, with what both
    files state, unless they have the same y and x grid and the same depth: sizes equal in y and x, and the far
    edges of the two, by their pixel sizes, less than half a pixel (the smaller of the two) apart on every axis."""
    both = f"{own.states()}; params.grid {grid.states()}"
    for a in "XYZ":
        if own.size[a] is None or grid.size[a] is None or own.nm[a] is None or grid.nm[a] is None:
            raise ValueError(f"{NAME} places the z planes by both files' Size{a} and PhysicalSize{a} (nm, µm or "
                             f"mm), and one of them does not state it: {both}")
    for a in "YX":
        if own.size[a] != grid.size[a]:
            raise ValueError(f"the two files are not on one {a.lower()} grid (Size{a} {own.size[a]} and "
                             f"{grid.size[a]}); {NAME} changes z only: {both}")
    for a in "XYZ":
        apart = abs(own.size[a] * own.nm[a] - grid.size[a] * grid.nm[a])
        if apart * 2 >= min(own.nm[a], grid.nm[a]):
            raise ValueError(f"the two files do not cover the same extent in {a.lower()}: "
                             f"{float(own.size[a] * own.nm[a]):.6g} nm and {float(grid.size[a] * grid.nm[a]):.6g} "
                             f"nm, {float(apart):.6g} nm apart, half a pixel or more; {NAME} places planes of "
                             f"two stacks that span one depth on one y and x grid: {both}")
    step = grid.nm["Z"] / own.nm["Z"]           # stored planes per grid plane, exact
    last = own.size["Z"] - 1
    return np.array([min(int((2 * k + 1) * step / 2), last) for k in range(grid.size["Z"])], dtype=np.intp)


def _strips(page: tifffile.TiffPage) -> int | None:
    """Rows per strip of a grey page whose strips can be decoded one by one, each a run of whole rows: not tiled,
    one plane, every strip present, and no JPEG (its strips need the page's tables). None for any other page,
    which is decoded whole."""
    if page.is_tiled or page.imagedepth != 1 or page.samplesperpixel != 1 or page.compression in JPEG:
        return None
    if len(page.shape) != 2 or page.shape[0] != page.imagelength:
        return None
    rps = min(int(page.rowsperstrip), page.imagelength)
    offsets, counts = page.dataoffsets, page.databytecounts
    if rps < 1 or len(offsets) != len(counts) or len(offsets) != -(-page.imagelength // rps):
        return None
    if not all(offsets) or not all(counts):
        return None
    return rps


class _Stack:
    access = "file"         # the file is staged whole before anything is known about it

    def __init__(self, tif: tifffile.TiffFile, url: str, grid: _Pixels | None, drop: object):
        self.tif, self._url = tif, url
        own = _Pixels(tif, url)
        s = tif.series[0]           # walks every IFD, on disk
        key = s.keyframe
        has = (f"series 0 has tifffile axes {s.axes!r}, shape {tuple(s.shape)}, dtype {s.dtype}; its pages are "
               f"{tuple(key.shape)} {key.axes!r}; the file has {len(tif.pages)} pages in {len(tif.series)} series")
        if s.kind != "ome":
            raise ValueError(f"{url}: tifffile does not read this file's OME-XML as an image held in this file "
                             f"(planes placed in other files, no TiffData, or sizes that are not the pages'): "
                             f"{has}, of kind {s.kind!r}")
        if s.axes != "ZYX" or key.axes != "YX" or tuple(s.shape[1:]) != tuple(key.shape) or key.dtype is None:
            raise ValueError(f"{url}: {has}. {NAME} reads a stack of z planes of one channel (ZYX), one grey page "
                             "per plane; ome-tiff-staged-i576 reads an OME-TIFF with channels or without z")
        absent = [k for k, page in enumerate(s.pages) if page is None]
        if len(s.pages) != s.shape[0] or absent:
            raise ValueError(f"{url}: {has}, and of its {s.shape[0]} planes {len(s.pages) - len(absent)} have a "
                             f"page in this file (the first without: plane {absent[0] if absent else len(s.pages)})"
                             ": the OME-XML places the others in another file, or states more planes than the "
                             "file has")
        stored = tuple(int(v) for v in s.shape)
        if tuple(own.size[a] for a in "ZYX") != stored:
            raise ValueError(f"{url}: {has}, but {own.states()}: series 0 is not the first Image of the OME-XML, "
                             "so its pixel sizes are not known")
        self._key, self._page_shape = key, stored[1:]
        self._pages: dict[int, tifffile.TiffPage] = {}      # stored plane -> its page, read whole and checked once
        self.dtype = np.dtype(key.dtype)
        # stored plane of each plane of the array: the grid file's z planes, or the file's own
        self._z = np.arange(stored[0], dtype=np.intp) if grid is None else _z_planes(own, grid)
        self.axes = "zyx"
        self.shape = (len(self._z),) + self._page_shape
        sizes = {"z": (own if grid is None else grid).nm["Z"], "y": own.nm["Y"], "x": own.nm["X"]}
        self.voxel_size_nm = {a: float(v) for a, v in sizes.items() if v is not None} or None
        self._drop = self._dropped(drop, stored[0])

    def __del__(self) -> None:      # the harness never closes arrays; the staged file's handle goes with the array
        tif = getattr(self, "tif", None)
        if tif is not None:
            tif.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        keys = self._z[region.get("z", slice(None))]        # an int drops the axis
        sel = (region.get("y", slice(None)), region.get("x", slice(None)))
        if np.size(keys) == 0:
            return np.empty(np.shape(keys) + self._page_shape, self.dtype)[(Ellipsis,) + sel]
        once = {int(k): self._plane(int(k), sel) for k in np.unique(keys)}      # a stored plane may be asked twice
        planes = [once[int(k)] for k in np.ravel(keys)]
        out = np.stack(planes).reshape(np.shape(keys) + planes[0].shape)
        if self._drop.size:
            out[np.isin(out, self._drop)] = 0
        return out

    def _dropped(self, drop: object, n: int) -> np.ndarray:
        """params.drop_values as an array of the file's dtype. Raises with the values counted on SAMPLED stored
        planes when the list is empty, an entry is not an integer the dtype holds, or one is on none of them."""
        if drop is None:
            return np.empty(0, self.dtype)
        if self.dtype.kind not in "iu":
            raise ValueError(f"{self._url}: params.drop_values is for integer label values; the file is "
                             f"{self.dtype}")
        entries = drop if isinstance(drop, list) else [drop]
        info = np.iinfo(self.dtype)
        bad = [v for v in entries if isinstance(v, bool) or not isinstance(v, int) or not info.min <= v <= info.max]
        picked = sorted({int(k) for k in np.linspace(0, n - 1, min(SAMPLED, n)).round()})
        counts: dict[int, int] = {}
        for k in picked:
            values, c = np.unique(self._plane(k, (slice(None), slice(None))), return_counts=True)
            for v, m in zip(values.tolist(), c.tolist()):
                counts[v] = counts.get(v, 0) + m
        unseen = [v for v in entries if v not in bad and v not in counts]
        if entries and not bad and not unseen and 0 not in entries:
            return np.array(sorted(set(entries)), dtype=self.dtype)
        top = sorted(counts, key=lambda v: (-counts[v], v))
        lines = [f"\n  {v}: {counts[v]} pixels" for v in top[:LISTED]]
        rest = top[LISTED:]
        if rest:
            lines.append(f"\n  ... and {len(rest)} more values from {min(rest)} to {max(rest)}, "
                         f"each on at most {counts[rest[0]]} pixels")
        why = ("is empty" if not entries else
               f"has {bad!r}, not integer(s) a {self.dtype} file holds" if bad else
               "has 0, which is already what is unlabelled" if 0 in entries else
               f"has {unseen!r}, on none of the planes counted")
        raise ValueError(f"{self._url}: params.drop_values {drop!r} {why}. It lists stored values that are no "
                         f"object of the label's class, e.g. [1], and they are read as 0. The file's values on "
                         f"stored planes {picked} of {n} ({self._page_shape[0]}x{self._page_shape[1]} pixels each), "
                         f"most pixels first:{''.join(lines)}")

    def _page(self, k: int) -> tifffile.TiffPage:
        """The page of stored plane k with all its tags, checked against the first page: tifffile reads the pages
        after the first as frames that are assumed to be stored like it."""
        if k not in self._pages:
            page = self.tif.series[0].pages[k].aspage()
            key = self._key
            same = (tuple(page.shape) == self._page_shape and page.dtype == key.dtype
                    and page.compression == key.compression and page.predictor == key.predictor)
            if not same:
                raise ValueError(f"{self._url}: page {page.index} (plane {k}) is {tuple(page.shape)} {page.dtype} "
                                 f"compression {int(page.compression)}, not {self._page_shape} {key.dtype} "
                                 f"compression {int(key.compression)} as page {key.index}")
            self._pages[k] = page
        return self._pages[k]

    def _plane(self, k: int, sel: tuple[int | slice, int | slice]) -> np.ndarray:
        """`sel` (rows, columns) of stored plane k: from the strips that hold the rows asked for when the page is
        stored in strips (`_strips`), else from the whole page as tifffile decodes it."""
        page = self._page(k)
        rps = _strips(page)
        if rps is None:
            return page.asarray()[sel]
        height, width = self._page_shape
        picked = np.arange(height)[sel[0]]          # the rows asked for, in the order asked; an int, one row
        if picked.size == 0:
            return np.empty((0, width), self.dtype)[:, sel[1]]
        first, last = int(picked.min()) // rps, int(picked.max()) // rps
        fh, parts = self.tif.filehandle, []
        for i in range(first, last + 1):
            with fh.lock:
                fh.seek(page.dataoffsets[i])
                data = fh.read(page.databytecounts[i])
            if len(data) != page.databytecounts[i]:
                raise OSError(f"{self._url}: page {page.index} strip {i}: {len(data)} of "
                              f"{page.databytecounts[i]} bytes read")
            segment, _, shape = page.decode(data, i)
            rows = min(rps, height - i * rps)
            if segment is None or shape[1] != rows:
                raise ValueError(f"{self._url}: page {page.index} strip {i} does not decode to its {rows} rows")
            parts.append(np.asarray(segment).reshape(rows, width))
        block = np.concatenate(parts).astype(self.dtype, copy=False)        # native byte order, as asarray gives
        return block[picked - first * rps][(slice(None),) * picked.ndim + (sel[1],)]


def _plain(url: object, what: str) -> str:
    if not isinstance(url, str) or not url or "::" in url:
        raise ValueError(f"{NAME}: {what} is one OME-TIFF at a plain URL, not a zip member or a glob: {url!r}")
    return url


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, got {len(src.urls)} urls; the file whose z grid the array is "
                         "presented on is params.grid, not a second url")
    url = _plain(src.urls[0], "the url")
    grid = None
    if src.params.get("grid") is not None:
        grid_url = _plain(src.params["grid"], "params.grid")
        grid_path: Path = _retry(lambda: io.fetch(grid_url))
        with tifffile.TiffFile(grid_path) as g:
            grid = _Pixels(g, grid_url)
    path: Path = _retry(lambda: io.fetch(url))
    tif = tifffile.TiffFile(path)
    try:
        return _Stack(tif, url, grid, src.params.get("drop_values"))
    except BaseException:
        tif.close()
        raise
