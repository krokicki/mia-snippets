"""One floating point TIFF (single page or multi-page) from a plain URL or a zip member, presented as a binary
mask: uint8, 1 where the stored value is at least `threshold` and 0 elsewhere.

For a probability map, the output of a segmentation network saved as float32 between 0 and 1, whose mask is the
cutoff its authors state. A label array has to be of an integer type, and a probability is not a whole number,
so no type conversion reads it: the cutoff is what turns it into a label, and it is the binding's to state.

Every value a read takes from the file is checked to lie in 0..1 before it is compared; NaN, an infinity or a
value outside that range raises. Of an uncompressed page only the bytes of the rows a read covers are read; of a
compressed page stored in strips, the strips that hold those rows."""
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zip-member-threshold-i982"
AS_STORED = "tiff-zip-member-dtype-i351"     # the snippet that returns a TIFF's values as they are stored
AXIS = {"Z": "z", "Q": "z", "I": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}   # tifffile letter -> czyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
JPEG = (6, 7, 34892)     # compressions whose strips are not decoded from their own bytes alone (the page's tables)
CHOOSE = ("a number t with 0 < t < 1: the array is 1 where the stored value is >= t and 0 elsewhere. It is the "
          "cutoff the dataset's authors give for this map (paper or README), not a default")


