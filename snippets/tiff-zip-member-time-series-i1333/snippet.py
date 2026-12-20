"""One TIFF time-lapse file, from a zip member or a plain URL, presented whole as one array with a t axis.

The file is one that states its own layout: an ImageJ hyperstack (frames, slices, channels in its ImageJ
header), a tifffile "shaped" file (`{"shape": [25, 60, 1080, 1080]}`), an OME-TIFF. The array has every frame
of it: axes t, c, z, y, x in that order, t always, c and z where the file has them. Axes that the file does not
name (a shaped description names none: tifffile calls them Q) or names wrongly are named by the binding (`axes`).

The order of the frames is the file's own index, never a name and never a sort: the pages of a series count its
axes in the order the file states them, the last one fastest (an ImageJ hyperstack's page is (t * slices + z) *
channels + c, a shaped file's the C order of its stated shape, an OME-TIFF's what its TiffData and DimensionOrder
say), as tifffile resolves it in `series`. Frame i of the array is index i on the axis that is t.

Opening reads the file's structure and no pixels. A read takes, of each page under its box, only the rows the box
covers when the page is stored raw, only the strips that hold them when it is compressed in strips, and no page
of another frame."""
from __future__ import annotations

import operator
import threading

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zip-member-time-series-i1333"
ORDER = "tczyx"                                                          # the order of the array's axes
STATED = {"T": "t", "Z": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}    # the tifffile letters that name an axis
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
JPEG = (6, 7, 33007, 34892)     # compressions whose strips are not decoded from their own bytes alone


def _span(key: int | slice, n: int, axis: str) -> tuple[int, int, slice]:
    """The indices lo..hi-1 that `key` needs of an axis of n, and `key` as a slice of those (an index as the
    slice of length 1 that holds it)."""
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
        raise IndexError(f"{axis} index {key} is out of range for an axis of {n}")
    return i, i + 1, slice(0, 1)


def _line(i: int, s: tifffile.TiffPageSeries) -> str:
    """One line on a series of the file, for an error that lists what the file holds."""
    return f"{i}: {s.kind or 'pages'} {s.name!r} axes {s.axes!r} {tuple(s.shape)} {s.dtype}"


