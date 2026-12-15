"""A set of small multi-page TIFFs, one 2D field per file, chosen by glob over an HTTP directory index or a zip
(or listed one by one) and stacked along `z`; and, with `suffix`, the partner file of each (`<stem>_thr.tif`
beside `<stem>.tif`), in the order of the files the urls name.

Written for ImageJ TIFFs whose pages are the channels of one field (CYX) and whose partner files hold several
masks of that field as pages which their ImageJ header calls slices (ZYX): `page` picks one page of every file.
`exclude` leaves out the files of another kind (25 float32 files among 1,811 uint16 ones), which are bound as
their own array.

`open_array` lists the files and reads the first one's header. `read` opens the files it needs, checks each
against the first (pages, yx shape, dtype, pixel size) and, where the pages are uncompressed strips, fetches
only the rows the region covers.

An ImageJ stack is read as ImageJ reads its own files: from the first IFD, which states the number of images,
with the planes one after another from its data offset. The IFDs of the other pages lie at the end of the file
and are not asked for, so a file costs its header and the rows read, not its last block as well.
"""
import struct
from fnmatch import fnmatchcase
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-pages-partner-glob-i507"
GLOB_CHARS = "*?["
CHANNEL_AXES = "CQI"                # page axes read as channels: named C, or not named by the file (Q, I)
UNIT_NM = {"nm": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "microns": 1e3, "mm": 1e6, "cm": 1e7,
           "m": 1e9, "inch": 25.4e6}        # ImageJ's `unit=`, in nm; µ as U+00B5 and as the Greek letter
PIXEL_TOLERANCE = 1e-3              # relative difference in pixel size that counts as another pixel size
SHOWN = 8                           # how many names an error quotes


class _Strips(NamedTuple):
    """A plane stored as uncompressed strips of whole rows, which `_rows` reads by range."""
    offsets: tuple[int, ...]        # where each strip begins in the file
    per: int                        # rows per strip (the last may have fewer)


_Plane = _Strips | tifffile.TiffPage | tifffile.TiffFrame      # by range, or a page to decode whole


