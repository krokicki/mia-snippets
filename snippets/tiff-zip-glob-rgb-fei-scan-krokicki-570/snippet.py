"""Single-page TIFF tiles from zip members or directory files chosen by glob (or listed one by one), stacked
along z, with the TIFF's sample (RGB) axis collapsed to one plane, and without the data bar that an FEI /
Thermo Fisher electron microscope writes below its scan.

It is `tiff-zip-glob-rgb` with one thing changed in what a plane is. A micrograph saved by FEI software carries
the microscope's settings in tag 34682 (FEI_HELIOS) or 34680 (FEI_SFEG). `[Image] ResolutionY` there is the
number of rows that were scanned; the page is longer by `[PrivateFei] DatabarHeight` rows, the data bar: date,
detector, voltage, magnification and a scale bar, drawn as pixels. The plane of such a file is its scan rows
only, and `[Scan] PixelWidth` / `PixelHeight` are its pixel size. A TIFF without FEI metadata is read whole, as
before.

The collapses are the superseded snippet's: `samples: grey` for a grey image stored as identical RGB samples
(sample 0 is returned, after checking that the samples of the region agree), `samples: onehot` for a mask whose
pixels are set in exactly one sample (class ids 1..S in sample order, 0 where none is set), or `sample: <k>`
for one sample plane.

`open_array` reads the first file's header and no pixel. `read` opens the file of each plane it is asked for and
reads the rows of the region: by byte offset where the strips are uncompressed, strip by strip where they are
compressed.
"""
from dataclasses import dataclass, field

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zip-glob-rgb-fei-scan-krokicki-570"
MODES = ("grey", "onehot")
DATABAR = ("exclude", "keep")
FEI_TAGS = (34682, 34680)       # FEI_HELIOS, FEI_SFEG: the microscope's settings, parsed by tifffile into sections
JPEG = (6, 7, 34892, 33007)     # compressions whose strips need the page's JPEG tables to decode
NM_TOLERANCE = 1e-3             # relative; files of one array may state pixel sizes this far apart


@dataclass
class _File:
    """One open TIFF and what its header says."""
    url: str
    tif: tifffile.TiffFile
    page: tifffile.TiffPage
    rows: int                           # rows of the plane: the page's, less a data bar
    page_rows: int
    width: int
    samples: int                        # 0 for a page without a sample axis (YX)
    dtype: np.dtype
    nm: dict[str, float] | None         # pixel size the FEI metadata states, per axis
    decoded: list[np.ndarray] = field(default_factory=list)     # the whole page, where it can't be read by rows

    def grid(self) -> str:
        return f"{self.dtype} {self.rows} rows x {self.width} columns" + (f" x {self.samples} samples"
                                                                          if self.samples else "")


def _whole(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _section(fei: dict, name: str) -> dict:
    s = fei.get(name)
    return s if isinstance(s, dict) else {}


def _scan_rows(fei: dict, page_rows: int, width: int) -> int | None:
    """The number of scanned rows, when the FEI metadata fits the page: ResolutionX is the page's width and
    ResolutionY its length, or its length less the stated DatabarHeight. None when it does not fit."""
    image = _section(fei, "Image")
    rx, ry, bar = image.get("ResolutionX"), image.get("ResolutionY"), _section(fei, "PrivateFei").get("DatabarHeight")
    if not (_whole(rx) and _whole(ry) and rx == width and 0 < ry <= page_rows):
        return None
    if _whole(bar) and page_rows - ry not in (0, bar):
        return None
    return ry


def _pixel_nm(fei: dict) -> dict[str, float] | None:
    """[Scan] PixelHeight and PixelWidth (metres) as nm for y and x; an axis the file does not state is left out."""
    scan, out = _section(fei, "Scan"), {}
    for axis, key in (("y", "PixelHeight"), ("x", "PixelWidth")):
        v = scan.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < float("inf"):
            out[axis] = float(v) * 1e9
    return out or None


def _open(io: IO, url: str, databar: str) -> _File:
    try:
        tif = tifffile.TiffFile(io.open(url))
    except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
        tif = tifffile.TiffFile(io.fetch(url))
    try:
        s, page = tif.series[0], tif.pages[0]
        if len(tif.series) != 1 or s.axes not in ("YX", "YXS") or tuple(page.shape) != tuple(s.shape):
            raise ValueError(f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)} in {len(tif.series)} series; "
                             f"{NAME} reads single-page YX or YXS (RGB) tiles only, see tiff-zip-member for stacks")
        page_rows, width = int(page.shape[0]), int(page.shape[1])
        fei = next((t.value for t in (page.tags.get(code) for code in FEI_TAGS)
                    if t is not None and isinstance(t.value, dict)), None)
        rows, nm = page_rows, None
        if fei is not None:
            scan = _scan_rows(fei, page_rows, width)
            if scan is None and databar == "exclude":
                image = _section(fei, "Image")
                raise ValueError(
                    f"{url}: the page is {page_rows} rows x {width} columns and its FEI metadata states [Image] "
                    f"ResolutionX={image.get('ResolutionX')!r}, ResolutionY={image.get('ResolutionY')!r}, "
                    f"[PrivateFei] DatabarHeight={_section(fei, 'PrivateFei').get('DatabarHeight')!r}: that is not "
                    "a scan of ResolutionY rows of ResolutionX columns with a data bar of DatabarHeight rows below "
                    "it (or none), so the rows of the scan are not known. params.databar: keep reads the whole "
                    f"page, all {page_rows} rows, a data bar included if the page has one")
            if scan is not None:        # the metadata describes this page: its pixel size holds for it
                nm = _pixel_nm(fei)
                rows = scan if databar == "exclude" else page_rows
        return _File(url, tif, page, rows, page_rows, width, int(page.shape[2]) if len(page.shape) == 3 else 0,
                     np.dtype(page.dtype), nm)
    except BaseException:
        tif.close()
        raise