class _Series:
    def __init__(self, tif: tifffile.TiffFile, ranged: bool, url: str, axes: str | None, series: int | None):
        self.tif, self._url = tif, url
        self._lock = threading.Lock()       # one page at a time: looking a page up moves the file's position
        every = tif.series
        listed = "; ".join(_line(i, s) for i, s in enumerate(every))
        if not every:
            raise ValueError(f"{url}: tifffile finds no image series in the file")
        if series is None:
            if len(every) > 1:
                raise ValueError(f"{url}: the file holds {len(every)} series; set params.series, the 0-based "
                                 f"index of the one to present (with a reason in the binding): {listed}")
            series = 0
        elif not 0 <= series < len(every):
            raise ValueError(f"{url}: params.series {series} is not a series of the file, which holds "
                             f"{len(every)} (series is 0..{len(every) - 1}): {listed}")
        s = self._s = every[series]
        key = s.keyframe
        shape = tuple(int(v) for v in s.shape)
        self._page_shape = tuple(int(v) for v in key.shape)
        n = len(shape) - len(self._page_shape)
        if n < 0 or not self._page_shape or shape[n:] != self._page_shape or len(s.axes) != len(shape):
            raise ValueError(f"{url}: series {_line(series, s)} does not end in the shape of its pages "
                             f"{self._page_shape}; {NAME} reads a series whose pages are its last axes")
        self._outer = shape[:n]                                         # the axes that count pages
        self._native = np.dtype(s.dtype).newbyteorder("=")              # as tifffile decodes a page
        self._disk = np.dtype(s.dtype).newbyteorder(tif.byteorder)      # as a page stored raw lies in the file
        self.dtype = self._native
        has = f"a {s.kind or 'plain'} TIFF series, tifffile axes {s.axes!r} {shape}, {self._native.name}"
        # tifffile presents a file that is cut short as the pages it finds; what the file states is checked
        images = (tif.imagej_metadata or {}).get("images") if tif.is_imagej and series == 0 else None
        pages = int(np.prod(self._outer, dtype=np.int64))
        if isinstance(images, int) and images > 1 and images != pages:
            raise ValueError(f"{url}: the ImageJ header states {images} images and the file gives {has}, of "
                             f"{pages} page(s): it is cut short, or the header is not this file's; {NAME} does "
                             "not present part of a series")
        described = tif.shaped_metadata if s.kind == "shaped" else None
        stated = described[series].get("shape") if described and series < len(described) else None
        if (isinstance(stated, (list, tuple)) and all(isinstance(v, int) for v in stated)
                and int(np.prod(stated, dtype=np.int64)) != int(np.prod(shape, dtype=np.int64))):
            raise ValueError(f"{url}: the shaped description states shape {list(stated)} and the file gives "
                             f"{has}: it is cut short, or the description is not this file's; {NAME} does not "
                             "present part of a series")

        # the axes: those of the series longer than 1 and its y and x, named by the file or by params.axes
        self._keep = [i for i, (a, length) in enumerate(zip(s.axes, shape)) if length > 1 or a in "YX"]
        lengths = [shape[i] for i in self._keep]
        offers = ", ".join(f"{s.axes[i]}={shape[i]}" for i in self._keep)
        takes = (f"one letter of 'tczyx' for each of the {len(lengths)} axes ({offers}), each once, in the "
                 "file's order, with a reason in the binding")
        if axes is None:
            axes = "".join(STATED.get(s.axes[i], "?") for i in self._keep)
            if "?" in axes or len(set(axes)) != len(axes):
                raise ValueError(f"{url}: the file is {has}: it does not name each of its axes once (tifffile "
                                 f"writes Q or I for an axis without a name), so params.axes is needed: {takes}. "
                                 "A shape of [25, 60, 1080, 1080] whose first number counts the frames and "
                                 "whose second the planes is 'tzyx'; which it is comes from the record")
        elif (not isinstance(axes, str) or not set(axes) <= set(ORDER) or len(set(axes)) != len(axes)
              or len(axes) != len(lengths) or not {"y", "x"} <= set(axes)):
            raise ValueError(f"{url}: params.axes {axes!r} does not fit the file, which is {has}: it takes "
                             f"{takes}, y and x among them")
        # a file without a time axis longer than 1 is a series of one frame: t of length 1, in front
        self._lead = "t" not in axes
        named = ("t" if self._lead else "") + axes
        size = dict(zip(named, ([1] if self._lead else []) + lengths))
        self.axes = "".join(a for a in ORDER if a in named)
        self.shape = tuple(size[a] for a in self.axes)
        self._named = named
        self._perm = [named.index(a) for a in self.axes]

        self._final = bool(key.is_final and not key.is_tiled)    # stored raw, row after row; byte order aside
        self._slab = int(np.prod(self._page_shape[1:], dtype=np.int64)) * self._disk.itemsize    # bytes of a row
        self._start: int | None = None      # where the first page begins when the file has one IFD for all pages
        if s.is_truncated:                  # an ImageJ stack over 4 GB: the pages follow each other without IFDs
            length = tif.filehandle.size
            start = s.dataoffset
            if start is None or not self._final or start + pages * self._page_shape[0] * self._slab > length:
                raise ValueError(f"{url}: {has}, stored behind one IFD, but not as {pages} pages stored raw one "
                                 f"after the other within the file's {length} bytes; {NAME} cannot find its pages")
            self._start = int(start)
        rows = _strips(key, key)
        by_rows = self._final or (rows is not None and rows < self._page_shape[0])
        self.access = "file" if not ranged else "chunk" if by_rows else "plane"
        self.voxel_size_nm = self._voxel_size(series, axes)

    def __del__(self) -> None:      # the harness never closes arrays; a staged file's handle goes with the array
        if hasattr(self, "tif"):
            self.tif.close()

    def _voxel_size(self, series: int, axes: str) -> dict[str, float] | None:
        """The length of a voxel along each axis of space, in nm, where the file states it: OME PhysicalSize*,
        or an ImageJ header's unit with spacing (z) and the X/YResolution tags. An axis that params.axes gives
        another meaning than the file does (the file's Z as t) has no entry."""
        tif, stated = self.tif, {}
        try:
            if tif.is_ome:
                image = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
                pixels = (image[series] if isinstance(image, list) else image)["Pixels"]
                for letter in "ZYX":
                    v, unit = pixels.get(f"PhysicalSize{letter}"), pixels.get(f"PhysicalSize{letter}Unit", "µm")
                    if isinstance(v, (int, float)) and not isinstance(v, bool) and unit in NM:
                        stated[letter] = float(v) * NM[unit]
            elif tif.is_imagej and (tif.imagej_metadata or {}).get("unit") in NM:
                meta = tif.imagej_metadata
                scale, tags = NM[meta["unit"]], self._s.keyframe.tags
                for letter, tag in (("Y", "YResolution"), ("X", "XResolution")):
                    num, den = tags[tag].value if tag in tags else (0, 0)
                    if num and den:
                        stated[letter] = den / num * scale
                spacing = meta.get("spacing")
                if isinstance(spacing, (int, float)) and not isinstance(spacing, bool):
                    stated["Z"] = float(spacing) * scale
        except (KeyError, IndexError, TypeError, ValueError, AttributeError):
            return None             # metadata that is not what its format says: no size is taken from it
        out = {}
        for i, axis in zip(self._keep, axes):
            size = stated.get(self._s.axes[i])
            if axis in "zyx" and STATED.get(self._s.axes[i]) == axis and size and 0 < size < float("inf"):
                out[axis] = size
        return {a: out[a] for a in "zyx" if a in out} or None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"{self._url}: region {sorted(region)} names axes the array ({self.axes}) does not "
                             "have")
        n = len(self._outer)
        spans: list[tuple[int, int, slice]] = [(0, 1, slice(0, 1))] * len(self._s.shape)    # a dropped axis: 0
        for i, axis in zip(self._keep, self._named[self._lead:]):
            spans[i] = _span(region.get(axis, slice(None)), int(self._s.shape[i]), axis)
        numbers = np.arange(int(np.prod(self._outer, dtype=np.int64))).reshape(self._outer)
        for i, (lo, hi, key) in enumerate(spans[:n]):       # the pages under the box, by their place in the series
            numbers = np.take(numbers, np.arange(lo, hi)[key], axis=i)
        lo, hi, first = spans[n]                            # of a page: the rows the box covers, the rest whole
        inner = (first, *(_within(*span) for span in spans[n + 1:]))
        cut = np.broadcast_to(np.empty((), bool), (hi - lo,) + self._page_shape[1:])[inner].shape
        out = np.empty((numbers.size,) + cut, self.dtype)
        for j, k in enumerate(np.ravel(numbers)):
            out[j] = self._rows(int(k), lo, hi)[inner]
        out = out.reshape(numbers.shape + cut)
        # the axes the series has and the array does not (length 1) go, a t of length 1 comes in front, the
        # rest is put in the array's order, and an axis asked for by index is dropped
        out = out.reshape([out.shape[i] for i in self._keep])
        if self._lead:
            _span(region.get("t", slice(None)), 1, "t")                        # an index other than 0 raises
            out = out[None][region["t"] if isinstance(region.get("t"), slice) else slice(None)]
        out = out.transpose(self._perm)
        return out[tuple(slice(None) if isinstance(region.get(a, slice(None)), slice) else 0 for a in self.axes)]

    def _rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of page k of the series along the page's first axis, whole in the others, in the
        native byte order: the rows' own bytes when the page is stored raw as one run, else decoded from the
        strips that hold them, else cut from the whole page as tifffile decodes it."""
        if hi <= lo:
            return np.empty((0,) + self._page_shape[1:], self._native)
        at = f"{self._url}: page {k} of the series"
        with self._lock:
            fh = self.tif.filehandle
            page = None if self._start is not None else self._page(k, at)
            start = self._start + k * self._page_shape[0] * self._slab if page is None else self._run(page)
            if start is not None:
                count = (hi - lo) * self._slab
                fh.seek(start + lo * self._slab)
                data = fh.read(count)
                if len(data) != count:
                    raise OSError(f"{at} ends after {len(data)} of the {count} bytes of rows {lo}..{hi - 1}")
                return np.frombuffer(data, self._disk).reshape((hi - lo,) + self._page_shape[1:])
            rps = _strips(page, self._s.keyframe)
            if rps is None:
                whole = np.asarray(page.asarray())
                if whole.shape != self._page_shape:
                    raise ValueError(f"{at} decodes to {whole.shape}, not the {self._page_shape} of the series")
                return whole[lo:hi]
            key = page.keyframe
            height, parts = self._page_shape[0], []
            for i in range(lo // rps, (hi - 1) // rps + 1):
                fh.seek(page.dataoffsets[i])
                data = fh.read(page.databytecounts[i])
                if len(data) != page.databytecounts[i]:
                    raise OSError(f"{at}, strip {i}: {len(data)} of {page.databytecounts[i]} bytes read")
                segment, _, shape = key.decode(data, i)
                rows = min(rps, height - i * rps)
                if segment is None or shape[1] != rows:
                    raise ValueError(f"{at}, strip {i} decodes to {shape[1]} rows, not its {rows}")
                parts.append(np.asarray(segment).reshape((rows,) + self._page_shape[1:]))
            first = lo // rps * rps
            return np.concatenate(parts)[lo - first:hi - first]

    def _page(self, k: int, at: str) -> tifffile.TiffPage | tifffile.TiffFrame:
        """Page k of the series, which must be a page of this file with the series' size and type."""
        try:
            page = self._s.pages[k]
        except IndexError:
            page = None
        if page is None:
            raise ValueError(f"{at}: the file has no such page: it states {self._s.axes!r} "
                             f"{tuple(self._s.shape)} and holds fewer pages, or names none for this plane")
        if page.parent is not self.tif:
            raise ValueError(f"{at} is in another file ({page.parent.filename!r}): a series in several files, "
                             f"which {NAME}, a reader of one file, does not join")
        if tuple(page.shape) != self._page_shape or page.dtype != self._s.dtype:
            raise ValueError(f"{at} is {tuple(page.shape)} {page.dtype}, not the {self._page_shape} "
                             f"{self._native.name} of the series")
        return page

    def _run(self, page: tifffile.TiffPage | tifffile.TiffFrame) -> int | None:
        """Where the page's pixels begin in the file when they lie there as one run stored raw, rows of the
        page's first axis one after the other; else None. Byte order aside."""
        if not self._final:
            return None
        offsets, counts = page.dataoffsets, page.databytecounts       # this page's own, not its keyframe's
        if not offsets or len(offsets) != len(counts) or sum(counts) != self._page_shape[0] * self._slab:
            return None
        if any(offsets[i] + counts[i] != offsets[i + 1] for i in range(len(offsets) - 1)):
            return None
        return int(offsets[0])


