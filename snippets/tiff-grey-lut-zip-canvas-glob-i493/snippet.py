"""Grey single-plane TIFFs of differing height and width, chosen by glob from the members of a zip, one image per
z plane, where the files are not of one kind: 8-bit grey, 16-bit grey, and 8-bit palette files whose colormap is a
grey display LUT.

ImageJ writes an 8-bit image whose LUT is not the plain grey ramp as a palette TIFF (PhotometricInterpretation 3).
When every entry of that colormap is grey (red = green = blue) and the entries never fall as the index rises, the
colormap only says how bright each intensity is shown: the stored indices are the intensities, and they are what
this snippet returns. The colormap is never applied. A palette whose entries are colours, or whose grey falls
somewhere, is refused with a description of the colormap: its indices may be anything.

An array has one shape, so every plane is a canvas (height, width): an image's pixels sit unchanged in the centre
of its plane and the rest of the plane is 0. Nothing is cropped or resampled, and no value is rescaled: an 8-bit
file in a uint16 array keeps its values 0..255.

Each url names one zip; `params.glob` picks the images inside it, and a key taken from each member's name
(`params.key`) orders the planes. Without `params.canvas` the snippet reads every image's header at open and takes
the largest height and the largest width, and the dtype that holds every file. That reads every matched member, so
a zip whose matched members are half of it or more is then taken whole (`io.fetch`). No pixel is decoded at open.
"""
import re
import struct
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile, ZipInfo

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")     # classic and BigTIFF, either byte order
MINISBLACK, PALETTE = 1, 3                                  # TIFF PhotometricInterpretation
DTYPES = ("uint8", "uint16")                                # of an array, and of the files it reads
OFFER_MAX = 40              # folders listed in an error
Key = tuple[str, ...]


def _lut(colormap: np.ndarray | None) -> tuple[bool, str]:
    """Whether a palette's colormap is a grey display LUT over intensities, and what the colormap is, in words.
    It is one when every entry is grey (red = green = blue), no entry is darker than the one before it and the
    last is brighter than the first. The entries are 16-bit."""
    if colormap is None:
        return False, "no colormap"
    cm = np.asarray(colormap).astype(np.int64)
    if cm.ndim != 2 or cm.shape[0] != 3 or cm.shape[1] < 2:
        return False, f"a colormap of shape {cm.shape}"
    n = cm.shape[1]
    said = f"{n} entries of 16 bits, the first (r, g, b) {[tuple(int(v) for v in cm[:, i]) for i in range(min(3, n))]}"
    coloured = np.flatnonzero((cm[0] != cm[1]) | (cm[1] != cm[2]))
    if len(coloured):
        i = int(coloured[0])
        return False, (f"{said}; {len(coloured)} entries are colours (red, green and blue differ), the first entry "
                       f"{i} = {tuple(int(v) for v in cm[:, i])}")
    grey = cm[0]
    falls = np.flatnonzero(np.diff(grey) < 0)
    if len(falls):
        i = int(falls[0])
        if bool((np.diff(grey) <= 0).all()):
            how = "an inverting LUT: the grey falls as the index rises, so index 0 is shown brightest"
        else:
            how = f"the grey falls at {len(falls)} places as the index rises"
        return False, (f"{said}; every entry is grey, but {how} (entry {i} = {int(grey[i])}, entry {i + 1} = "
                       f"{int(grey[i + 1])})")
    if grey[-1] == grey[0]:
        return False, f"{said}; every entry is the same grey {int(grey[0])}"
    ramp = bool(((grey >> 8) == np.arange(n)).all()) if n == 256 else False
    return True, (f"{n} grey entries (red = green = blue, of 16 bits) that never fall, from {int(grey[0])} at index 0 "
                  f"to {int(grey[-1])} at index {n - 1}, {len(np.unique(grey))} distinct levels"
                  + (", the plain ramp (entry i = grey level i)" if ramp else ""))


