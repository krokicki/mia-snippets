"""Single-page TIFF files (grey YX, or RGB YXS with the samples as c), one file per z plane, from zip members
or directory files chosen by glob (or listed one by one); or, with params.ids, the points of the ImageJ point /
multi-point ROI that each of those TIFFs carries in its own ImageJ metadata (the selection that was active when
ImageJ saved the file), marked on that file's pixel grid as zyx uint16.

The two forms take the same urls and order them the same way, so plane k of the label is the ROI of the file
that is plane k of the image.

No ImageJ ROI library is on the harness allowlist, so the ROI is parsed here: the 64-byte big-endian header,
the coordinate block after it (integer, and float when the ROI has sub-pixel resolution) and, through the second
header, the per-point counter block. The label form reads headers and metadata only, never pixels. The image
form reads the rows it is asked for when the pixels are stored uncompressed. See README.md."""
import struct
from typing import NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
ROI_TYPES = {0: "polygon", 1: "rectangle", 2: "oval", 3: "line", 4: "freeline", 5: "polyline", 6: "noRoi",
             7: "freehand", 8: "traced", 9: "angle", 10: "point"}
ROI_POINT = 10
SUB_PIXEL = 128             # header option bit: float coordinates follow the integer ones
HEADER, HEADER2 = 64, 52    # bytes of the header, and of the second header up to the end of its counters offset
IDS = ("point", "counter")
NO_ROI = ("empty",)
MAX_RADIUS = 64
LISTED = 100                # file names an error lists before it says how many more there are


class _Header(NamedTuple):
    """What one TIFF's first page says."""
    shape: tuple[int, ...]              # (Y, X) or (Y, X, S), as stored
    dtype: np.dtype                     # native byte order
    stored: np.dtype                    # the file's byte order
    voxel: dict[str, float] | None      # nm per pixel along y and x, when ImageJ calibrated the file
    offset: int | None                  # of the pixel block, when its rows can be read by range


def _open(io: IO, url: str) -> tuple[tifffile.TiffFile, bool]:
    """The TIFF at url and whether it is read by range (else it was staged whole)."""
    try:
        try:
            return tifffile.TiffFile(io.open(url)), True
        except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
            return tifffile.TiffFile(io.fetch(url)), False
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url}: not a TIFF file ({e})") from e


def _header(tif: tifffile.TiffFile, url: str) -> _Header:
    s = tif.series[0]
    if len(tif.series) != 1 or len(tif.pages) != 1 or s.axes not in ("YX", "YXS"):
        raise ValueError(f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)}, {len(tif.series)} series, "
                         f"{len(tif.pages)} page(s); this snippet reads single-page YX or YXS (RGB) TIFFs only")
    page = tif.pages[0]
    dtype = np.dtype(page.dtype)
    return _Header(tuple(int(n) for n in s.shape), dtype, dtype.newbyteorder(tif.byteorder), _voxel_size(tif),
                   _data_offset(page, tuple(s.shape)))


def _data_offset(page: tifffile.TiffPage, shape: tuple[int, ...]) -> int | None:
    """File offset of the pixel block when it is stored raw in one run, row after row (rows can be read by
    range); None when the page has to be decoded."""
    if page.compression != 1 or page.predictor != 1 or page.fillorder != 1 or page.is_tiled:
        return None
    offsets, counts = page.dataoffsets, page.databytecounts      # strips, in row order
    size = int(np.prod(shape)) * np.dtype(page.dtype).itemsize
    if not offsets or len(offsets) != len(counts) or sum(counts) != size:
        return None
    if any(o + c != nxt for o, c, nxt in zip(offsets, counts, offsets[1:])):
        return None
    return int(offsets[0])


