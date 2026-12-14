"""One TIFF (single page or multi-page) from a zip member or a plain URL, read with tifffile. With `dtype` the
values are returned as unsigned integers of that type, checked to be the numbers the file holds; without it the
array is the file's, as stored.

A label that a tool wrote as floating point (a 0.0/255.0 float32 mask, float label ids) holds whole numbers, but
a label array has to be of an integer type. `dtype: uint8 | uint16 | uint32` returns the same numbers in that
type and keeps the file's own axes: a single-page file is `yx`, with no axis added. Every value a read decodes
is compared with its converted value; one that is not whole, is negative, NaN or infinite, or does not fit the
type raises, with the range the values have and the type that would hold them. No value is rounded, clipped or
wrapped.

Of a page stored in strips only the strips that hold the rows a read asks for are decoded."""
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zip-member-dtype-i351"
AXIS = {"Z": "z", "Q": "z", "I": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}   # tifffile letter -> czyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
DTYPES = ("uint8", "uint16", "uint32")      # what params.dtype may name, smallest first
JPEG = (6, 7, 34892)     # compressions whose strips are not decoded from their own bytes alone (the page's tables)


class _Tiff:
    def __init__(self, tif: tifffile.TiffFile, access: str, url: str, dtype: str | None):
        self.tif, self.access, self._url = tif, access, url
        s = tif.series[0]
        page = tuple(s.keyframe.shape)
        if tuple(s.shape[len(s.shape) - len(page):]) != page:
            raise ValueError(f"{url}: series shape {s.shape} does not end in its page shape {page}")
        self._stored = np.dtype(s.dtype)
        self._outer = tuple(s.shape[:len(s.shape) - len(page)])   # dims that index pages
        self._ndim = len(s.shape)
        self._keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"]
        self.shape = tuple(s.shape[i] for i in self._keep)
        self.axes = "".join(AXIS.get(s.axes[i], "?") for i in self._keep)   # check_array checks letters and length
        has = f"tifffile axes {s.axes!r} {tuple(s.shape)}, {self._stored.name}"
        if "?" in self.axes or len(set(self.axes)) != len(self.axes):
            raise ValueError(f"{url}: {has}: the axes do not map to czyx (Z/Q/I -> z, C/S -> c, Y, X). This "
                             "snippet has no axes override; tiff-zip-member-4 has one (params.axes)")
        if s.is_truncated and int(np.prod(self._outer)) > 1:
            raise ValueError(f"{url}: {has}, stored behind one IFD (an ImageJ stack over 4 GB); this snippet "
                             "reads a page per plane, tiff-zip-member-4 reads such a stack")
        if dtype is not None and (not isinstance(dtype, str) or dtype not in DTYPES):
            raise ValueError(f"params.dtype {dtype!r} is not one of {', '.join(DTYPES)}; the file has {has}. "
                             "Leave params.dtype out to get the values as stored")
        if dtype is not None and self._stored.kind not in "buif":
            raise ValueError(f"params.dtype {dtype} is set, but the file has {has}, which are not real numbers; "
                             "leave params.dtype out to get the values as stored")
        self.dtype = self._stored if dtype is None else np.dtype(dtype)
        self.voxel_size_nm = _voxel_size(tif, self.axes)

    def __del__(self):          # the harness never closes arrays; a staged file's handle goes with the array
        self.tif.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx: list[int | slice] = [0] * self._ndim                  # dropped size-1 axes are index 0
        for i, a in zip(self._keep, self.axes):
            idx[i] = region.get(a, slice(None))
        n = len(self._outer)
        keys = np.arange(int(np.prod(self._outer))).reshape(self._outer)[tuple(idx[:n])]
        pages = [self._page(int(k), tuple(idx[n:])) for k in np.ravel(keys)]
        return np.stack(pages).reshape(np.shape(keys) + pages[0].shape)

    def _page(self, k: int, sel: tuple[int | slice, ...]) -> np.ndarray:
        """`sel` of page k of the series, in the array's dtype: from the strips that hold the rows `sel` covers
        when the page is stored in strips (`_strips`), else from the whole page as tifffile decodes it. What was
        decoded is checked (`_same`) before it is cut to `sel`."""
        page = self.tif.series[0].pages[k]
        rps = None if page is None else _strips(page)
        if rps is None:
            return self._same(self.tif.asarray(key=k, series=0), k)[sel]
        key = page.keyframe
        height = key.shape[0]
        picked = np.arange(height)[sel[0]]          # the page rows asked for, in the order asked; an int, one row
        if picked.size == 0:
            return np.empty((0,) + tuple(key.shape[1:]), self.dtype)[(slice(None),) + sel[1:]]
        first, last = int(picked.min()) // rps, int(picked.max()) // rps
        fh, parts = self.tif.filehandle, []
        for i in range(first, last + 1):
            with fh.lock:
                fh.seek(page.dataoffsets[i])
                data = fh.read(page.databytecounts[i])
            if len(data) != page.databytecounts[i]:
                raise OSError(f"{self._url}: page {k} strip {i}: {len(data)} of {page.databytecounts[i]} bytes read")
            segment, _, shape = key.decode(data, i)
            rows = min(rps, height - i * rps)
            if shape[1] != rows or segment is None:
                raise ValueError(f"{self._url}: page {k} strip {i} decodes to {shape[1]} rows, not its {rows}")
            parts.append(np.asarray(segment).reshape((rows,) + tuple(key.shape[1:])))
        block = np.concatenate(parts).astype(self._stored, copy=False)      # native byte order, as asarray gives
        block = self._same(block, k)
        return block[picked - first * rps][(slice(None),) * picked.ndim + sel[1:]]

    def _same(self, a: np.ndarray, k: int) -> np.ndarray:
        """`a`, values of page k as stored, in the array's dtype. Raises ValueError unless every value is the same
        number after the conversion: whole, not negative, finite and within the type."""
        if a.dtype == self.dtype:
            return a
        with np.errstate(invalid="ignore", over="ignore"):      # a NaN or a number outside the type: caught below
            out = a.astype(self.dtype)
        if np.array_equal(out, a):
            return out
        finite = a[np.isfinite(a)]
        whole = finite.size == a.size and bool(np.all(finite == np.trunc(finite)))
        lo, hi = (finite.min().item(), finite.max().item()) if finite.size else (0, 0)   # Python numbers: exact
        has = f"{a.dtype.name} values from {lo} to {hi}" if finite.size else f"{a.dtype.name} values"
        if finite.size != a.size:
            has += f", {a.size - finite.size} of {a.size} NaN or infinite"
        elif not whole:
            has += f", {int(np.count_nonzero(finite != np.trunc(finite)))} of {a.size} not whole numbers"
        fits = [d for d in DTYPES if whole and finite.size and lo >= 0 and hi <= np.iinfo(d).max]
        advice = (f"the smallest of {', '.join(DTYPES)} that holds them is {fits[0]}" if fits else
                  f"none of {', '.join(DTYPES)} holds them; leave params.dtype out to get them as stored")
        raise ValueError(f"{self._url}: page {k} has {has}, which params.dtype {self.dtype.name} would change; "
                         f"{advice}")