class _Zip:
    """One zip: its directory through `zipfile`, and the file it is read from (range reads, or a staged file)."""

    def __init__(self, url: str, io: IO):
        self.url = url
        try:
            self._fh: BinaryIO = io.open(url)   # a plain URL or a stored member of an outer zip: read by range
            self.zf = ZipFile(self._fh)
        except NeedsFetch:                      # a deflated member of an outer zip, a server without Range
            self._fh = open(io.fetch(url), "rb")
            self.zf = ZipFile(self._fh)
        self.size = self._fh.seek(0, 2)         # of the zip, in bytes

    def whole(self, io: IO) -> None:
        """Take the zip whole: one download in large pieces, staged once and kept for the jobs that follow, where
        range reads are a request for every member."""
        self._fh = open(io.fetch(self.url), "rb")
        self.zf = ZipFile(self._fh)


class _File:
    """One image: its zip, its member and the name errors call it by."""

    def __init__(self, z: _Zip, info: ZipInfo):
        self.zip, self.info = z, info
        self.name = f"{z.url}::{info.filename}"
        self.lut: str | None = None     # a palette file's colormap in words, once its header has been read

    def _tiff(self) -> tifffile.TiffFile:
        """The member as a TIFF. `zipfile` inflates the member and checks its CRC; a TIFF's tags may follow its
        pixels, so the member is read whole for its header too."""
        data = self.zip.zf.read(self.info)      # raises for an encrypted member
        if data[:4] not in TIFF:
            raise ValueError(f"{self.name} is not a TIFF: its first bytes are {data[:8]!r}; params.glob must match "
                             "the images only")
        try:
            return tifffile.TiffFile(BytesIO(data))
        except (tifffile.TiffFileError, struct.error) as e:     # struct.error: cut short inside its header
            raise ValueError(f"{self.name} starts like a TIFF but cannot be read as one: {e}") from e

    def _check(self, tif: tifffile.TiffFile) -> tuple[int, int, np.dtype]:
        """(height, width, dtype) of a TIFF this snippet reads: one plane of 8 or 16 unsigned bits whose samples
        are grey values, or indices under a grey display LUT. Any other TIFF raises and says what the file holds."""
        if not len(tif.pages) or not len(tif.series):       # a file cut short after its header
            raise ValueError(f"{self.name} starts like a TIFF but holds no image")
        page, series = tif.pages[0], tif.series[0]
        axes = "".join(a for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX")
        if len(tif.pages) != 1 or len(tif.series) != 1 or axes != "YX":
            raise ValueError(f"{self.name}: a TIFF of {len(tif.pages)} pages in {len(tif.series)} series, the first "
                             f"with axes {series.axes!r} {tuple(series.shape)}; this snippet reads one plane of one "
                             "sample per pixel (YX) per file")
        dtype, photometric = np.dtype(series.dtype), int(page.photometric)
        if dtype.name not in DTYPES or photometric not in (MINISBLACK, PALETTE):
            raise ValueError(f"{self.name}: a TIFF of {dtype.name} samples, photometric {page.photometric!r}; this "
                             "snippet reads samples of 8 or 16 unsigned bits that are grey values (photometric "
                             "MINISBLACK) or indices under a grey display LUT (PALETTE); no inverted grey "
                             "(MINISWHITE), no colour")
        if photometric == PALETTE:
            ok, said = _lut(page.colormap)
            if not ok:
                raise ValueError(f"{self.name}: a palette TIFF whose colormap is not a grey display LUT over "
                                 f"intensities; colormap: {said}. A palette file is read only when every entry of "
                                 "its colormap is grey and the grey never falls as the index rises (the last entry "
                                 "brighter than the first): its stored indices are then the intensities. This "
                                 "snippet applies no colormap and does not guess what other indices mean")
            self.lut = said
        # a ColorMap beside MINISBLACK is ImageJ's display LUT: the samples are intensities, and it is not applied
        sizes = dict(zip(series.axes, series.shape))
        return int(sizes["Y"]), int(sizes["X"]), dtype

    def header(self) -> tuple[int, int, np.dtype]:
        """(height, width, dtype) from the file's header; a file this snippet does not read raises."""
        with self._tiff() as tif:
            return self._check(tif)

    def pixels(self) -> np.ndarray:
        """The image decoded whole, (height, width), uint8 or uint16: grey values, or a palette file's indices."""
        with self._tiff() as tif:
            h, w, dtype = self._check(tif)
            img = np.asarray(tif.asarray(series=0))     # tifffile applies no colormap: a palette's stored indices
        if img.size != h * w or img.dtype != dtype:
            raise ValueError(f"{self.name}: decoded as {img.dtype} {img.shape}, not the {dtype} ({h}, {w}) of its "
                             "header")
        return img.reshape(h, w)


class _Canvas:
    axes = "zyx"                # z is there for one image too
    access = "plane"            # one file per z plane: any y/x region costs inflating and decoding that image
    voxel_size_nm = None        # the files of one array need not share a pixel size, and a plane has one grid

    def __init__(self, files: list[_File], canvas: tuple[int, int], dtype: np.dtype, measured: bool):
        self._files = files                             # one per z plane
        self._canvas, self._measured = canvas, measured
        self.shape = (len(files), *canvas)
        self.dtype = dtype
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built

    @property
    def colormaps(self) -> dict[str, list[str]]:
        """The colormaps of the palette files whose headers were read so far (all of them when the canvas was
        measured), in words, each with the files that carry it."""
        found: dict[str, list[str]] = {}
        for file in self._files:
            if file.lut is not None:
                found.setdefault(file.lut, []).append(file.name)
        return found

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx].copy()  # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self._canvas, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k: image k, decoded whole, in the centre of a canvas of zeros."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        file = self._files[k]
        img = file.pixels()
        both = "leave params.canvas and params.dtype out and the snippet measures both itself"
        if img.dtype.itemsize > self.dtype.itemsize:
            hint = "the file changed since open" if self._measured else f"give params.dtype uint16, or {both}"
            raise ValueError(f"{file.name}: the image has {img.dtype} samples, which the array's {self.dtype} does "
                             f"not hold; {hint}")
        (h, w), (H, W) = img.shape, self._canvas
        if h > H or w > W:
            hint = ("the file changed since open" if self._measured else
                    f"nothing is cropped, so give a canvas that holds the largest image, or {both}")
            raise ValueError(f"{file.name}: the image is {h}x{w} (height x width), larger than the canvas {H}x{W}; "
                             f"{hint}")
        y, x = (H - h) // 2, (W - w) // 2
        plane = np.zeros(self._canvas, self.dtype)
        plane[y:y + h, x:x + w] = img           # an 8-bit file's values, unchanged, in the array's dtype
        self._last = (k, plane)
        return plane


