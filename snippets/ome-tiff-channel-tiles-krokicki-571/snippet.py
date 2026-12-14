"""One page of a tiled TIFF at a plain URL, read tile by tile, chosen by page number (`level`) or, in a
multichannel OME-TIFF that stores one page per channel, by the channel's name (`channel`); optionally only a
rectangle of it (`window`).

It supersedes tiff-pyramid-tiles and reads what that one reads, the same way: `open_array` parses the header
and the IFD chain up to the page and reads no pixel data, `read` fetches the encoded segments (tiles, or
strips) that overlap the requested y/x box, decodes each with tifffile's own segment decoder and returns what
`page.asarray()[region]` would. An RGB page (tifffile axes YXS) is `cyx`, a grey page (YX) is `yx`.

What it adds is for a mask channel that was annotated in part only. The Expert masks of S-BIAD4192's
Figure4_5_Multichannel.ome.tif hold 255 on the structure, 0 on annotated background and 128 on every pixel
nobody annotated, which is all of the image outside one rectangle per class. Read whole as a binary mask, the
128 is foreground. `window` [y0, y1, x0, x1] makes the array that rectangle of the page (the EM channel is
bound with the same window, so the two pair), and `unannotated` names the value that must not be read: a
`read` that meets it raises instead of returning it as a label. With `unannotated` and no `window`, open
measures the annotated rectangle on the page's smallest reduced copy and, when it is not the whole page,
raises with the window to set.
"""
import time
import xml.etree.ElementTree as ElementTree
from typing import BinaryIO, Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "ome-tiff-channel-tiles-krokicki-571"
ATTEMPTS = 6                             # tries per step that makes requests
COARSE_MAX = 1 << 22                     # pixels of the largest reduced copy open reads to find the annotated part
REACH = 4                                # reduced pixels to either side of an edge found there that are read in full
TO_NM = {"nm": 1.0, "µm": 1000.0, "um": 1000.0, "mm": 1e6}
T = TypeVar("T")


def _transient(e: Exception) -> bool:
    """A failure worth asking again for: the HTTP client's transport errors (timeouts, a connection dropped or
    cut inside a body, a proxy's 502) and 5xx/429 answers. Told by class name, since a snippet may not import
    the client."""
    names = {c.__name__ for c in type(e).__mro__}
    status = getattr(getattr(e, "response", None), "status_code", None)
    return "TransportError" in names or ("HTTPStatusError" in names and isinstance(status, int)
                                         and (status >= 500 or status == 429))


def _retry(step: Callable[[], T]) -> T:
    """`step()`, tried up to ATTEMPTS times while it fails in transit; any other error is raised at once."""
    for attempt in range(ATTEMPTS):
        try:
            return step()
        except Exception as e:      # BudgetExceeded, HostNotAllowed, NeedsFetch, ValueError: not transient
            if attempt == ATTEMPTS - 1 or not _transient(e):
                raise
            time.sleep(2 ** attempt)
    raise AssertionError("unreachable")


