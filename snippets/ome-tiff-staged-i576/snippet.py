"""One OME-TIFF at a plain URL, staged whole with `io.fetch` and read from the local copy: the first image of
the file with its channels and z planes (cyx, zcyx, zyx, yx), one grey page per plane.

The other TIFF readers that know channels open a plain URL with `io.open` and let tifffile find the pages by
range requests. An OME-TIFF written page after page has no table of its pages: each IFD points at the next and
they lie between the pages' data, so a range reader pays about one 1 MiB request per page before it knows
anything, and each of them can fail. This snippet asks for the file once, whole, tries again when the transfer
is cut, and walks the IFDs on disk.

Axes, shape and the page of each plane are tifffile's series 0, which follows the OME-XML (DimensionOrder,
SizeC/Z/T, TiffData). Channel names and pixel sizes are read from the same XML. `exclude_channels` leaves
channels out by name or index: an imaging mass cytometry export keeps the stage coordinates of each pixel as
its first channels (X, Y, Z), which are ramps, not pictures.
"""
import time
from pathlib import Path
from typing import Callable, TypeVar
from xml.etree import ElementTree

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "ome-tiff-staged-i576"
AXIS = {"C": "c", "Z": "z", "Y": "y", "X": "x"}     # tifffile's letters for an OME series -> czyx
NM = {"nm": 1.0, "µm": 1e3, "μm": 1e3, "um": 1e3, "mm": 1e6}    # micro sign and Greek mu both occur
JPEG = (6, 7, 34892)     # compressions whose strips are not decoded from their own bytes alone (the page's tables)
WAITS = (15.0, 60.0, 120.0)     # seconds before each further try of a staging that failed in transit
LISTED = 200             # channels an error message lists before it cuts the list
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


def _text(v: object) -> str:
    """A string the file states, cut and without control characters: it goes into an error message."""
    return "".join(ch if ch.isprintable() else "?" for ch in str(v))[:60]


class _OmeTiff:
    access = "file"         # the file is staged whole before anything is known about it

    def __init__(self, tif: tifffile.TiffFile, url: str, exclude: list | None):
        self.tif, self._url = tif, url
        if not tif.is_ome:
            p = tif.pages[0]
            raise ValueError(f"{url}: not an OME-TIFF (page 0 {tuple(p.shape)} {p.axes!r} {p.dtype}, no OME-XML in "
                             f"its description). {NAME} takes axes, channels and pixel sizes from OME-XML; "
                             "tiff-pages-staged-i383 stages a plain page stack whole")
        s = tif.series[0]           # walks every IFD, on disk
        key = s.keyframe
        has = (f"series 0 has tifffile axes {s.axes!r}, shape {tuple(s.shape)}, dtype {s.dtype}; its pages are "
               f"{tuple(key.shape)} {key.axes!r}; the file has {len(tif.pages)} pages in {len(tif.series)} series")
        if s.kind != "ome":
            raise ValueError(f"{url}: tifffile does not read this file's OME-XML as an image held in this file "
                             f"(planes placed in other files, no TiffData, or sizes that are not the pages'): "
                             f"{has}, of kind {s.kind!r}. {NAME} reads an OME-TIFF that holds its image whole")
        n = len(s.shape) - 2
        if key.axes != "YX" or s.axes[n:] != "YX" or tuple(s.shape[n:]) != tuple(key.shape) or key.dtype is None:
            raise ValueError(f"{url}: {has}. {NAME} reads one grey page (YX) per plane, not pages with samples "
                             "(RGB) or planes kept several to a page")
        outer, sizes = s.axes[:n], tuple(int(v) for v in s.shape[:n])
        extra = [f"{a}={v}" for a, v in zip(outer, sizes) if a not in AXIS and v > 1]
        if extra or len(set(outer)) != len(outer):
            raise ValueError(f"{url}: {has}. {NAME} reads channels (C) and z planes (Z); it has no param for "
                             f"{', '.join(extra) or 'a repeated axis'} (T is time)")
        planes = int(np.prod(sizes))
        absent = [k for k, page in enumerate(s.pages) if page is None]
        if len(s.pages) != planes or absent:
            raise ValueError(f"{url}: {has}, and of its {planes} planes {len(s.pages) - len(absent)} have a page in "
                             f"this file (the first without: plane {absent[0] if absent else len(s.pages)}): the "
                             "OME-XML places the others in another file, or states more planes than the file has")
        self._page_shape = tuple(int(v) for v in key.shape)
        self._key = key
        self.dtype = np.dtype(key.dtype)
        self._pages: dict[int, tifffile.TiffPage] = {}      # plane -> its page, read whole and checked once
        n_c = sizes[outer.index("C")] if "C" in outer else 1
        px, self.channel_names = _pixels(tif, n_c)          # the names of the file's channels, in file order
        stated = tuple(px.get(k) for k in ("SizeY", "SizeX"))
        if px and stated != tuple(str(v) for v in self._page_shape):
            raise ValueError(f"{url}: {has}, but the first Image of the OME-XML states SizeY, SizeX {stated}: "
                             "series 0 is not that image, so its channel names and pixel sizes are not known")
        self._kept = _kept(exclude, self.channel_names, url)        # file indices of the array's channels
        grid = np.arange(planes).reshape(sizes)             # plane number by the file's outer indices
        if "C" in outer:
            grid = np.take(grid, self._kept, axis=outer.index("C"))
        keep = [i for i, v in enumerate(grid.shape) if v > 1]       # an axis of one plane is not an axis
        self._grid = grid.reshape([grid.shape[i] for i in keep])
        self._outer = "".join(AXIS[outer[i]] for i in keep)
        self.axes = self._outer + "yx"
        self.shape = tuple(self._grid.shape) + self._page_shape
        self.voxel_size_nm = _voxel_size(px, self.axes)

    def __del__(self) -> None:      # the harness never closes arrays; the staged file's handle goes with the array
        tif = getattr(self, "tif", None)
        if tif is not None:
            tif.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        keys = self._grid[tuple(region.get(a, slice(None)) for a in self._outer)]   # an int drops its axis
        sel = (region.get("y", slice(None)), region.get("x", slice(None)))
        if np.size(keys) == 0:
            return np.empty(np.shape(keys) + self._page_shape, self.dtype)[(Ellipsis,) + sel]
        planes = [self._plane(int(k), sel) for k in np.ravel(keys)]
        return np.stack(planes).reshape(np.shape(keys) + planes[0].shape)

    def _page(self, k: int) -> tifffile.TiffPage:
        """The page of plane k with all its tags, checked against the first page: tifffile reads the pages after
        the first as frames that are assumed to be stored like it."""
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
        """`sel` (rows, columns) of plane k: from the strips that hold the rows asked for when the page is stored
        in strips (`_strips`), else from the whole page as tifffile decodes it."""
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


