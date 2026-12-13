"""One image per file (PNG, JPEG or single-image TIFF, told apart by the file's first bytes), from zip members or
directory files chosen by glob (or listed one by one), stacked along z. A colour file's samples are exposed as
a `c` axis (`zcyx`), so no colour is lost; `samples: grey` instead returns one plane from a file whose samples
are identical copies (a class map or grey image saved as RGB) and raises when they differ.

As image-tiles-glob-krokicki-9, plus one quirk of an Olympus SIS (analySIS) TIFF: its OlympusINI tag may count
the three samples of its one RGB page as three bands, and tifffile then reports a series CYXS (3, Y, X, 3) for a
file that holds one YXS page. Such a file is read as that page.

Values are returned as the decoder gives them, e.g. the class ids of a mask PNG. Files are opened lazily:
`open_array` reads the first file only; `read` fetches the files it needs, one file per z plane.
"""
from io import BytesIO

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MODES = ("grey",)
INTEGERS = ("int8", "uint8", "int16", "uint16", "int32", "uint32", "int64", "uint64")
PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")


def _sis_bands_are_samples(tif: tifffile.TiffFile) -> bool:
    """An Olympus SIS file of one RGB page whose OlympusINI tag (`[Dimension] Band=3`) names the page's three
    samples as bands. tifffile puts the tag's dimensions in front of the page's, so its series is CYXS
    (3, Y, X, 3), three pages, where the file holds one. The page is the whole image."""
    if len(tif.series) != 1 or len(tif.pages) != 1:
        return False
    s, page = tif.series[0], tif.pages[0]
    return (s.kind == "sis" and page.axes == "YXS" and s.axes == "CYXS"
            and tuple(s.shape) == (page.shape[2],) + tuple(page.shape))


def _decode(data: bytes, url: str) -> np.ndarray:
    """The file's one image as (Y, X) or (Y, X, S), by its magic bytes (a zip member's name is not trusted)."""
    if data[:8] == PNG:
        # IHDR follows the signature: byte 24 is the bit depth, byte 25 the colour type (3 = palette)
        if len(data) < 26 or data[25] == 3 or data[24] < 8:
            raise ValueError(f"{url}: a palette or 1/2/4-bit PNG; the decoder would replace the stored indices "
                             "by palette colours or rescale them to 0..255, so this snippet does not read it")
        a = imagecodecs.png_decode(data)
    elif data[:3] == JPEG:
        a = imagecodecs.jpeg_decode(data)
    elif data[:4] in TIFF:
        with tifffile.TiffFile(BytesIO(data)) as tif:
            s, page = tif.series[0], tif.pages[0]
            if len(tif.series) == 1 and s.axes in ("YX", "YXS"):
                a = s.asarray()
            elif _sis_bands_are_samples(tif):
                a = page.asarray()
            else:
                raise ValueError(
                    f"{url}: a TIFF of {len(tif.pages)} page(s) and {len(tif.series)} series; tifffile reads "
                    f"series 0 ({s.kind}) as axes {s.axes!r} {tuple(s.shape)} and page 0 as {page.axes!r} "
                    f"{tuple(page.shape)}. This snippet reads a file that is one image: a single YX or YXS (RGB) "
                    "series, or the one YXS page of an Olympus SIS file whose band count repeats the page's "
                    "samples (series CYXS (S, Y, X, S)); see tiff-zip-member for stacks")
    else:
        raise ValueError(f"{url}: not a PNG, JPEG or TIFF file: header={data[:8]!r}")
    a = np.asarray(a)
    if a.ndim not in (2, 3):
        raise ValueError(f"{url}: decoded to shape {a.shape}, not (Y, X) or (Y, X, S)")
    return a


class _Tiles:
    def __init__(self, io: IO, urls: list[str], samples: str | None, dtype: np.dtype | None):
        self._io, self._urls, self._samples, self._dtype = io, urls, samples, dtype
        self._last: tuple[int, np.ndarray] | None = None    # the last file decoded: c planes are read one by one
        first = self._load(0)                               # (Y, X) or (C, Y, X); every file must match
        self._plane_shape, self.dtype = first.shape, np.dtype(first.dtype)
        self.axes = ("z" if len(urls) > 1 else "") + ("cyx" if first.ndim == 3 else "yx")
        self.shape = ((len(urls),) if len(urls) > 1 else ()) + first.shape
        self.access = "plane"           # one file per z plane: any region of it costs the whole file, read by
        self.voxel_size_nm = None       # range (stored member, plain url) or staged (deflated member)
        self._last = (0, first)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in self.axes if k != "z")
        if "z" not in self.axes:
            return self._plane(0)[idx]
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._urls))[sel])[idx]    # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._urls))[sel]]
        if not planes:
            return np.empty((0,) + np.empty(self._plane_shape, self.dtype)[idx].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """File k as (Y, X) or (C, Y, X), checked against file 0."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        a = self._load(k)
        if a.shape != self._plane_shape or a.dtype != self.dtype:
            hint = ""
            if a.shape == self._plane_shape and a.dtype.kind in "iu" and self.dtype.kind in "iu":
                hint = "; params.dtype reads integer files of different dtypes as one"
            raise ValueError(f"{self._urls[k]}: {a.dtype} {a.shape} differs from the first file's "
                             f"{self.dtype} {self._plane_shape} (c, y, x); all files of one array must agree"
                             + hint)
        self._last = (k, a)
        return a

    def _load(self, k: int) -> np.ndarray:
        url = self._urls[k]
        try:
            with self._io.open(url) as fh:
                data = fh.read()
        except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
            data = self._io.fetch(url).read_bytes()
        a = self._cast(_decode(data, url), url)
        if a.ndim == 2:
            return a
        if self._samples == "grey":
            if not np.array_equal(a, np.broadcast_to(a[:, :, :1], a.shape)):
                raise ValueError(f"{url}: samples differ, so this is not a grey image or class map stored as "
                                 "RGB; drop params.samples to read the samples as a c axis")
            return a[:, :, 0]
        return np.ascontiguousarray(np.moveaxis(a, 2, 0))

    def _cast(self, a: np.ndarray, url: str) -> np.ndarray:
        """`a` in params.dtype, every value kept: a file with a value outside that dtype raises."""
        want = self._dtype
        if want is None or a.dtype == want:
            return a
        if a.dtype.kind not in "iu":
            raise ValueError(f"{url}: the file's dtype is {a.dtype}; params.dtype converts integer files only")
        if not np.can_cast(a.dtype, want) and a.size:       # the file's dtype reaches beyond `want`: look
            lo, hi, info = int(a.min()), int(a.max()), np.iinfo(want)
            if lo < info.min or hi > info.max:
                raise ValueError(f"{url}: {a.dtype} values {lo}..{hi} do not fit params.dtype {want.name} "
                                 f"({info.min}..{info.max}); name a dtype that holds every file's values")
        return a.astype(want)


def _expand(urls: tuple[str, ...], io: IO) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching files, sorted by name; other urls
    pass through. Binding order is kept across urls."""
    out = [u for url in urls for u in io.expand(url)]
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return out


def open_array(src: Source, io: IO) -> Array:
    samples = src.params.get("samples")
    if samples is not None and samples not in MODES:
        raise ValueError(f"params.samples must be one of {MODES}, got {samples!r}")
    dtype = src.params.get("dtype")
    if dtype is not None and dtype not in INTEGERS:
        raise ValueError(f"params.dtype must be one of {INTEGERS}, got {dtype!r}")
    return _Tiles(io, _expand(src.urls, io), samples, None if dtype is None else np.dtype(dtype))
