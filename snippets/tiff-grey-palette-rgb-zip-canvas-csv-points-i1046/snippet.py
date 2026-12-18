"""Grey pictures stored as single-page TIFFs of differing height, width and kind, chosen by glob from the members
of a zip, one image per z plane; or, with `params.points`, the X,Y point table beside each image as point ids on
the same planes.

The files of one folder need not be of one kind. One grey value per pixel is read from each:

- a grey file (PhotometricInterpretation MINISBLACK) of 8 or 16 unsigned bits: its samples;
- a palette file (PALETTE) of 8 bits whose colormap is the plain grey ramp (entry i = grey level i): its stored
  indices, which are then the grey levels it shows. Any other colormap raises with a description of it;
- an RGB file of 8 bits a sample whose three samples are one grey: the middle one of red, green and blue, which is
  their common value wherever they are equal. Where they differ by more than `params.rgb_spread` (0 unless the
  binding gives it) the read raises and says where and by how much; a colour picture is never turned into grey.
  A fourth sample is taken only when it is alpha and 255 at every pixel.

An array has one shape, so every plane is a canvas (height, width): an image's pixels sit unchanged in the centre
of its plane and the rest of the plane is 0. Nothing is cropped, resampled or rescaled: an 8-bit file in a uint16
array keeps its values 0..255.

With `params.points` the array is the label of the same planes: each table (header X,Y, then one row of two whole
numbers per point) belongs to the image with the same key, X is the 0-based column and Y the 0-based row of that
image, and the pixel that holds a point takes the point's 1-based row number, at the image's place on the canvas.
A table without rows is a plane of zeros.

Each url names one zip. Without `params.canvas` the snippet reads every image's header at open; that reads every
matched member, so a zip whose matched members are half of it or more is then taken whole (`io.fetch`). No pixel
is decoded at open.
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
MINISBLACK, RGB, PALETTE = 1, 2, 3                          # TIFF PhotometricInterpretation
ALPHA = (1, 2)                                              # TIFF ExtraSamples: associated, unassociated alpha
DTYPES = ("uint8", "uint16")                                # of an image array, and of the files it reads
KINDS = ("grey uint8", "grey uint16", "palette uint8", "RGB uint8")
ID_DTYPE = np.dtype("uint32")                               # of a point array: a table's row numbers
OFFER_MAX = 40              # folders listed in an error
LEFT_MAX = 12               # unpaired keys listed in an error
Key = tuple[str, ...]
Header = tuple[int, int, np.dtype, str]     # height, width, dtype of the grey plane, kind


def _ramp(colormap: np.ndarray | None) -> tuple[bool, str]:
    """Whether a palette's colormap is the plain grey ramp (entry i shows grey level i of 256), and what the
    colormap is, in words. The entries are 16-bit; a writer stores grey level i as i * 256 or as i * 257, so the
    level is the entry's high byte."""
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
    level = cm[0] >> 8
    off = np.flatnonzero(level != np.arange(n))
    if n != 256 or len(off):
        i = int(off[0]) if len(off) else n - 1
        return False, (f"{said}; every entry is grey, but it is not the plain ramp of 256 levels: {len(off)} entries "
                       f"show another grey level than their index, the first entry {i} = {int(cm[0][i])} (grey "
                       f"level {int(level[i])} of 256), and the last entry {n - 1} = {int(cm[0][-1])}")
    return True, said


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


class _Member:
    """One member of a zip and the name errors call it by."""

    def __init__(self, z: _Zip, info: ZipInfo):
        self.zip, self.info = z, info
        self.name = f"{z.url}::{info.filename}"

    def data(self) -> bytes:
        """The member's bytes; `zipfile` inflates them and checks their CRC. Raises for an encrypted member."""
        return self.zip.zf.read(self.info)