class _Stack:
    dtype: np.dtype
    voxel_size_nm: dict[str, float] | None

    def __init__(self, io: IO, urls: list[str], page: int | None):
        self._io, self._urls, self._page = io, urls, page
        self._open: tuple[int, tifffile.TiffFile, list[_Plane]] | None = None   # the last file opened
        self._staged = False
        self._first: tuple[str, int, tuple[int, int]] | None = None     # file 0: page axis, pages, (Y, X)
        planes = self._planes(0)        # sets dtype and voxel_size_nm, file 0's
        axis, n, yx = self._first
        channels = page is None and n > 1
        self._plane_shape: tuple[int, ...] = ((n,) if channels else ()) + yx
        many = len(urls) > 1
        self.axes = ("z" if many else "") + ("c" if channels else "") + "yx"
        self.shape: tuple[int, ...] = ((len(urls),) if many else ()) + self._plane_shape
        # uncompressed strips are read by range, only the rows of a region; anything else is decoded page by
        # page. A file staged with io.fetch (a deflated zip member) has been paid for whole
        self.access = ("file" if self._staged else
                       "chunk" if all(isinstance(p, _Strips) for p in planes) else "plane")

    def __del__(self) -> None:      # the harness never closes arrays; the open file's handle goes with the array
        if getattr(self, "_open", None) is not None:
            self._open[1].close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if "z" not in self.axes:
            return self._file(0, region)
        n = len(self._urls)
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._file(range(n)[z], region)      # IndexError when out of range, like numpy
        parts = [self._file(k, region) for k in range(n)[z]]
        if not parts:
            idx = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
            return np.empty((0,) + np.empty(self._plane_shape, self.dtype)[idx].shape, self.dtype)
        return np.stack(parts)

    def _file(self, k: int, region: dict[str, int | slice]) -> np.ndarray:
        """The region of file k, as (c, y, x) without the axes the region indexes by an integer."""
        planes = self._planes(k)
        tif = self._open[1]
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if self._page is not None:
            return self._window(tif, planes[self._page], y, x)
        if "c" not in self.axes:
            return self._window(tif, planes[0], y, x)
        c = region.get("c", slice(None))
        if not isinstance(c, slice):
            return self._window(tif, planes[range(len(planes))[c]], y, x)
        parts = [self._window(tif, planes[i], y, x) for i in range(len(planes))[c]]
        if not parts:
            return np.empty((0,) + np.empty(self._plane_shape[1:], self.dtype)[y, x].shape, self.dtype)
        return np.stack(parts)

    def _planes(self, k: int) -> list[_Plane]:
        """The planes of file k, checked against file 0. The file stays open until another is asked for."""
        if self._open is not None and self._open[0] == k:
            return self._open[2]
        if self._open is not None:
            self._open[1].close()
            self._open = None
        url = self._urls[k]
        try:
            fh: BinaryIO = self._io.open(url)
            tif, staged = tifffile.TiffFile(fh), False
        except NeedsFetch:      # a deflated zip member: stage the whole file
            tif, staged = tifffile.TiffFile(self._io.fetch(url)), True
        try:
            planes = self._checked(tif, url)
        except BaseException:
            tif.close()
            raise
        self._staged = self._staged or staged
        self._open = (k, tif, planes)
        return planes

    def _checked(self, tif: tifffile.TiffFile, url: str) -> list[_Plane]:
        first = tif.pages.first
        stack = _imagej_stack(tif)
        if stack is not None:           # the first IFD says it all: no other is read
            axis, n, start = stack
            yx, dtype = (first.imagelength, first.imagewidth), np.dtype(first.dtype)
            size = yx[0] * yx[1] * dtype.itemsize
            planes: list[_Plane] = [_Strips((start + i * size,), yx[0]) for i in range(n)]
            shape = (n,) + yx
        else:
            if len(tif.series) != 1:
                raise ValueError(f"{url}: {len(tif.series)} series ("
                                 + ", ".join(f"{t.axes} {tuple(t.shape)}" for t in tif.series[:SHOWN])
                                 + f"); {NAME} reads files of one series, so that no image of a file is passed over")
            s = tif.series[0]
            axes, shape = s.axes, tuple(s.shape)
            if len(axes) == 2 and axes == "YX":
                axis, n, yx = "", 1, shape
            elif len(axes) == 3 and axes[1:] == "YX":
                axis, n, yx = axes[0], shape[0], shape[1:]
            else:
                raise ValueError(f"{url}: tifffile axes {axes!r} {shape}; {NAME} reads files whose first series is "
                                 "single-sample YX pages with at most one axis before them (YX, CYX, ZYX, ...)")
            pages = list(s.pages)
            if len(pages) != n or any(p is None or tuple(p.shape) != yx for p in pages):
                raise ValueError(f"{url}: series[0] {axes} {shape} is not stored as one YX page per plane "
                                 f"({len(pages)} pages)")
            dtype = np.dtype(pages[0].dtype)
            if any(np.dtype(p.dtype) != dtype for p in pages):
                raise ValueError(f"{url}: the pages differ in dtype ({sorted({str(p.dtype) for p in pages})})")
            planes = [_Strips(tuple(p.dataoffsets), _strip_rows(p)) if _plain(tif, p) else p for p in pages]
        offers = f"pages 0..{n - 1}" + (f" (the file's {axis!r} axis)" if axis else "")
        page = self._page
        if page is not None and not 0 <= page < n:
            raise ValueError(f"{url}: page {page} is not in the file, which has {offers}")
        if page is None and n > 1 and axis not in CHANNEL_AXES:
            raise ValueError(f"{url}: the file names its {n} pages {axis!r} {shape}, not channels; set `page` to "
                             f"read one page of every file as a plane: {offers}")
        if self._first is None:         # file 0: the others are compared with it
            self._first, self.dtype, self.voxel_size_nm = (axis, n, yx), dtype, _pixel_size(tif, first)
            return planes
        if (axis, n, yx) != self._first or dtype != self.dtype:
            first = self._first
            raise ValueError(
                f"{url}: {dtype} with {n} page(s) {axis or '-'} of {yx} differs from the first file's {self.dtype} "
                f"with {first[1]} page(s) {first[0] or '-'} of {first[2]} ({self._urls[0]}). The files of one "
                "array agree in pages, yx shape and dtype: name this file in `exclude` (by the name the urls "
                "give it, in this array and in every array paired with it) and bind the files of the other "
                "kind as their own array")
        size = _pixel_size(tif, first)
        if (size is None) != (self.voxel_size_nm is None) or (size is not None and any(
                abs(size[a] - self.voxel_size_nm[a]) > PIXEL_TOLERANCE * self.voxel_size_nm[a] for a in "yx")):
            raise ValueError(f"{url}: pixel size {size} nm differs from the first file's {self.voxel_size_nm} "
                             f"({self._urls[0]}); the files of one array agree: `exclude` this file and bind "
                             "it in another array")
        return planes

    def _window(self, tif: tifffile.TiffFile, plane: _Plane, y: int | slice, x: int | slice) -> np.ndarray:
        """plane[y, x], fetching only the rows the window covers when the plane is uncompressed strips."""
        ny, nx = self._first[2]
        rows = range(ny)[y] if isinstance(y, slice) else range(range(ny)[y], range(ny)[y] + 1)
        cols = range(nx)[x] if isinstance(x, slice) else range(range(nx)[x], range(nx)[x] + 1)
        if len(rows) == 0 or len(cols) == 0:
            return np.empty((ny, nx), self.dtype)[y, x]
        y0, y1 = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        if isinstance(plane, _Strips):
            stored = self.dtype.newbyteorder(tif.byteorder)
            band = _rows(tif.filehandle, plane, stored, nx, y0, y1).astype(self.dtype, copy=False)
        else:
            band = np.asarray(plane.asarray())[y0:y1]
        return band[np.ix_(np.asarray(rows) - y0, np.asarray(cols))][
            slice(None) if isinstance(y, slice) else 0, slice(None) if isinstance(x, slice) else 0]