def _natural(key: Key) -> list[list[tuple[int, int | str]]]:
    """Sort key under which digit runs compare as numbers (image 9 before image 10), and before any other text."""
    return [[(0, int(t)) if t.isdigit() else (1, t) for t in re.split(r"(\d+)", part) if t] for part in key]


def _offer(infos: list[ZipInfo]) -> str:
    """What a zip holds, as file counts by folder and extension: an error's reader chooses a glob from it."""
    counts: dict[str, dict[str, int]] = {}
    for info in infos:
        folder, _, base = info.filename.rpartition("/")
        ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
        by_ext = counts.setdefault(folder + "/" if folder else "(top level)", {})
        by_ext[ext] = by_ext.get(ext, 0) + 1
    lines = [f"{folder!r}: " + ", ".join(f"{n} {ext}" for ext, n in sorted(by_ext.items()))
             for folder, by_ext in sorted(counts.items())]
    more = [f"... ({len(lines)} folders in all)"] if len(lines) > OFFER_MAX else []
    return f"it holds {len(infos)} files: " + "; ".join(lines[:OFFER_MAX] + more)


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _kinds(headers: list[tuple[int, int, np.dtype]]) -> str:
    """How many files have each dtype, for an error."""
    return ", ".join(f"{sum(1 for h in headers if h[2].name == name)} of {name}" for name in DTYPES)