def _voxel_size(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """From ImageJ's unit and X/YResolution (pixels per unit); None when the file has no unit of length (ImageJ
    writes `inch` with 1 pixel per inch for an uncalibrated image)."""
    meta = tif.imagej_metadata or {}
    if not tif.is_imagej or meta.get("unit") not in NM:
        return None
    out, tags = {}, tif.pages[0].tags
    for a, tag in (("y", "YResolution"), ("x", "XResolution")):
        num, den = tags[tag].value if tag in tags else (0, 0)
        if num and den:
            out[a] = den / num * NM[meta["unit"]]
    return out or None


def _same_grid(h: _Header, first: _Header, url: str, first_url: str, pixels: bool) -> None:
    """Raise unless file `url` can be a plane of the array that `first_url` started."""
    if h.shape[:2] != first.shape[:2] or (pixels and (h.shape != first.shape or h.dtype != first.dtype)):
        raise ValueError(f"{url}: {h.dtype} {h.shape} differs from the first file's {first.dtype} {first.shape} "
                         f"({first_url}); all files of one array must agree. Bind the files of each shape and "
                         "dtype as an array of their own")
    if h.voxel != first.voxel:
        raise ValueError(f"{url}: pixel size {h.voxel} nm differs from the first file's {first.voxel} "
                         f"({first_url}); one array has one pixel size. Bind the files of each calibration as an "
                         "array of their own")


class _Stack:
    """Files as z planes: `_plane(k, inner)` is file k's part of a region; a single file has no z axis."""
    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype
    voxel_size_nm: dict[str, float] | None
    access: str

    def _plane(self, k: int, inner: dict[str, int | slice]) -> np.ndarray:
        raise NotImplementedError

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = {a: region.get(a, slice(None)) for a in self.axes if a != "z"}
        if "z" not in self.axes:
            return self._plane(0, inner)
        sel, n = region.get("z", slice(None)), self.shape[0]
        if not isinstance(sel, slice):
            return self._plane(range(n)[sel], inner)        # IndexError when out of range, like numpy
        planes = [self._plane(k, inner) for k in range(n)[sel]]
        if not planes:
            return np.empty((0,) + np.empty(self.shape[1:], self.dtype)[tuple(inner.values())].shape, self.dtype)
        return np.stack(planes)


class _Images(_Stack):
    """The files' pixels: zyx, or zcyx for files with samples. Only the first file is opened at open."""

    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        self._file: tuple[int, tifffile.TiffFile, _Header] | None = None    # the file read last, kept open
        self._decoded: tuple[int, np.ndarray] | None = None                 # a compressed page, decoded once
        self._first: _Header | None = None
        tif, first, ranged = self._open(0)
        self._first = first
        plane = first.shape[2:] + first.shape[:2]                           # (S,) Y, X
        self.axes = ("z" if len(urls) > 1 else "") + ("cyx" if len(plane) == 3 else "yx")
        self.shape = ((len(urls),) if len(urls) > 1 else ()) + plane
        self.dtype = first.dtype
        self.voxel_size_nm = first.voxel
        # rows by range from a stored member or plain url; else the page is decoded, or the file staged, whole
        self.access = "chunk" if ranged and first.offset is not None else "plane"

    def __del__(self) -> None:      # the harness never closes arrays; a staged file's handle goes with the array
        if getattr(self, "_file", None) is not None:
            self._file[1].close()

    def _open(self, k: int) -> tuple[tifffile.TiffFile, _Header, bool]:
        """File k, checked against file 0 and kept open until another file is asked for."""
        if self._file is not None and self._file[0] == k:
            return self._file[1], self._file[2], True
        tif, ranged = _open(self._io, self._urls[k])
        try:
            h = _header(tif, self._urls[k])
            if self._first is not None:
                _same_grid(h, self._first, self._urls[k], self._urls[0], pixels=True)
        except Exception:
            tif.close()
            raise
        if self._file is not None:
            self._file[1].close()
        self._file = (k, tif, h)
        return tif, h, ranged

    def _plane(self, k: int, inner: dict[str, int | slice]) -> np.ndarray:
        tif, h, _ = self._open(k)
        ny, y = h.shape[0], inner["y"]
        rows = range(ny)[y] if isinstance(y, slice) else range(range(ny)[y], range(ny)[y] + 1)
        if len(rows) == 0:
            block = np.empty((0,) + h.shape[1:], self.dtype)
        else:
            lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
            block = self._rows(k, tif, h, lo, hi)
            if rows.step != 1:
                block = block[np.arange(rows.start, rows.stop, rows.step) - lo]
        if block.ndim == 3:
            block = np.moveaxis(block, 2, 0)                # samples in front: (S, rows, X)
        index = tuple((slice(None) if isinstance(y, slice) else 0) if a == "y" else inner[a]
                      for a in self.axes if a != "z")
        return np.array(block[index])       # a copy, C-ordered

    def _rows(self, k: int, tif: tifffile.TiffFile, h: _Header, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi of file k as (hi - lo, X) or (hi - lo, X, S), in the array's dtype; a copy."""
        if h.offset is None:        # compressed, tiled or bit-packed: the page is decoded whole
            if self._decoded is None or self._decoded[0] != k:
                self._decoded = (k, np.asarray(tif.pages[0].asarray()).reshape(h.shape))
            return self._decoded[1][lo:hi].astype(self.dtype)
        width = int(np.prod(h.shape[1:])) * h.stored.itemsize     # bytes of one row
        fh = tif.filehandle
        fh.seek(h.offset + lo * width)
        buf = fh.read((hi - lo) * width)
        if len(buf) != (hi - lo) * width:
            raise ValueError(f"{self._urls[k]}: the file ends inside its pixel data")
        return np.frombuffer(buf, h.stored).reshape((hi - lo,) + h.shape[1:]).astype(self.dtype)


class _Points(_Stack):
    """The files' embedded ROI points on each file's yx grid: 0 where no point is, else the point's id. Every
    file's header and ROI are read and checked at open; a plane is painted when it is read."""

    def __init__(self, io: IO, urls: list[str], ids: str, radius: int, empty: bool):
        self._radius = radius
        self._marks: list[tuple[np.ndarray, np.ndarray, np.ndarray]] = []      # per file: rows, cols, ids
        self.points: list[list[dict[str, float | int]]] = []                   # per file, for whoever asks
        first: _Header | None = None
        without, overlays = [], 0
        for url in urls:
            tif, _ = _open(io, url)
            with tif:
                h = _header(tif, url)
                if first is None:
                    first = h
                _same_grid(h, first, url, urls[0], pixels=False)
                meta = tif.imagej_metadata or {}
            roi = meta.get("ROI")
            if roi is None:
                without.append(url)
                overlays += "Overlays" in meta
                self._marks.append((np.empty(0, np.intp), np.empty(0, np.intp), np.empty(0, np.uint16)))
                self.points.append([])
                continue
            if not isinstance(roi, (bytes, bytearray)):
                raise ValueError(f"{url}: the ImageJ metadata's ROI entry is a {type(roi).__name__}, not one "
                                 "ROI's bytes")
            ny, nx = h.shape[:2]
            found = []
            for x, y, counter, position in _roi_points(bytes(roi), url):
                row, col = int(np.floor(y)), int(np.floor(x))
                if not (0 <= row < ny and 0 <= col < nx):
                    raise ValueError(f"{url}: ROI point x={x:g} y={y:g} lies outside the file's {ny}x{nx} image")
                found.append({"x": x, "y": y, "row": row, "col": col, "counter": counter, "position": position,
                              "id": len(found) + 1 if ids == "point" else counter + 1})
            if len(found) > np.iinfo(np.uint16).max:
                raise ValueError(f"{url}: {len(found)} points do not fit uint16 ids")
            self._marks.append((np.array([p["row"] for p in found], np.intp),
                                np.array([p["col"] for p in found], np.intp),
                                np.array([p["id"] for p in found], np.uint16)))
            self.points.append(found)
        if without and not empty:
            names = ", ".join(u.rsplit("::", 1)[-1].rsplit("/", 1)[-1] for u in without[:LISTED])
            more = f" and {len(without) - LISTED} more" if len(without) > LISTED else ""
            note = (f" ({overlays} of them have an ImageJ overlay, which this snippet does not read)"
                    if overlays else "")
            raise ValueError(f"{len(without)} of the {len(urls)} files have no ROI in their ImageJ metadata{note}: "
                             f"{names}{more}. Leave these files out of the urls (of this label and of the raw it "
                             "pairs with), or set params.no_roi to 'empty' to give each of them a plane without "
                             "points")
        assert first is not None
        self._plane_shape = first.shape[:2]
        self.axes = "zyx" if len(urls) > 1 else "yx"
        self.shape = ((len(urls),) if len(urls) > 1 else ()) + self._plane_shape
        self.dtype = np.dtype(np.uint16)
        self.voxel_size_nm = first.voxel
        self.access = "plane"       # a plane costs no bytes after open; the harness may read it whole
        self._painted: tuple[int, np.ndarray] | None = None

    def _plane(self, k: int, inner: dict[str, int | slice]) -> np.ndarray:
        if self._painted is None or self._painted[0] != k:
            self._painted = (k, self._paint(k))
        return self._painted[1][inner["y"], inner["x"]].copy()

    def _paint(self, k: int) -> np.ndarray:
        ny, nx = self._plane_shape
        rows, cols, ids = self._marks[k]
        plane, r = np.zeros((ny, nx), np.uint16), self._radius
        if r == 0:
            plane[rows, cols] = ids     # file order: of two points in one pixel the later is kept
            return plane
        d = np.arange(-r, r + 1)
        disc = (d[:, None] ** 2 + d[None, :] ** 2).astype(np.uint16)       # squared distance to the centre
        near = np.full((ny, nx), r * r + 1, np.uint16)                      # to the nearest point so far
        for row, col, i in zip(rows.tolist(), cols.tolist(), ids.tolist()):
            y0, x0 = row - r, col - r
            ys, xs = slice(max(y0, 0), min(row + r + 1, ny)), slice(max(x0, 0), min(col + r + 1, nx))
            d2 = disc[ys.start - y0:ys.stop - y0, xs.start - x0:xs.stop - x0]
            closer = d2 < near[ys, xs]      # a pixel in reach of two points goes to the nearer, a tie to the
            near[ys, xs][closer] = d2[closer]                               # earlier
            plane[ys, xs][closer] = i
        return plane


def _roi_points(b: bytes, name: str) -> list[tuple[float, float, int, int]]:
    """The points of one ImageJ point / multi-point ROI as (x, y, counter, position), in the ROI's order. x and y
    are image pixel coordinates (float when the ROI has sub-pixel resolution); counter is the 0-based index of
    the multi-point tool's counter the point was clicked with and position the 1-based stack slice it was
    clicked on, both 0 when the ROI has no counter block."""
    if len(b) < HEADER or b[:4] != b"Iout":
        raise ValueError(f"{name}: the embedded ROI is not an ImageJ ROI (starts with {b[:4]!r}, {len(b)} bytes)")
    version, kind = struct.unpack_from(">hB", b, 4)
    top, left, _bottom, _right, n = struct.unpack_from(">4hH", b, 8)
    options, = struct.unpack_from(">H", b, 50)
    header2, = struct.unpack_from(">i", b, 60)
    if kind != ROI_POINT:
        raise ValueError(f"{name}: the embedded ROI is of type {ROI_TYPES.get(kind, kind)}, not a point or "
                         "multi-point ROI; this snippet marks points only")
    if n == 0:          # more than 65535 points: the count is in the 4 bytes after the short
        n, = struct.unpack_from(">i", b, 18)
    sub_pixel = bool(options & SUB_PIXEL) and version >= 222
    end = HEADER + (12 if sub_pixel else 4) * n
    if n < 0 or end > len(b):
        raise ValueError(f"{name}: the embedded ROI's {n} points need {end} bytes, it has {len(b)}")
    if sub_pixel:
        xs = struct.unpack_from(f">{n}f", b, HEADER + 4 * n)
        ys = struct.unpack_from(f">{n}f", b, HEADER + 8 * n)
    else:               # shorts relative to the bounding box; ImageJ reads a negative one as 0
        xs = tuple(float(left + max(v, 0)) for v in struct.unpack_from(f">{n}h", b, HEADER))
        ys = tuple(float(top + max(v, 0)) for v in struct.unpack_from(f">{n}h", b, HEADER + 2 * n))
    packed = (0,) * n
    if version >= 228 and header2 > 0 and header2 + HEADER2 <= len(b):
        offset, = struct.unpack_from(">i", b, header2 + 48)
        if offset > 0:
            if offset + 4 * n > len(b):
                raise ValueError(f"{name}: the counter block of the embedded ROI's {n} points at byte {offset} "
                                 f"passes its {len(b)} bytes")
            packed = struct.unpack_from(f">{n}i", b, offset)
    return [(float(x), float(y), v & 0xff, v >> 8) for x, y, v in zip(xs, ys, packed)]


def _expand(urls: tuple[str, ...], io: IO) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching files, sorted by name; other urls
    pass through. Binding order is kept across urls."""
    out = [u for url in urls for u in io.expand(url)]
    if not out:
        raise ValueError("no urls")
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return out


def open_array(src: Source, io: IO) -> Array:
    ids, radius, no_roi = (src.params.get(k) for k in ("ids", "radius", "no_roi"))
    if ids is None:
        if radius is not None or no_roi is not None:
            raise ValueError("params.radius and params.no_roi are for the label form, which params.ids asks "
                             f"for (one of {IDS}); without params.ids the files' pixels are read")
        return _Images(io, _expand(src.urls, io))
    if ids not in IDS:
        raise ValueError(f"params.ids must be one of {IDS}, got {ids!r}")
    if radius is not None and (isinstance(radius, bool) or not isinstance(radius, int)
                               or not 0 <= radius <= MAX_RADIUS):
        raise ValueError(f"params.radius must be an integer from 0 to {MAX_RADIUS}, got {radius!r}")
    if no_roi is not None and no_roi not in NO_ROI:
        raise ValueError(f"params.no_roi must be one of {NO_ROI} when set, got {no_roi!r}")
    return _Points(io, _expand(src.urls, io), ids, radius or 0, no_roi is not None)