class _Image(_Member):
    """One TIFF image."""

    def __init__(self, z: _Zip, info: ZipInfo):
        super().__init__(z, info)
        self.seen: Header | None = None     # the header, once it has been read

    def _tiff(self) -> tifffile.TiffFile:
        """The member as a TIFF. A TIFF's tags may follow its pixels, so the member is read whole for its header
        too."""
        data = self.data()
        if data[:4] not in TIFF:
            raise ValueError(f"{self.name} is not a TIFF: its first bytes are {data[:8]!r}; params.glob must match "
                             "the images only")
        try:
            return tifffile.TiffFile(BytesIO(data))
        except (tifffile.TiffFileError, struct.error) as e:     # struct.error: cut short inside its header
            raise ValueError(f"{self.name} starts like a TIFF but cannot be read as one: {e}") from e

    def _check(self, tif: tifffile.TiffFile) -> Header:
        """The header of a TIFF this snippet reads. Any other TIFF raises and says what the file holds."""
        if not len(tif.pages) or not len(tif.series):       # a file cut short after its header
            raise ValueError(f"{self.name} starts like a TIFF but holds no image")
        page, series = tif.pages[0], tif.series[0]
        axes = "".join(a for a, n in zip(series.axes, series.shape) if n > 1 or a in "YXS")
        dtype, photometric = np.dtype(series.dtype), int(page.photometric)
        what = (f"{self.name}: a TIFF of {len(tif.pages)} pages in {len(tif.series)} series, the first with axes "
                f"{series.axes!r} {tuple(series.shape)}, {dtype.name} samples, {int(page.samplesperpixel)} a pixel, "
                f"photometric {page.photometric!r}")
        reads = ("this snippet reads one page per file that is grey (MINISBLACK, 8 or 16 unsigned bits), a palette "
                 "of 8 bits with the plain grey ramp as its colormap, or RGB of 8 bits a sample whose three samples "
                 "are one grey (with or without an alpha sample)")
        if len(tif.pages) != 1 or len(tif.series) != 1 or dtype.name not in DTYPES:
            raise ValueError(f"{what}; {reads}")
        sizes = dict(zip(series.axes, series.shape))
        if axes == "YX" and photometric == MINISBLACK:
            kind = f"grey {dtype.name}"     # a ColorMap beside MINISBLACK is a display setting and is not applied
        elif axes == "YX" and photometric == PALETTE and dtype.name == "uint8":
            ok, said = _ramp(page.colormap)
            if not ok:
                raise ValueError(f"{self.name}: a palette TIFF whose colormap is not the plain grey ramp; colormap: "
                                 f"{said}. A palette file is read only when entry i of its colormap is grey level i "
                                 "(red = green = blue, the high byte of the 16-bit entry equal to the index): its "
                                 "stored indices are then the grey levels it shows, as an RGB or grey file beside "
                                 "it holds them. Under any other colormap the indices and the picture differ, and "
                                 "this snippet does not choose between them")
            kind = "palette uint8"
        elif axes in ("YXS", "SYX") and photometric == RGB and dtype.name == "uint8":
            extra = tuple(int(e) for e in page.extrasamples)
            if sizes["S"] != 3 + len(extra) or len(extra) > 1 or any(e not in ALPHA for e in extra):
                raise ValueError(f"{what}, extra samples {extra}; {reads}: three samples, or four of which the "
                                 "last is alpha")
            kind = "RGB uint8"
        else:
            raise ValueError(f"{what}; {reads}")
        self.seen = (int(sizes["Y"]), int(sizes["X"]), dtype, kind)
        return self.seen

    def header(self) -> Header:
        """(height, width, dtype, kind) from the file's header; a file this snippet does not read raises."""
        if self.seen is None:
            with self._tiff() as tif:
                self._check(tif)
        assert self.seen is not None
        return self.seen

    def pixels(self, spread: int) -> np.ndarray:
        """The image decoded whole as one grey plane (height, width), uint8 or uint16."""
        with self._tiff() as tif:
            h, w, dtype, kind = self._check(tif)
            axes, shape = tif.series[0].axes, tuple(tif.series[0].shape)
            img = np.asarray(tif.asarray(series=0))     # tifffile applies no colormap: a palette's stored indices
        if kind == "RGB uint8":     # the samples last, whether the file interleaves them or keeps them in planes
            img = self._grey(np.moveaxis(img.reshape(shape), axes.index("S"), -1), spread)
        if img.size != h * w or img.dtype != dtype:
            raise ValueError(f"{self.name}: decoded as {img.dtype} {img.shape}, not the {dtype} ({h}, {w}) of its "
                             "header")
        return img.reshape(h, w)

    def _grey(self, img: np.ndarray, spread: int) -> np.ndarray:
        """The grey plane of an RGB picture (height, width, 3 or 4): the middle one of red, green and blue at each
        pixel. Raises where they are further apart than `spread`, and for an alpha that is not 255 everywhere."""
        img = img.reshape(-1, *img.shape[-3:])[0]       # a leading axis of length 1
        if img.shape[-1] == 4:
            clear = np.count_nonzero(img[..., 3] != 255)
            if clear:
                raise ValueError(f"{self.name}: an RGB picture with an alpha sample that is not 255 at {clear} of "
                                 f"{img[..., 3].size} pixels (it runs {int(img[..., 3].min())}.."
                                 f"{int(img[..., 3].max())}); this snippet reads a fourth sample only as an alpha "
                                 "that hides nothing, and does not blend")
        rgb = np.sort(img[..., :3], axis=-1)
        apart = rgb[..., 2] - rgb[..., 0]       # uint8, never negative after the sort
        over = apart > spread
        if over.any():
            y, x = (int(v[0]) for v in np.nonzero(over))
            raise ValueError(f"{self.name}: an RGB picture whose red, green and blue differ by more than "
                             f"params.rgb_spread {spread} at {int(over.sum())} of {over.size} pixels; they differ at "
                             f"{int(np.count_nonzero(apart))} pixels, the largest difference {int(apart.max())} grey "
                             f"levels (the first over the spread: row {y}, column {x}, (r, g, b) = "
                             f"{tuple(int(v) for v in img[y, x, :3])}). The file is read as grey only where its "
                             "three samples are one grey: give params.rgb_spread the largest difference to accept "
                             "(the middle sample is then the value) when it is a rounding of a grey picture; a "
                             "colour picture belongs to a reader that keeps its channels")
        return rgb[..., 1]