def open_array(src: Source, io: IO) -> Array:
    glob, key, canvas, dtype = (src.params.get(k) for k in ("glob", "key", "canvas", "dtype"))
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be a member name pattern such as 'images/*.tif', got {glob!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "without it the snippet measures the largest height and width itself")
    if dtype is not None and dtype not in DTYPES:
        raise ValueError(f"params.dtype must be one of {list(DTYPES)}, got {dtype!r}; without it (and without "
                         "params.canvas) the snippet takes the dtype that holds every file: uint8 when every "
                         "file has 8-bit samples, else uint16")
    if canvas is not None and dtype is None:
        raise ValueError("params.canvas spares the read of every image's header, so the snippet cannot tell the "
                         f"array's dtype: give params.dtype ({' or '.join(DTYPES)}) with it, as the snippet measured "
                         "it (uint8 when every file has 8-bit samples, else uint16), or leave both out")
    rx = None
    if key is not None:
        if not isinstance(key, str) or not key:
            raise ValueError(f"params.key must be a regular expression with a capture group, got {key!r}")
        try:
            rx = re.compile(key)
        except re.error as e:
            raise ValueError(f"params.key {key!r} is not a regular expression: {e}") from None
        if not rx.groups:
            raise ValueError(f"params.key {key!r} has no capture group; a file's key is what its groups capture")
    if not src.urls:
        raise ValueError("no urls: each url names a zip that holds the images, and params.glob the images inside it")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the images (at most one '::'); the pattern "
                             "for the images inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    by_key: dict[Key, _File] = {}
    for url in urls:
        try:
            z = _Zip(url, io)
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}); a url names the zip that holds the images, and "
                             "params.glob the images inside it") from e
        infos = [i for i in z.zf.infolist() if not i.is_dir()]
        matched = sorted((i for i in infos if fnmatchcase(i.filename, glob)), key=lambda i: i.filename)
        if not matched:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; {_offer(infos)}")
        for info in matched:
            file = _File(z, info)
            base = info.filename.rpartition("/")[2]
            if rx is None:
                k: Key = (base.rpartition(".")[0] or base,)
            else:
                m = rx.fullmatch(base)
                if m is None:
                    raise ValueError(f"params.key {key!r} does not match the base name {base!r} of {file.name}; "
                                     "it is matched against the whole base name of every file, extension included")
                k = tuple(g or "" for g in m.groups())
            if k in by_key:
                raise ValueError(f"{by_key[k].name} and {file.name} have the same key {k}; "
                                 + ("params.key must tell the files of one array apart" if rx is not None else
                                    "without params.key the key is the base name without its extension"))
            by_key[k] = file
    files = [by_key[k] for k in sorted(by_key, key=_natural)]
    if canvas is not None:
        h, w, first = files[0].header()     # the first image's header only: the others are checked when read
        if h > canvas[0] or w > canvas[1]:
            raise ValueError(f"{files[0].name}: the image is {h}x{w} (height x width), larger than params.canvas "
                             f"{canvas[0]}x{canvas[1]}; nothing is cropped, so give a canvas that holds the largest "
                             "image, or leave params.canvas and params.dtype out and the snippet measures the "
                             "largest height and width itself")
        if first.itemsize > np.dtype(dtype).itemsize:
            raise ValueError(f"{files[0].name}: the image has {first} samples, which params.dtype {dtype} does not "
                             "hold; give uint16, or leave params.canvas and params.dtype out and the snippet "
                             "measures both itself")
        return _Canvas(files, (canvas[0], canvas[1]), np.dtype(dtype), False)
    # Measuring reads every matched member. A zip whose matched members are half of it or more is taken whole.
    for z in {f.zip.url: f.zip for f in files}.values():
        if 2 * sum(f.info.compress_size for f in files if f.zip is z) >= z.size:
            z.whole(io)
    # every image's header, in the order the images lie in their zip: a range-read zip is then read front to back
    headers = [f.header() for f in sorted(files, key=lambda f: (urls.index(f.zip.url), f.info.header_offset))]
    holds = np.dtype(max((h[2] for h in headers), key=lambda d: d.itemsize))
    if dtype is not None and holds.itemsize > np.dtype(dtype).itemsize:
        raise ValueError(f"params.dtype {dtype} does not hold every file params.glob {glob!r} matches: "
                         f"{_kinds(headers)}; give uint16, or leave params.dtype out and the snippet takes the dtype "
                         "that holds them")
    return _Canvas(files, (max(h[0] for h in headers), max(h[1] for h in headers)), np.dtype(dtype or holds), True)