def _strips(page: tifffile.TiffPage | tifffile.TiffFrame) -> int | None:
    """Rows per strip of a page whose strips can be decoded one by one, each a run of whole rows: not tiled, one
    plane, samples of a pixel together, every strip present, and no JPEG (its strips need the page's tables). None
    for any other page, which is decoded whole."""
    key = page.keyframe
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


def _voxel_size(tif: tifffile.TiffFile, axes: str) -> dict[str, float] | None:
    """From OME PhysicalSize* or ImageJ unit/spacing + X/YResolution; None when the file doesn't say."""
    out = {}
    if tif.is_ome:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        for a in "zyx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if a in axes and v and unit in NM:
                out[a] = float(v) * NM[unit]
    elif tif.is_imagej and tif.imagej_metadata.get("unit") in NM:
        scale, tags = NM[tif.imagej_metadata["unit"]], tif.pages[0].tags
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = tags[tag].value if tag in tags else (0, 0)
            if num:
                out[a] = den / num * scale
        if "z" in axes and tif.imagej_metadata.get("spacing"):
            out["z"] = float(tif.imagej_metadata["spacing"]) * scale
    return out or None


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, got {len(src.urls)} urls")
    url = src.urls[0]
    try:
        tif, access = tifffile.TiffFile(io.open(url)), "plane"
    except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
        tif, access = tifffile.TiffFile(io.fetch(url)), "file"
    return _Tiff(tif, access, url, src.params.get("dtype"))