def _pixels(tif: tifffile.TiffFile, n: int) -> tuple[dict[str, str], list[str | None]]:
    """The attributes of the Pixels element of the first Image of the file's OME-XML, as the text the file
    gives, and the Name of each of its n channels in file order: None for a channel the XML does not name, and
    for all of them when the XML's Channel elements are not one per channel. ({}, n times None) when the XML
    cannot be read or has no Pixels."""
    try:
        root = ElementTree.fromstring(tif.ome_metadata or "")
    except ElementTree.ParseError:
        return {}, [None] * n
    image = next((e for e in root if _tag(e) == "Image"), None)
    px = next((e for e in image if _tag(e) == "Pixels"), None) if image is not None else None
    if px is None:
        return {}, [None] * n
    names = [ch.get("Name") or None for ch in px if _tag(ch) == "Channel"]
    return dict(px.attrib), names if len(names) == n else [None] * n


def _tag(e: ElementTree.Element) -> str:
    """An element's name without its XML namespace."""
    return e.tag.rpartition("}")[2] if isinstance(e.tag, str) else ""


def _offers(names: list[str | None]) -> str:
    """The file's channels as an error message lists them: index and name, in file order."""
    lines = [f"\n  {i}: {_text(name) if name is not None else '(unnamed)'}" for i, name in enumerate(names[:LISTED])]
    more = f"\n  ... and {len(names) - LISTED} more" if len(names) > LISTED else ""
    return f"the file's {len(names)} channel(s), 0-based, in file order:{''.join(lines)}{more}"


def _kept(exclude: list | None, names: list[str | None], url: str) -> list[int]:
    """The file indices of the channels that stay, in file order, after `exclude` (indices and names). Raises
    with the file's channels for an entry that fits none or several of them, and when nothing would stay."""
    if exclude is None:
        return list(range(len(names)))
    if not isinstance(exclude, list) or not exclude:
        raise ValueError(f"params.exclude_channels must be a list of channel names and 0-based indices, e.g. "
                         f"[X, Y, Z] or [0, 1, 2], got {exclude!r}; {_offers(names)}")
    out: set[int] = set()
    for entry in exclude:
        if isinstance(entry, bool) or not isinstance(entry, (int, str)):
            raise ValueError(f"params.exclude_channels entry {entry!r} is neither a channel name nor a 0-based "
                             f"index (quote a name that YAML reads as something else); {_offers(names)}")
        if isinstance(entry, int):
            hits = [entry] if 0 <= entry < len(names) else []
        else:
            hits = [i for i, name in enumerate(names) if name == entry]
        if len(hits) != 1:
            why = (f"is the name of {len(hits)} channels ({', '.join(map(str, hits))}); give their indices"
                   if hits else "is not a channel of the file")
            raise ValueError(f"{url}: params.exclude_channels entry {entry!r} {why}; {_offers(names)}")
        out.add(hits[0])
    kept = [i for i in range(len(names)) if i not in out]
    if not kept:
        raise ValueError(f"{url}: params.exclude_channels leaves no channel; {_offers(names)}")
    return kept


def _voxel_size(px: dict[str, str], axes: str) -> dict[str, float] | None:
    """From the OME-XML's PhysicalSizeX/Y/Z and their units (µm when no unit is given, as OME defines), for the
    spatial axes the array has; None when the file states none in a unit of length this snippet knows."""
    out = {}
    for a in "zyx":
        v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
        try:
            size = float(v)
        except (TypeError, ValueError):
            continue
        if a in axes and 0 < size < float("inf") and unit in NM:
            out[a] = size * NM[unit]
    return out or None


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, got {len(src.urls)} urls")
    url = src.urls[0]
    if "::" in url:
        raise ValueError(f"{NAME} reads one OME-TIFF at a plain URL, not a zip member or a glob: {url}")
    path: Path = _retry(lambda: io.fetch(url))
    tif = tifffile.TiffFile(path)
    try:
        return _OmeTiff(tif, url, src.params.get("exclude_channels"))
    except BaseException:
        tif.close()
        raise