class _Table(_Member):
    """One point table: a header line X,Y, then one row `x,y` of whole numbers per point."""

    def points(self) -> tuple[np.ndarray, np.ndarray]:
        """(x, y) of every point, int64, in row order."""
        try:
            lines = self.data().decode("utf-8-sig").splitlines()
        except UnicodeDecodeError as e:
            raise ValueError(f"{self.name} is not a text table ({e}); params.points must match the point tables "
                             "only") from e
        head = [c.strip().strip('"').upper() for c in lines[0].split(",")] if lines else []
        if head != ["X", "Y"]:
            raise ValueError(f"{self.name}: the first line is {(lines[0] if lines else '')[:80]!r}; this snippet "
                             "reads a table whose header is X,Y, followed by one row of two whole numbers, a "
                             "column and a row of the image, per point")
        xs: list[int] = []
        ys: list[int] = []
        for number, line in enumerate(lines[1:], 2):
            if not line.strip():        # an empty line is no point and takes no id
                continue
            cells = [c.strip() for c in line.split(",")]
            try:
                values = [float(c) for c in cells]
            except ValueError:
                values = []
            if len(values) != 2 or any(v != v or v in (float("inf"), float("-inf")) or v != int(v) for v in values):
                raise ValueError(f"{self.name}: line {number} is {line[:80]!r}; a row is two whole numbers, X and "
                                 "Y in pixels. This snippet does not round a point that lies between pixels: "
                                 "which pixel holds it depends on where the table's writer puts a pixel's centre")
            xs.append(int(values[0]))
            ys.append(int(values[1]))
        return np.array(xs, np.int64), np.array(ys, np.int64)