def _within(lo: int, hi: int, key: slice) -> slice:
    """`key`, a slice of the indices lo..hi-1, as a slice of the whole axis."""
    idx = range(lo, hi)[key]
    return slice(idx.start, idx.stop if idx.stop >= 0 else None, idx.step)


def _strips(page: tifffile.TiffPage | tifffile.TiffFrame, key: tifffile.TiffPage) -> int | None:
    """Rows per strip of a page whose strips can be decoded one by one, each a run of whole rows: not tiled, one
    plane, samples of a pixel together, every strip present, and no JPEG (its strips need the page's tables). None
    for any other page, which is decoded whole."""
    if key.is_tiled or key.dtype is None or key.imagedepth != 1 or key.compression in JPEG:
        return None
    if key.samplesperpixel != 1 and key.planarconfig != 1:
        return None
    if key.shape[0] != key.imagelength or len(key.shape) != (2 if key.samplesperpixel == 1 else 3):
        return None
    rps = min(int(key.rowsperstrip), key.imagelength)
    offsets, counts = page.dataoffsets, page.databytecounts
    if rps < 1 or len(offsets) != len(counts) or len(offsets) != -(-key.imagelength // rps):
        return None
    if not all(offsets) or not all(counts):
        return None
    return rps


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, the whole series of one TIFF, got {len(src.urls)} urls; each "
                         "file is its own array, and a series in several files is another reader's")
    url = src.urls[0]
    series = src.params.get("series")
    if series is not None and (isinstance(series, bool) or not isinstance(series, int)):
        raise ValueError(f"{url}: params.series must be an integer (0-based), got {series!r}")
    try:
        tif, ranged = tifffile.TiffFile(io.open(url)), True
    except NeedsFetch:      # a deflated zip member, or a server without Range: the file cannot be read in part
        tif, ranged = tifffile.TiffFile(io.fetch(url)), False
    return _Series(tif, ranged, url, src.params.get("axes"), series)