def _picked(sel: int | slice, n: int) -> tuple[range, bool]:
    """The indices `sel` picks on an axis of length n, and whether the axis stays in the result (a slice) or
    is dropped (an integer; IndexError when out of range, like numpy)."""
    if isinstance(sel, slice):
        return range(n)[sel], True
    i = range(n)[sel]
    return range(i, i + 1), False


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _ome_channels(description: str | None) -> tuple[list[str], dict[str, float] | None, str | None]:
    """What page 0's OME-XML says: the channel names in page order, the pixel size in nm, and, when the file
    is not one this snippet finds channels in, why not (the names are then empty)."""
    if not description or "<OME" not in description[:2048]:
        return [], None, "the file is not an OME-TIFF (its first page carries no OME-XML)"
    try:
        root = ElementTree.fromstring(description)
    except ElementTree.ParseError as e:
        return [], None, f"its OME-XML does not parse ({e})"
    pixels = [el for el in root.iter() if _local(el.tag) == "Pixels"]
    if len(pixels) != 1:
        return [], None, f"its OME-XML describes {len(pixels)} images, not one"
    px = pixels[0]
    channels = [el for el in px if _local(el.tag) == "Channel"]
    data = [el for el in px if _local(el.tag) == "TiffData"]
    count = len(channels)
    why = None
    if px.get("SizeZ", "1") != "1" or px.get("SizeT", "1") != "1":
        why = f"it has SizeZ {px.get('SizeZ')} and SizeT {px.get('SizeT')}: a page is not a channel"
    elif px.get("SizeC") != str(count) or any(ch.get("SamplesPerPixel", "1") != "1" for ch in channels):
        why = f"its {count} Channel elements are not SizeC {px.get('SizeC')} one-sample channels"
    elif any(el.get("IFD", "0") != "0" or el.get("PlaneCount", str(count)) != str(count)
             or el.get("FirstC", "0") != "0" or len(el) for el in data) or len(data) > 1:
        why = "its TiffData does not put the channels on the pages in order from page 0"
    if why:
        return [], None, why
    voxel = {}
    for axis in "yx":
        size, unit = px.get(f"PhysicalSize{axis.upper()}"), px.get(f"PhysicalSize{axis.upper()}Unit", "µm")
        try:
            if unit in TO_NM and float(size) > 0:       # float(None) raises TypeError
                voxel[axis] = float(size) * TO_NM[unit]
        except (TypeError, ValueError):
            pass
    names = [ch.get("Name") or "" for ch in channels]
    return names, (voxel if len(voxel) == 2 else None), None


def _check_page(page: object, url: str, what: str) -> tifffile.TiffPage:
    """`page`, checked to be one this snippet reads segment by segment."""
    if not isinstance(page, tifffile.TiffPage) or page.axes not in ("YX", "YXS"):
        raise ValueError(f"{url}: {what} has tifffile axes {getattr(page, 'axes', None)!r} "
                         f"{tuple(getattr(page, 'shape', ()))}; {NAME} reads grey (YX) or RGB (YXS) pages only")
    if page.planarconfig != 1 and page.samplesperpixel > 1:
        raise ValueError(f"{url}: {what} stores its samples in separate planes (PlanarConfiguration 2); "
                         f"{NAME} reads interleaved samples only")
    if len(page.dataoffsets) != len(page.databytecounts):
        raise ValueError(f"{url}: {what} has {len(page.dataoffsets)} segment offsets and "
                         f"{len(page.databytecounts)} byte counts")
    return page