def _strip_rows(page: tifffile.TiffPage | tifffile.TiffFrame) -> int:
    key = page.keyframe
    return max(1, min(int(key.rowsperstrip or key.imagelength), int(key.imagelength)))


def _plain(tif: tifffile.TiffFile, page: tifffile.TiffPage | tifffile.TiffFrame) -> bool:
    """True for a page of uncompressed strips, one sample of whole bytes per pixel, each strip as long as its
    rows: the layout `_rows` reads by range (as `_Strips`)."""
    key = page.keyframe
    if (key.is_tiled or key.compression != 1 or key.predictor != 1 or key.fillorder != 1
            or key.samplesperpixel != 1 or key.imagedepth != 1 or key.dtype is None
            or key.bitspersample != key.dtype.itemsize * 8 or tif.byteorder not in "<>"):
        return False
    ny, nx = key.imagelength, key.imagewidth
    per, row = _strip_rows(page), nx * key.dtype.itemsize
    offsets, counts = page.dataoffsets, page.databytecounts
    strips = -(-ny // per)
    return (len(offsets) == strips and len(counts) == strips
            and all(counts[i] == (min(ny, (i + 1) * per) - i * per) * row for i in range(strips)))


def _rows(fh: tifffile.FileHandle, plane: _Strips, stored: np.dtype, nx: int, y0: int, y1: int) -> np.ndarray:
    """Rows y0..y1-1 of a plane at full width, as the file stores them (`stored`: its dtype and byte order): one
    range read per strip touched."""
    per, row = plane.per, nx * stored.itemsize
    parts = []
    for i in range(y0 // per, -(-y1 // per)):
        a, b = max(y0, i * per), min(y1, (i + 1) * per)
        fh.seek(plane.offsets[i] + (a - i * per) * row)
        data = fh.read((b - a) * row)
        if len(data) != (b - a) * row:
            raise ValueError(f"{fh.name}: file ends inside strip {i} of a plane (rows {a}..{b - 1})")
        parts.append(np.frombuffer(data, stored).reshape(b - a, nx))
    return parts[0] if len(parts) == 1 else np.concatenate(parts)


def _imagej_stack(tif: tifffile.TiffFile) -> tuple[str, int, int] | None:
    """(page axis, number of planes, offset of the first plane) for an ImageJ stack that the first IFD describes
    whole, else None (the file is then read by its tifffile series).

    ImageJ writes the planes of a stack one after another behind the first IFD and the IFDs of planes 1.. after
    the last plane; reading a file whose description states `images=` above 1, it ignores those IFDs and takes
    plane i at the first data offset + i * plane size. tifffile reads such a file the same way, after a look at
    the second IFD's position. That position stands in the first IFD, so this asks for the same without the end
    of the file: more than one plane along one of channels, slices or frames, the first page one uncompressed
    strip, and every plane lying before the next IFD and inside the file."""
    page = tif.pages.first
    meta = tif.imagej_metadata if tif.is_imagej else None
    if not meta or tif.is_bigtiff or tif.byteorder not in "<>" or not _plain(tif, page):
        return None
    if len(page.dataoffsets) != 1:
        return None
    counts = {axis: meta.get(key, 1) for axis, key in (("T", "frames"), ("Z", "slices"), ("C", "channels"))}
    if any(isinstance(v, bool) or not isinstance(v, int) or v < 1 for v in counts.values()):
        return None
    axes = [axis for axis, v in counts.items() if v > 1]
    if len(axes) != 1 or meta.get("images", counts[axes[0]]) != counts[axes[0]]:
        return None                 # one plane, a hyperstack, or a count the description contradicts
    n, start = counts[axes[0]], int(page.dataoffsets[0])
    end = start + n * page.imagelength * page.imagewidth * page.dtype.itemsize
    fh = tif.filehandle
    if end > fh.size:
        return None
    fh.seek(page.offset)            # a classic TIFF's IFD: tag count, 12 bytes a tag, the next IFD's offset
    head = fh.read(2)
    if len(head) != 2:
        return None
    fh.seek(page.offset + 2 + 12 * struct.unpack(tif.byteorder + "H", head)[0])
    tail = fh.read(4)
    if len(tail) != 4:
        return None
    following = struct.unpack(tif.byteorder + "I", tail)[0]
    if following and following < end:
        return None                 # an IFD among the planes: they are not one run
    return axes[0], n, start


def _pixel_size(tif: tifffile.TiffFile, page: tifffile.TiffPage) -> dict[str, float] | None:
    """y and x in nm, for an ImageJ TIFF whose description names a unit of length: ImageJ writes the calibration
    as X/YResolution in pixels per that unit. In any other TIFF the tags describe print size: None."""
    meta = tif.imagej_metadata if tif.is_imagej else None
    if not meta:
        return None
    unit = str(meta.get("unit", "")).strip().replace("\\u00B5", "µ").replace("\\u00b5", "µ")
    nm = UNIT_NM.get(unit) or UNIT_NM.get(unit.lower())
    if not nm:
        return None
    out: dict[str, float] = {}
    for a, name in (("y", "YResolution"), ("x", "XResolution")):
        num, den = page.tags[name].value if name in page.tags else (0, 0)
        if num and den:
            out[a] = nm * den / num
    return out if len(out) == 2 else None


def _split(url: str) -> tuple[str, str | None]:
    """(container or file url, member or glob after `::`, None for a plain url)."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    """The file name of a url: what follows its last `/` (or the `::` of a member at a zip's top level)."""
    container, member = _split(url)
    return (member if member is not None else container).rsplit("/", 1)[-1]


def _quote(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


def _files(src: Source, io: IO) -> list[str]:
    """The urls of the files read, in z order: each glob url as its matches sorted by name, the urls in binding
    order; without those `exclude` names; each replaced by its partner when `suffix` is set."""
    exclude = src.params.get("exclude") or []
    if isinstance(exclude, str) or not all(isinstance(p, str) and p for p in exclude):
        raise ValueError(f"exclude must be a list of file names or fnmatch patterns, not {exclude!r}")
    suffix = src.params.get("suffix")
    if suffix is not None and (not isinstance(suffix, str) or not suffix or "/" in suffix or "::" in suffix):
        raise ValueError(f"suffix must be a piece of a file name such as '_thr', not {suffix!r}")
    if not src.urls:
        raise ValueError(f"{NAME} needs at least one url")
    files: list[str] = []
    listed: dict[str, set[str]] = {}     # file url -> the names of the listing its glob was expanded from
    for url in src.urls:
        container, member = _split(url)
        matches = io.expand(url)
        if member is not None and any(ch in member for ch in GLOB_CHARS):
            prefix = container if container.endswith("/") else container + "::"
            there = {prefix + n for n in io.list(container)}
            listed.update(dict.fromkeys(matches, there))
        files += matches
    if len(set(files)) != len(files):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    unused = [p for p in exclude if not any(fnmatchcase(_name(u), p) for u in files)]
    if unused:
        raise ValueError(f"exclude names no file of the {len(files)} the urls stand for: {_quote(unused)}; an "
                         f"entry is matched against the file name alone, e.g. {_quote([_name(u) for u in files])}")
    files = [u for u in files if not any(fnmatchcase(_name(u), p) for p in exclude)]
    if not files:
        raise ValueError("exclude leaves no file")
    if suffix is None:
        return files
    partners = [_partner(u, suffix) for u in files]
    missing = [_name(u) for u, p in zip(files, partners) if u in listed and p not in listed[u]]
    if missing:
        raise ValueError(f"{len(missing)} of {len(files)} files have no partner '<stem>{suffix}<.ext>' beside "
                         f"them: {_quote(missing)}; another `suffix`, or `exclude` them (in the paired arrays too)")
    return partners


def _partner(url: str, suffix: str) -> str:
    """The url with `suffix` put before the extension of its file name: a/x_1.tif -> a/x_1_thr.tif."""
    name = _name(url)
    stem, dot, ext = name.rpartition(".")
    new = f"{stem}{suffix}.{ext}" if dot and stem else name + suffix
    return url[:len(url) - len(name)] + new


def open_array(src: Source, io: IO) -> Array:
    page = src.params.get("page")
    if page is not None and (isinstance(page, bool) or not isinstance(page, int)):
        raise ValueError(f"page must be a whole number (the index of one page of every file), not {page!r}")
    return _Stack(io, _files(src, io), page)