class _Mask:
    dtype = np.dtype("uint8")

    def __init__(self, tif: tifffile.TiffFile, access: str, url: str, params: dict):
        self.tif, self.access, self._url = tif, access, url
        s = tif.series[0]
        page = tuple(s.keyframe.shape)
        if tuple(s.shape[len(s.shape) - len(page):]) != page:
            raise ValueError(f"{url}: series shape {s.shape} does not end in its page shape {page}")
        self._stored = np.dtype(s.dtype)
        self._outer = tuple(s.shape[:len(s.shape) - len(page)])   # dims that index pages
        self._page_shape = page
        self._ndim = len(s.shape)
        self._keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"]
        self.shape = tuple(s.shape[i] for i in self._keep)
        self.axes = "".join(AXIS.get(s.axes[i], "?") for i in self._keep)   # check_array checks letters and length
        has = f"tifffile axes {s.axes!r} {tuple(s.shape)}, {self._stored.name}"
        if "?" in self.axes or len(set(self.axes)) != len(self.axes):
            raise ValueError(f"{url}: {has}: the axes do not map to czyx (Z/Q/I -> z, C/S -> c, Y, X) and this "
                             "snippet has no axes override")
        if s.is_truncated and int(np.prod(self._outer)) > 1:
            raise ValueError(f"{url}: {has}, stored behind one IFD (an ImageJ stack over 4 GB); this snippet "
                             "reads a page per plane")
        if self._stored.kind != "f":
            raise ValueError(f"{url}: the file has {has}, which is not floating point. params.threshold is a "
                             f"cutoff between 0 and 1 for a floating point probability map; {AS_STORED} returns "
                             "an integer TIFF as stored, or in another unsigned integer type")
        if "threshold" not in params or params["threshold"] is None:
            raise ValueError(f"{url}: params.threshold is needed, {CHOOSE}. The file has {has}; the array will "
                             f"be {self.axes} {self.shape} uint8")
        t = params["threshold"]
        if isinstance(t, bool) or not isinstance(t, (int, float)) or not 0 < t < 1:   # a NaN fails 0 < t too
            raise ValueError(f"{url}: params.threshold {t!r} is not {CHOOSE}. The file has {has}")
        self._t = float(t)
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
        if not pages:           # an empty range of pages: nothing is read
            one = np.empty(self._page_shape, self.dtype)[tuple(idx[n:])]
            return np.empty(np.shape(keys) + one.shape, self.dtype)
        return np.stack(pages).reshape(np.shape(keys) + pages[0].shape)

    def _page(self, k: int, sel: tuple[int | slice, ...]) -> np.ndarray:
        """`sel` of page k of the series as a mask. Where the page is stored in strips (`_strips`) only the rows
        from the first to the last that `sel` asks for are taken from the file; any other page is decoded whole
        by tifffile. What was taken is checked and thresholded (`_mask`) before it is cut to `sel`."""
        page = self.tif.series[0].pages[k]
        rps = None if page is None else _strips(page)
        if rps is None:
            return self._mask(self.tif.asarray(key=k, series=0), k, "")[sel]
        key = page.keyframe
        height, tail = key.shape[0], tuple(key.shape[1:])
        picked = np.arange(height)[sel[0]]          # the page rows asked for, in the order asked; an int, one row
        if picked.size == 0:
            return np.empty((0,) + tail, self.dtype)[(slice(None),) + sel[1:]]
        top, bottom = int(picked.min()), int(picked.max())
        row = int(np.prod(tail, dtype=np.int64)) * self._stored.itemsize       # bytes of one stored row
        plain = key.compression == 1 and key.predictor == 1 and key.fillorder == 1 \
            and key.bitspersample == 8 * self._stored.itemsize
        parts = []
        for i in range(top // rps, bottom // rps + 1):
            start, rows = i * rps, min(rps, height - i * rps)       # the strip's first row and its row count
            a, b = max(top, start) - start, min(bottom, start + rows - 1) - start + 1   # its rows wanted
            if plain and page.databytecounts[i] == rows * row:      # stored rows are byte ranges of the strip
                data = self._bytes(page.dataoffsets[i] + a * row, (b - a) * row, k, i)
                part = np.frombuffer(data, self._stored.newbyteorder(self.tif.byteorder))
                parts.append(part.reshape((b - a,) + tail))
                continue
            data = self._bytes(page.dataoffsets[i], page.databytecounts[i], k, i)
            segment, _, shape = key.decode(data, i)
            if segment is None or shape[1] != rows:
                raise ValueError(f"{self._url}: page {k} strip {i} decodes to {shape[1]} rows, not its {rows}")
            parts.append(np.asarray(segment).reshape((rows,) + tail)[a:b])
        block = self._mask(np.concatenate(parts), k, f" rows {top} to {bottom}")
        return block[picked - top][(slice(None),) * picked.ndim + sel[1:]]

    def _bytes(self, offset: int, count: int, k: int, i: int) -> bytes:
        fh = self.tif.filehandle
        with fh.lock:
            fh.seek(offset)
            data = fh.read(count)
        if len(data) != count:
            raise OSError(f"{self._url}: page {k} strip {i}: {len(data)} of {count} bytes read at {offset}")
        return data

    def _mask(self, a: np.ndarray, k: int, where: str) -> np.ndarray:
        """uint8, 1 where the stored value `a` (of page k) is >= the threshold, else 0. Raises ValueError unless
        every value of `a` lies in 0..1; a NaN or an infinity does not."""
        with np.errstate(invalid="ignore"):
            good = (a >= 0) & (a <= 1)
        if not good.all():
            nan, inf = int(np.count_nonzero(np.isnan(a))), int(np.count_nonzero(np.isinf(a)))
            finite = a[np.isfinite(a)]
            low, high = int(np.count_nonzero(finite < 0)), int(np.count_nonzero(finite > 1))
            said = [f"{nan} NaN" if nan else "", f"{inf} infinite" if inf else "",
                    f"{low} below 0 (lowest {finite.min().item()})" if low else "",
                    f"{high} above 1 (highest {finite.max().item()})" if high else ""]
            raise ValueError(f"{self._url}: page {k}{where}: of {a.size} {a.dtype.name} values, "
                             f"{', '.join(x for x in said if x)}. params.threshold reads a probability map, "
                             "every value of which lies in 0..1, and refuses these: no cutoff says what they "
                             f"are. {AS_STORED} returns the file as stored")
        return (a.astype(np.float64) >= self._t).astype(np.uint8)      # exact: both numbers as float64


def _strips(page: tifffile.TiffPage | tifffile.TiffFrame) -> int | None:
    """Rows per strip of a page whose strips can be read one by one, each a run of whole rows: not tiled, one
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
    return _Mask(tif, access, url, src.params)
