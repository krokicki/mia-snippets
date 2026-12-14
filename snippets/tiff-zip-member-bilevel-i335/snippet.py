"""One TIFF (multi-page or single) from a zip member or a plain URL, read with tifffile. A 1-bit (bilevel) page
is returned by the colour of its pixels, not by its stored bits: True where the pixel is white (or black, with
`foreground: black`), as the page's PhotometricInterpretation defines white.

A bilevel TIFF states which stored bit is white: MINISWHITE (0, the fax and scanner convention, and what many
tools write for a mask) makes the stored 0 white, MINISBLACK (1) the stored 1. tifffile, and every snippet that
returns what it decodes, gives the stored bits, so a MINISWHITE mask whose objects are drawn white comes back
with its background nonzero. This snippet applies the photometric: the same picture gives the same mask whichever
of the two the file was saved with. Any other page (8 bits and more) is returned as stored.

Of a page stored in strips only the strips that hold the rows a read asks for are decoded."""
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zip-member-bilevel-i335"
AXIS = {"Z": "z", "Q": "z", "I": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}   # tifffile letter -> czyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
WHITE = {"MINISWHITE": 0, "MINISBLACK": 1}      # photometric -> the stored bit that is white
FOREGROUND = ("white", "black")
JPEG = (6, 7, 34892)     # compressions whose strips are not decoded from their own bytes alone (the page's tables)


class _Tiff:
    def __init__(self, tif: tifffile.TiffFile, access: str, foreground: str | None):
        self.tif, self.access = tif, access
        s = tif.series[0]
        key = s.keyframe
        page = tuple(key.shape)
        if tuple(s.shape[len(s.shape) - len(page):]) != page:
            raise ValueError(f"series shape {s.shape} does not end in its page shape {page}")
        self.dtype = np.dtype(s.dtype)
        self._outer = tuple(s.shape[:len(s.shape) - len(page)])   # dims that index pages
        self._ndim = len(s.shape)
        self._keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"]
        self.shape = tuple(s.shape[i] for i in self._keep)
        self.axes = "".join(AXIS.get(s.axes[i], "?") for i in self._keep)   # check_array checks letters and length
        if "?" in self.axes or len(set(self.axes)) != len(self.axes):
            raise ValueError(f"tifffile axes {s.axes!r} {tuple(s.shape)} do not map to czyx")
        self.voxel_size_nm = _voxel_size(tif, self.axes)

        photometric = getattr(key.photometric, "name", str(key.photometric))
        what = f"a {self.dtype.name} page ({key.bitspersample} bit per sample) with photometric {photometric}"
        bilevel = key.bitspersample == 1 and key.samplesperpixel == 1 and self.dtype == np.bool_
        if foreground is not None and foreground not in FOREGROUND:
            offers = (f"{what}: its stored {WHITE[photometric]} is white and its stored {1 - WHITE[photometric]} "
                      "is black" if bilevel and photometric in WHITE else what)
            raise ValueError(f"params.foreground {foreground!r} is not one of {', '.join(FOREGROUND)}; "
                             f"the file has {offers}")
        if not bilevel:
            if foreground is not None:
                raise ValueError(f"params.foreground is set, but the file has {what}, which is returned as "
                                 "stored: foreground chooses a colour of a 1-bit page only, leave it out")
            self._flip = False
        elif photometric not in WHITE:
            raise ValueError(f"the file has {what}: white and black are defined for a 1-bit page with "
                             f"photometric {' or '.join(WHITE)} only")
        else:       # True where the stored bit is the foreground colour's
            self._flip = WHITE[photometric] == (0 if (foreground or "white") == "white" else 1)

    def __del__(self):          # the harness never closes arrays; a staged file's handle goes with the array
        self.tif.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx: list[int | slice] = [0] * self._ndim                  # dropped size-1 axes are index 0
        for i, a in zip(self._keep, self.axes):
            idx[i] = region.get(a, slice(None))
        n = len(self._outer)
        keys = np.arange(int(np.prod(self._outer))).reshape(self._outer)[tuple(idx[:n])]
        pages = [self._page(int(k), tuple(idx[n:])) for k in np.ravel(keys)]
        out = np.stack(pages).reshape(np.shape(keys) + pages[0].shape)
        return ~out if self._flip else out

    def _page(self, k: int, sel: tuple[int | slice, ...]) -> np.ndarray:
        """`sel` of page k of the series as stored: from the strips that hold the rows `sel` covers when the page
        is stored in strips (`_strips`), else from the whole page as tifffile decodes it."""
        page = self.tif.series[0].pages[k]
        rps = None if page is None else _strips(page)
        if rps is None:
            return self.tif.asarray(key=k, series=0)[sel]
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
                raise OSError(f"page {k} strip {i}: {len(data)} of {page.databytecounts[i]} bytes read")
            segment, _, shape = key.decode(data, i)
            rows = min(rps, height - i * rps)
            if shape[1] != rows or segment is None:
                raise ValueError(f"page {k} strip {i} decodes to {shape[1]} rows, not its {rows}")
            parts.append(np.asarray(segment).reshape((rows,) + tuple(key.shape[1:])))
        block = np.concatenate(parts).astype(self.dtype, copy=False)    # a CCITT strip decodes to uint8 0/1
        return block[picked - first * rps][(slice(None),) * picked.ndim + sel[1:]]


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
    try:
        tif, access = tifffile.TiffFile(io.open(src.urls[0])), "plane"
    except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
        tif, access = tifffile.TiffFile(io.fetch(src.urls[0])), "file"
    return _Tiff(tif, access, src.params.get("foreground"))