def _segments(fh: BinaryIO, page: tifffile.TiffPage, url: str, what: str,
              y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """Rows y0..y1 and columns x0..x1 of the page as (rows, columns, samples), from the segments they overlap."""
    ny, nx = page.shape[:2]
    samples = page.shape[2] if len(page.shape) == 3 else 1
    th, tw = page.chunks[:2]                # tile, or strip (rows per strip x the page's width)
    across = -(-nx // tw)                   # segments per row of segments
    out = np.full((y1 - y0, x1 - x0, samples), page.nodata, page.dtype)
    for ty in range(y0 // th, (y1 - 1) // th + 1):
        for tx in range(x0 // tw, (x1 - 1) // tw + 1):
            index = ty * across + tx
            offset, count = page.dataoffsets[index], page.databytecounts[index]
            if count == 0:                  # a segment the file does not store: nodata
                continue
            fh.seek(offset)
            data = fh.read(count)
            if len(data) != count:
                raise ValueError(f"{url}: file ends inside segment {index} of {what}")
            segment, (_, _, sy, sx, _), (_, h, w, _) = page.decode(data, index, jpegtables=page.jpegtables)
            if (sy, sx) != (ty * th, tx * tw):
                raise ValueError(f"{url}: segment {index} of {what} is at y {sy}, x {sx}, not at y {ty * th}, "
                                 f"x {tx * tw} where its index puts it")
            h, w = min(h, ny - sy), min(w, nx - sx)         # an edge segment is stored padded
            a, b = max(y0, sy), min(y1, sy + h)
            c, d = max(x0, sx), min(x1, sx + w)
            out[a - y0:b - y0, c - x0:d - x0] = np.asarray(segment).reshape(
                segment.shape[1], segment.shape[2], -1)[a - sy:b - sy, c - sx:d - sx]
    return out


class _Page:
    def __init__(self, io: IO, url: str, level: int | None, channel: str | None,
                 window: tuple[int, int, int, int] | None, unannotated: int | None):
        self._io, self._url, self._unannotated = io, url, unannotated
        self._level, self._what, self._page_shape, self.dtype, self.voxel_size_nm = _retry(
            lambda: self._header(level, channel))
        ny, nx = self._page_shape[:2]
        if window is None and unannotated is not None:
            found = _retry(self._annotated)             # None: not measured, or the whole page
            if found is not None:
                raise ValueError(
                    f"{url}: {self._what} ({ny} x {nx}) holds params.unannotated {unannotated} outside rows "
                    f"{found[0]}..{found[1]}, columns {found[2]}..{found[3]}, as found on its smallest reduced "
                    "copy and placed on one line of the page through each edge: only that part was annotated. "
                    "Set params.window to "
                    f"[{found[0]}, {found[1]}, {found[2]}, {found[3]}] here and on the raw array this pairs with; "
                    "a read that still meets the value raises, so a window a little too wide shows")
        y0, y1, x0, x1 = window or (0, ny, 0, nx)
        if not (0 <= y0 < y1 <= ny and 0 <= x0 < x1 <= nx):
            raise ValueError(f"{url}: params.window {list(window or ())} [y0, y1, x0, x1] does not lie in "
                             f"{self._what}, which is {ny} rows x {nx} columns: 0 <= y0 < y1 <= {ny} and "
                             f"0 <= x0 < x1 <= {nx}")
        self._y0, self._x0, self._ny, self._nx = y0, x0, y1 - y0, x1 - x0
        self._samples: int = self._page_shape[2] if len(self._page_shape) == 3 else 0     # 0: a grey page
        self.shape: tuple[int, ...] = ((self._samples, self._ny, self._nx) if self._samples
                                       else (self._ny, self._nx))
        self.axes = "cyx" if self._samples else "yx"
        self.access = "chunk"           # a y/x box costs the segments it overlaps

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        rows, keep_y = _picked(region.get("y", slice(None)), self._ny)
        cols, keep_x = _picked(region.get("x", slice(None)), self._nx)
        chans, keep_c = _picked(region.get("c", slice(None)), self._samples) if self._samples else (range(1), False)
        if len(rows) == 0 or len(cols) == 0 or len(chans) == 0:
            out = np.empty((len(chans), len(rows), len(cols)), self.dtype)
        else:
            y0, y1 = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
            x0, x1 = min(cols[0], cols[-1]), max(cols[0], cols[-1]) + 1
            box = _retry(lambda: self._box(self._y0 + y0, self._y0 + y1, self._x0 + x0, self._x0 + x1))
            if rows.step != 1:
                box = box[np.asarray(rows) - y0]
            if cols.step != 1:
                box = box[:, np.asarray(cols) - x0]
            out = np.moveaxis(box, 2, 0)                # (samples or 1, rows, columns)
            if chans != range(out.shape[0]):
                out = out[list(chans)]
            if self._unannotated is not None:
                n = int(np.count_nonzero(out == self._unannotated))
                if n:
                    raise ValueError(
                        f"{self._url}: {n} of the pixels read from {self._what} (rows {self._y0 + y0}.."
                        f"{self._y0 + y1}, columns {self._x0 + x0}..{self._x0 + x1} of the page) hold params."
                        f"unannotated {self._unannotated}: nobody annotated them, so they are not returned as a "
                        "label. params.window has to be the annotated rectangle and no more")
        if not self._samples:
            return out[0][tuple(slice(None) if keep else 0 for keep in (keep_y, keep_x))]
        return out[tuple(slice(None) if keep else 0 for keep in (keep_c, keep_y, keep_x))]

    def _tiff(self) -> tifffile.TiffFile:
        return tifffile.TiffFile(self._io.open(self._url))      # NeedsFetch (no ranges) is not caught: a file
                                                                # staged whole is what this snippet is not for

    def _header(self, level: int | None, channel: str | None
                ) -> tuple[int, str, tuple[int, ...], np.dtype, dict[str, float] | None]:
        """The page's number, how errors name it, its shape and dtype, and the pixel size its OME-XML gives."""
        with self._tiff() as tif:
            first = tif.pages[0]
            names, voxel, why = _ome_channels(getattr(first, "description", None)) if level is None else ([], None, "")
            listed = "; ".join(f"{i}: {n!r}" for i, n in enumerate(names))
            if channel is not None:
                if why:
                    raise ValueError(f"{self._url}: params.channel {channel!r} cannot be looked up: {why}. "
                                     "Choose the page with params.level, its 0-based number in file order")
                if names.count(channel) != 1:
                    raise ValueError(f"{self._url}: params.channel {channel!r} is "
                                     f"{'the name of several' if channel in names else 'not one'} of the file's "
                                     f"{len(names)} channels. By page (params.level): {listed}")
                level, what = names.index(channel), f"channel {channel!r} (page {names.index(channel)})"
            elif level is None and len(names) > 1:
                raise ValueError(f"{self._url}: the file is an OME-TIFF of {len(names)} channels, one page each, "
                                 f"and an array is one of them: set params.channel to its name. By page: {listed}")
            else:
                voxel = None if level is not None else voxel
                level = level or 0
                what = f"page {level}"
            try:
                page = tif.pages[level]
            except IndexError:
                raise ValueError(f"{self._url}: {what} is past the file's last page "
                                 f"(it has {len(tif.pages)})") from None
            page = _check_page(page, self._url, what)
            if channel is not None and (tuple(page.shape) != tuple(first.shape) or page.dtype != first.dtype):
                raise ValueError(f"{self._url}: {what} is {page.dtype} {tuple(page.shape)} and page 0 "
                                 f"{first.dtype} {tuple(first.shape)}: the pages are not the channels of one image")
            return level, what, tuple(page.shape), np.dtype(page.dtype), voxel

    def _open_page(self, tif: tifffile.TiffFile) -> tifffile.TiffPage:
        page = _check_page(tif.pages[self._level], self._url, self._what)
        if tuple(page.shape) != self._page_shape or np.dtype(page.dtype) != self.dtype:
            raise ValueError(f"{self._url}: {self._what} is now {page.dtype} {tuple(page.shape)}, it was "
                             f"{self.dtype} {self._page_shape} at open; the file changed")
        return page

    def _box(self, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        with self._tiff() as tif:
            return _segments(tif.filehandle, self._open_page(tif), self._url, self._what, y0, y1, x0, x1)

    def _annotated(self) -> tuple[int, int, int, int] | None:
        """The rectangle [y0, y1, x0, x1] of the page outside which every pixel of its smallest reduced copy (its
        last SubIFD) is `unannotated`, each edge then placed on a line of the page itself; None when that is
        the whole page, or the page has no reduced copy small enough to read at open."""
        with self._tiff() as tif:
            page = self._open_page(tif)
            if not page.subifds:
                return None
            small = page.pages[len(page.subifds) - 1]
            if (not isinstance(small, tifffile.TiffPage) or small.axes != "YX" or small.dtype != page.dtype
                    or small.shape[0] * small.shape[1] > COARSE_MAX):
                return None
            small = _check_page(small, self._url, f"the smallest reduced copy of {self._what}")
            sy, sx = small.shape[:2]
            marked = _segments(tif.filehandle, small, self._url, "a reduced copy", 0, sy, 0, sx)[:, :, 0] \
                != self._unannotated
            ny, nx = self._page_shape[:2]
            rows, cols = np.flatnonzero(marked.any(axis=1)), np.flatnonzero(marked.any(axis=0))
            if len(rows) == 0:
                raise ValueError(f"{self._url}: every pixel of the smallest reduced copy of {self._what} holds "
                                 f"params.unannotated {self._unannotated}: nothing of it was annotated")
            fy, fx = -(-ny // sy), -(-nx // sx)
            y0, y1 = int(rows[0]) * fy, min((int(rows[-1]) + 1) * fy, ny)
            x0, x1 = int(cols[0]) * fx, min((int(cols[-1]) + 1) * fx, nx)
            if (y0, y1, x0, x1) == (0, ny, 0, nx):
                return None
            # a reduced copy smears an edge over a few of its pixels: each edge is placed on one line of the
            # page itself, through the middle of the rectangle, REACH reduced pixels to either side of it
            yc, xc = (y0 + y1) // 2, (x0 + x1) // 2

            def placed(at: int, f: int, n: int, along_y: bool, first: bool) -> int:
                a, b = max(at - REACH * f, 0), min(at + REACH * f, n)
                line = (_segments(tif.filehandle, page, self._url, self._what, a, b, xc, xc + 1) if along_y
                        else _segments(tif.filehandle, page, self._url, self._what, yc, yc + 1, a, b))
                hits = np.flatnonzero(line.reshape(-1) != self._unannotated)
                return at if len(hits) == 0 else a + int(hits[0]) if first else a + int(hits[-1]) + 1

            return (placed(y0, fy, ny, True, True), placed(y1, fy, ny, True, False),
                    placed(x0, fx, nx, False, True), placed(x1, fx, nx, False, False))


def _int(params: dict, name: str) -> int | None:
    value = params.get(name)
    if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
        raise ValueError(f"params.{name} must be an integer >= 0, got {value!r}")
    return value


def _window(params: dict) -> tuple[int, int, int, int] | None:
    value = params.get("window")
    if value is None:
        return None
    if (not isinstance(value, (list, tuple)) or len(value) != 4
            or any(isinstance(v, bool) or not isinstance(v, int) for v in value)):
        raise ValueError(f"params.window must be four integers [y0, y1, x0, x1], the rows y0..y1 (y1 not "
                         f"included) and columns x0..x1 of the page that make the array, got {value!r}")
    return value[0], value[1], value[2], value[3]


def _file(src: Source, io: IO) -> str:
    """The one file the urls stand for: their only match, or match `params.index` of the sorted matches."""
    index = _int(src.params, "index")
    files = [f for url in src.urls for f in _retry(lambda: io.expand(url))]
    if not files:
        raise ValueError(f"{NAME} needs a url, and a glob has to match a file")
    if len(set(files)) != len(files):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    if index is None:
        if len(files) > 1:
            raise ValueError(f"the urls stand for {len(files)} files and one array is one file: set params.index "
                             f"(0..{len(files) - 1}, the position among the sorted matches) or bind one url")
        return files[0]
    if index >= len(files):
        raise ValueError(f"params.index {index} is out of range: the urls stand for {len(files)} file(s)")
    return files[index]


def open_array(src: Source, io: IO) -> Array:
    level, channel = _int(src.params, "level"), src.params.get("channel")
    if channel is not None and (not isinstance(channel, str) or level is not None):
        raise ValueError(f"params.channel is a channel's name as the file's OME-XML writes it, given without "
                         f"params.level; got channel {channel!r}, level {level!r}")
    return _Page(io, _file(src, io), level, channel, _window(src.params), _int(src.params, "unannotated"))