def _bytes(f: _File, start: int, count: int) -> bytes:
    fh = f.tif.filehandle
    fh.seek(start)
    data = fh.read(count)
    if len(data) != count:
        raise OSError(f"{f.url}: {len(data)} of {count} bytes read at offset {start}; the file ends early")
    return data


def _rows(f: _File, r0: int, r1: int) -> np.ndarray:
    """Rows r0..r1-1 of the page, (r1 - r0, X) or (r1 - r0, X, S), reading only the strips that hold them."""
    page = f.page
    shape = (r1 - r0, f.width) + ((f.samples,) if f.samples else ())
    if page.is_final:       # uncompressed strips one after another, no predictor: the rows by byte offset
        row = f.width * max(f.samples, 1) * f.dtype.itemsize
        data = _bytes(f, int(page.dataoffsets[0]) + r0 * row, (r1 - r0) * row)
        return np.frombuffer(data, f.dtype.newbyteorder(f.tif.byteorder)).astype(f.dtype).reshape(shape)
    if page.is_tiled:       # tiles: the page is decoded whole, once for as long as the file stays open
        if not f.decoded:
            f.decoded.append(np.asarray(page.asarray()))
        return f.decoded[0][r0:r1].copy()
    per = int(page.rowsperstrip)
    args = {"jpegtables": page.jpegtables, "jpegheader": page.jpegheader} if page.compression in JPEG else {}
    out = np.full(shape, page.nodata, f.dtype)      # a strip the file leaves out keeps the fill value
    for i in range(r0 // per, -(-r1 // per)):
        count = int(page.databytecounts[i])
        strip, _, (_, n, _, _) = page.decode(_bytes(f, int(page.dataoffsets[i]), count) if count else None, i, **args)
        if strip is not None:
            top = i * per
            lo, hi = max(r0, top), min(r1, top + n)
            out[lo - r0:hi - r0] = strip.reshape((n,) + shape[1:])[lo - top:hi - top]
    return out


class _Tiles:
    def __init__(self, io: IO, urls: list[str], samples: str | None, sample: int | None, databar: str):
        self._io, self._urls, self._samples, self._sample, self._databar = io, urls, samples, sample, databar
        self._last: tuple[int, _File] | None = None     # the file read last stays open: patches of one plane
        self._first: _File | None = None                # file 0 stays open with the array: every file must match it
        first = self._first = self._file(0)
        self._check_params(first)
        self.shape = (len(urls), first.rows, first.width) if len(urls) > 1 else (first.rows, first.width)
        self.axes = "zyx" if len(urls) > 1 else "yx"
        self.dtype = np.dtype("uint8") if samples == "onehot" else first.dtype
        self.access = "plane"           # one file per plane: a y/x region costs that file, whether it is
        self.voxel_size_nm = first.nm   # read by range or staged whole (deflated member)

    def _check_params(self, f: _File) -> None:
        """Fail at open, from the first file's header, when the params don't fit the files."""
        if not f.samples:
            if self._samples == "onehot" or self._sample is not None:
                raise ValueError(f"{f.url}: the file has no sample axis ({f.grid()}); drop params.sample / "
                                 "samples: onehot")
        elif self._sample is not None:
            if not 0 <= self._sample < f.samples:
                raise ValueError(f"{f.url}: params.sample {self._sample} is not one of the file's {f.samples} "
                                 f"samples, 0..{f.samples - 1}")
        elif self._samples is None:
            raise ValueError(f"{f.url}: the file has {f.samples} samples per pixel (photometric "
                             f"{f.page.photometric.name}); set params.samples ({' or '.join(MODES)}) or params.sample "
                             f"(one of 0..{f.samples - 1}) to collapse them to one plane. {self._offers(f)}")

    def _offers(self, f: _File) -> str:
        """What the first file's samples are, measured for the error that asks for a choice."""
        a = _rows(f, 0, f.rows)
        if (a == a[..., :1]).all():
            return "In this file the samples are equal at every pixel: samples: grey fits"
        means = ", ".join(f"{m:.4g}" for m in a.reshape(-1, f.samples).mean(axis=0))
        several = int(((a != 0).sum(axis=-1) > 1).sum())
        hot = ("no pixel is non-zero in more than one sample: samples: onehot fits" if not several else
               f"{several} pixels are non-zero in more than one sample: neither grey nor onehot fits, a sample does")
        return f"In this file the samples differ (means {means}) and {hot}"

    def _file(self, k: int) -> _File:
        """File k, open, checked against file 0."""
        last, first = self._last, self._first
        if last is not None and last[0] == k:
            return last[1]
        f = first if k == 0 and first is not None else _open(self._io, self._urls[k], self._databar)
        if first is not None and f is not first:
            differs = None
            if (f.rows, f.width, f.samples, f.dtype) != (first.rows, first.width, first.samples, first.dtype):
                differs = (f"{f.grid()} (of a page of {f.page_rows} rows) differs from the first file's "
                           f"{first.grid()} (of a page of {first.page_rows} rows); all files of one array must agree")
            elif first.nm is not None and not _same_nm(first.nm, f.nm):
                differs = (f"pixel size {f.nm} nm differs from the first file's {first.nm} nm, which the array "
                           "reports as its voxel size; bind the files of one pixel size as one array")
            if differs:
                f.tif.close()
                raise ValueError(f"{f.url}: {differs}")
        if last is not None and last[1] is not first:
            last[1].tif.close()
        self._last = (k, f)
        return f

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if "z" not in self.axes:
            return self._plane(0, y, x)
        sel = region.get("z", slice(None))
        if isinstance(sel, slice):
            planes = [self._plane(k, y, x) for k in range(self.shape[0])[sel]]
            if not planes:
                return np.empty((0,) + np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[y, x].shape, self.dtype)
            return np.stack(planes)
        return self._plane(range(self.shape[0])[sel], y, x)     # IndexError when out of range, like numpy

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """plane[y, x] of file k, collapsed: only the rows from the first to the last asked for are read."""
        f = self._file(k)
        if isinstance(y, slice):
            ys = range(f.rows)[y]
            if len(ys):
                lo = min(ys[0], ys[-1])
                block = _rows(f, lo, max(ys[0], ys[-1]) + 1)
                if ys.step != 1:
                    block = block[np.asarray(ys) - lo]
            else:
                block = np.empty((0, f.width) + ((f.samples,) if f.samples else ()), f.dtype)
            a = block[:, x]
        else:
            i = range(f.rows)[y]                                # IndexError when out of range, like numpy
            a = _rows(f, i, i + 1)[0][x]
        return self._collapse(a, f)

    def _collapse(self, a: np.ndarray, f: _File) -> np.ndarray:
        """(..., S) -> (...) by the chosen mode; pixels without a sample axis pass through."""
        if not f.samples:
            return a
        if self._sample is not None:
            return a[..., self._sample]
        if self._samples == "grey":
            if not (a == a[..., :1]).all():
                raise ValueError(f"{f.url}: samples differ, so this is not a grey image stored as RGB; "
                                 "set params.sample (one sample) or samples: onehot (class map)")
            return a[..., 0]
        hot = a != 0
        n = hot.sum(axis=-1)
        if (n > 1).any():
            raise ValueError(f"{f.url}: {int((n > 1).sum())} pixels are set in more than one sample; not one-hot")
        return np.where(n == 1, hot.argmax(axis=-1) + 1, 0).astype(np.uint8)


def _same_nm(a: dict[str, float], b: dict[str, float] | None) -> bool:
    return b is not None and a.keys() == b.keys() and all(
        abs(a[k] - b[k]) <= NM_TOLERANCE * max(a[k], b[k]) for k in a)


def _expand(urls: tuple[str, ...], io: IO) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching files, sorted by name; other urls
    pass through."""
    out = [u for url in urls for u in io.expand(url)]
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    if not out:
        raise ValueError(f"the urls match no file: {list(urls)}")
    return out


def open_array(src: Source, io: IO) -> Array:
    samples, sample = src.params.get("samples"), src.params.get("sample")
    databar = src.params.get("databar", "exclude")
    if samples is not None and samples not in MODES:
        raise ValueError(f"params.samples must be one of {MODES}, got {samples!r}")
    if sample is not None and not _whole(sample):
        raise ValueError(f"params.sample must be an integer sample index, got {sample!r}")
    if samples is not None and sample is not None:
        raise ValueError("params.samples and params.sample are exclusive; set one")
    if databar not in DATABAR:
        raise ValueError(f"params.databar must be one of {DATABAR} ('exclude', the default, leaves out the data "
                         f"bar below an FEI micrograph's scan; 'keep' returns the whole page), got {databar!r}")
    return _Tiles(io, _expand(src.urls, io), samples, sample, databar)