class _Canvas:
    """The planes of a set of images, each a canvas with its image's rectangle in the centre."""

    axes = "zyx"                # z is there for one image too
    access = "plane"            # one file per z plane: any y/x region costs inflating that image's member
    voxel_size_nm = None        # the files of one array need not share a pixel size, and a plane has one grid

    def __init__(self, images: list[_Image], canvas: tuple[int, int], dtype: np.dtype, measured: bool):
        self._images = images                           # one per z plane
        self._canvas, self._measured = canvas, measured
        self.shape = (len(images), *canvas)
        self.dtype = dtype
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built

    @property
    def kinds(self) -> dict[str, int]:
        """How many files are of each kind, among those whose headers were read so far (all of them when the canvas
        was measured)."""
        seen = [f.seen[3] for f in self._images if f.seen is not None]
        return {kind: seen.count(kind) for kind in KINDS if kind in seen}

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._images))[z])[idx].copy()     # IndexError out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._images))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self._canvas, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._build(k))
        return self._last[1]

    def _place(self, image: _Image, h: int, w: int) -> tuple[int, int]:
        """Row and column of the canvas at which an image of (h, w) starts: it lies in the centre."""
        H, W = self._canvas
        if h > H or w > W:
            hint = ("the file changed since open" if self._measured else
                    "nothing is cropped, so give a canvas that holds the largest image, or leave params.canvas out "
                    "and the snippet measures it itself")
            raise ValueError(f"{image.name}: the image is {h}x{w} (height x width), larger than the canvas {H}x{W}; "
                             f"{hint}")
        return (H - h) // 2, (W - w) // 2


class _Pictures(_Canvas):
    """Image form: plane k is image k, decoded whole, in the centre of a canvas of zeros."""

    def __init__(self, images: list[_Image], canvas: tuple[int, int], dtype: np.dtype, measured: bool, spread: int):
        super().__init__(images, canvas, dtype, measured)
        self._spread = spread

    def _build(self, k: int) -> np.ndarray:
        image = self._images[k]
        img = image.pixels(self._spread)
        if img.dtype.itemsize > self.dtype.itemsize:
            hint = ("the file changed since open" if self._measured else
                    "give params.dtype uint16, or leave params.canvas and params.dtype out and the snippet measures "
                    "both itself")
            raise ValueError(f"{image.name}: the image has {img.dtype} samples, which the array's {self.dtype} does "
                             f"not hold; {hint}")
        h, w = img.shape
        y, x = self._place(image, h, w)
        plane = np.zeros(self._canvas, self.dtype)
        plane[y:y + h, x:x + w] = img           # an 8-bit file's values, unchanged, in the array's dtype
        return plane


class _Points(_Canvas):
    """Label form: plane k holds the points of the table of image k, each on the pixel of the canvas that the
    image's pixel (row Y, column X) lies on, as the point's 1-based row number; every other pixel is 0."""

    def __init__(self, images: list[_Image], tables: list[_Table], canvas: tuple[int, int], measured: bool,
                 margin: int):
        super().__init__(images, canvas, ID_DTYPE, measured)
        self._tables, self._margin = tables, margin
        self.counts: dict[int, dict[str, int]] = {}     # per plane read so far: points, moved, overwritten

    def _build(self, k: int) -> np.ndarray:
        image, table = self._images[k], self._tables[k]
        h, w = image.header()[:2]           # of the image, from its header: the table states no size
        top, left = self._place(image, h, w)
        x, y = table.points()
        plane = np.zeros(self._canvas, ID_DTYPE)
        out = np.maximum(np.maximum(-x, x - (w - 1)), np.maximum(-y, y - (h - 1)))     # pixels beyond the edge
        far = out > self._margin
        if far.any():
            i = int(np.argmax(out))
            raise ValueError(f"{table.name}: of its {len(x)} points, {int(far.sum())} lie more than params.margin "
                             f"{self._margin} pixels outside the image {image.name}, which is {h}x{w} (height x "
                             f"width): X runs {int(x.min())}..{int(x.max())} for columns 0..{w - 1} and Y runs "
                             f"{int(y.min())}..{int(y.max())} for rows 0..{h - 1}, X and Y read as the 0-based "
                             f"column and row. Points outside the image: {int((out > 0).sum())}, the farthest "
                             f"{int(out[i])} pixels out (row {i + 1}: {int(x[i])},{int(y[i])}). Give params.margin "
                             "that distance to have such points put on the nearest pixel of the image's edge, "
                             "with the reason; points far outside mean the table is of another image or counts "
                             "another way")
        rows, cols = np.clip(y, 0, h - 1) + top, np.clip(x, 0, w - 1) + left
        # of two points on one pixel the later row stays: the larger id (an assignment by index promises no order)
        np.maximum.at(plane, (rows, cols), np.arange(1, len(x) + 1, dtype=ID_DTYPE))
        self.counts[k] = {"points": len(x), "moved": int((out > 0).sum()),
                          "overwritten": len(x) - int(np.count_nonzero(plane))}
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


def _whole(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def _keyed(zips: list[tuple[_Zip, list[ZipInfo]]], glob: str, param: str, rx: re.Pattern | None,
           key: str | None) -> dict[Key, tuple[_Zip, ZipInfo]]:
    """The members of the zips that `glob` (the value of params.<param>) matches, by key."""
    found: dict[Key, tuple[_Zip, ZipInfo]] = {}
    for z, infos in zips:
        matched = sorted((i for i in infos if fnmatchcase(i.filename, glob)), key=lambda i: i.filename)
        if not matched:
            raise ValueError(f"no member of {z.url} matches params.{param} {glob!r}; {_offer(infos)}")
        for info in matched:
            base = info.filename.rpartition("/")[2]
            if rx is None:
                k: Key = (base.rpartition(".")[0] or base,)
            else:
                m = rx.fullmatch(base)
                if m is None:
                    raise ValueError(f"params.key {key!r} does not match the base name {base!r} of {z.url}::"
                                     f"{info.filename}; it is matched against the whole base name of every file "
                                     f"that params.{param} chooses, extension included")
                k = tuple(g or "" for g in m.groups())
            if k in found:
                raise ValueError(f"{found[k][0].url}::{found[k][1].filename} and {z.url}::{info.filename} have the "
                                 f"same key {k}; "
                                 + ("params.key must tell the files of one array apart" if rx is not None else
                                    "without params.key the key is the base name without its extension"))
            found[k] = (z, info)
    return found


def _sizes_said(headers: list[Header]) -> str:
    """The sizes and kinds of a set of images, with the number of files of each, for an error."""
    sizes: dict[tuple[int, int], int] = {}
    for h in headers:
        sizes[h[:2]] = sizes.get(h[:2], 0) + 1
    kinds = [h[3] for h in headers]
    return (", ".join(f"{n} of {h}x{w}" for (h, w), n in sorted(sizes.items())) + " (height x width); "
            + ", ".join(f"{kinds.count(kind)} {kind}" for kind in KINDS if kind in kinds))


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, points, key, canvas, dtype = (p.get(k) for k in ("glob", "points", "key", "canvas", "dtype"))
    spread, margin = p.get("rgb_spread"), p.get("margin")
    for name, value in (("glob", glob), ("points", points)):
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"params.{name} must be a member name pattern such as 'dataset/img/*.tiff', got "
                             f"{value!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v, 1) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "without it the snippet measures the largest height and width itself")
    if points is None:
        if margin is not None:
            raise ValueError("params.margin belongs to a point array (one with params.points): it says how far "
                             "outside its image a point may lie; an image array has no points")
        if dtype is not None and dtype not in DTYPES:
            raise ValueError(f"params.dtype must be one of {list(DTYPES)}, got {dtype!r}; without it (and without "
                             "params.canvas) the snippet takes the dtype that holds every file: uint8 when every "
                             "file has 8-bit samples, else uint16")
        if canvas is not None and dtype is None:
            raise ValueError("params.canvas spares the read of every image's header, so the snippet cannot tell "
                             f"the array's dtype: give params.dtype ({' or '.join(DTYPES)}) with it, as the snippet "
                             "measured it (uint8 when every file has 8-bit samples, else uint16), or leave both out")
        if spread is not None and not (_whole(spread, 0) and spread <= 255):
            raise ValueError(f"params.rgb_spread must be a whole number from 0 to 255, the largest difference "
                             f"between the red, green and blue of a pixel that is still read as one grey, got "
                             f"{spread!r}")
    else:
        if dtype is not None or spread is not None:
            raise ValueError("params.dtype and params.rgb_spread belong to the image array (one without "
                             f"params.points); a point array is {ID_DTYPE.name} row numbers and reads only the "
                             "images' headers, for their sizes")
        if margin is not None and not _whole(margin, 0):
            raise ValueError(f"params.margin must be a whole number of pixels, 0 or more, got {margin!r}")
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
    zips: list[tuple[_Zip, list[ZipInfo]]] = []
    for url in urls:
        try:
            z = _Zip(url, io)
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}); a url names the zip that holds the images, and "
                             "params.glob the images inside it") from e
        zips.append((z, [i for i in z.zf.infolist() if not i.is_dir()]))
    if glob is None:
        raise ValueError("params.glob is needed: a pattern over the member names that chooses the TIFF images, one "
                         "per z plane (a point array takes the glob of the image array it pairs with). "
                         + " ".join(f"{z.url}: {_offer(infos)}." for z, infos in zips))
    by_key = _keyed(zips, glob, "glob", rx, key)
    keys = sorted(by_key, key=_natural)
    images = [_Image(*by_key[k]) for k in keys]
    tables: list[_Table] = []
    if points is not None:
        table_of = _keyed(zips, points, "points", rx, key)
        if set(table_of) != set(by_key):
            def some(left: set[Key]) -> str:
                names = ["/".join(k) for k in sorted(left, key=_natural)]
                return f"{len(names)}" + (f" ({', '.join(names[:LEFT_MAX])}{', ...' if len(names) > LEFT_MAX else ''})"
                                          if names else "")
            raise ValueError(f"params.glob {glob!r} chooses {len(by_key)} images and params.points {points!r} "
                             f"{len(table_of)} tables, which do not pair one to one by key: images without a table "
                             f"{some(set(by_key) - set(table_of))}, tables without an image "
                             f"{some(set(table_of) - set(by_key))}. "
                             + ("params.key must capture what an image and its table share" if rx is not None else
                                "Without params.key the key is the base name without its extension; give "
                                "params.key a regular expression whose groups capture what an image and its table "
                                "share when their names differ by more than the extension"))
        tables = [_Table(*table_of[k]) for k in keys]

    def stack(size: tuple[int, int], holds: np.dtype, measured: bool) -> Array:
        if points is not None:
            return _Points(images, tables, size, measured, margin or 0)
        return _Pictures(images, size, holds, measured, spread or 0)

    if canvas is not None:
        h, w, first, _ = images[0].header()     # the first image's header only: the others are checked when read
        if h > canvas[0] or w > canvas[1]:
            raise ValueError(f"{images[0].name}: the image is {h}x{w} (height x width), larger than params.canvas "
                             f"{canvas[0]}x{canvas[1]}; nothing is cropped, so give a canvas that holds the largest "
                             "image, or leave params.canvas out and the snippet measures the largest height and "
                             "width itself")
        if points is None and first.itemsize > np.dtype(dtype).itemsize:
            raise ValueError(f"{images[0].name}: the image has {first} samples, which params.dtype {dtype} does not "
                             "hold; give uint16, or leave params.canvas and params.dtype out and the snippet "
                             "measures both itself")
        return stack((canvas[0], canvas[1]), np.dtype(dtype or "uint8"), False)
    # Measuring reads every matched image. A zip whose matched images are half of it or more is taken whole.
    for z, _ in zips:
        if 2 * sum(f.info.compress_size for f in images if f.zip is z) >= z.size:
            z.whole(io)
    # every image's header, in the order the images lie in their zip: a range-read zip is then read front to back
    headers = [f.header() for f in sorted(images, key=lambda f: (urls.index(f.zip.url), f.info.header_offset))]
    holds = np.dtype(max((h[2] for h in headers), key=lambda d: d.itemsize))
    if dtype is not None and holds.itemsize > np.dtype(dtype).itemsize:
        raise ValueError(f"params.dtype {dtype} does not hold every file params.glob {glob!r} matches: "
                         f"{_sizes_said(headers)}; give uint16, or leave params.dtype out and the snippet takes the "
                         "dtype that holds them")
    return stack((max(h[0] for h in headers), max(h[1] for h in headers)), np.dtype(dtype or holds), True)
