"""Single-page grey TIFF files at plain urls, one file per z plane in the binding's order: `zyx`, with a row run.

For a deposit of many loose image files whose urls hold an id and not a name, as figshare's do
(`https://ndownloader.figshare.com/files/21508974`): there is no directory to list or glob, and sorting the urls
says nothing about the order of the images. Each url of the binding is one file, and plane z is the binding's
z-th url; the binding's author takes the urls from the deposit's own listing, in the order of the files' names.
The snippet asks no listing: it reads the files it is given.

`params.count` pins how many urls the binding must hold. A plane is one file, read whole with `io.fetch`. Every
file must have the first file's height, width, dtype and photometric, or its read raises naming it.
`params.y_first` and `params.y_last` present only a run of each page's rows, for micrographs whose page also holds
an instrument's caption strip. `open_array` stages one file, and reads that file's header only.
"""
from pathlib import Path

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

SHOWN = 5                   # urls an error spells out before it counts the rest

Layout = tuple[tuple[int, ...], str, str]       # what every file of an array shares: shape, dtype, photometric


def _said(url: object) -> str:
    """A url of the binding, for an error: quoted, and cut."""
    text = repr(url)
    return text if len(text) <= 120 else text[:117] + "..."


def _some(items: list[str]) -> str:
    """The first few of `items`, and how many more there are."""
    more = len(items) - SHOWN
    return ", ".join(items[:SHOWN]) + (f" and {more} more" if more > 0 else "")


def _whole(value: object) -> bool:
    """True for a whole number that is no bool."""
    return isinstance(value, int) and not isinstance(value, bool)


def _tiff(path: Path, what: str) -> tifffile.TiffFile:
    """The staged file, opened; a file that is no TIFF raises with its name."""
    try:
        return tifffile.TiffFile(path)
    except tifffile.TiffFileError as e:
        raise ValueError(f"{what}: {e}; this snippet reads TIFF files, so leave its url out of the binding") from None


def _page(tif: tifffile.TiffFile, what: str) -> tuple[tifffile.TiffPage, Layout]:
    """The file's one page and what must be the same in every file of the array."""
    page = tif.pages.first
    if len(tif.pages) != 1 or len(tif.series) != 1 or page.axes != "YX":
        raise ValueError(f"{what}: tifffile axes {tif.series[0].axes!r} {tuple(tif.series[0].shape)} in "
                         f"{len(tif.series)} series and {len(tif.pages)} pages; this snippet reads single-page grey "
                         "files (axes YX, one sample per pixel)")
    return page, (tuple(int(n) for n in page.shape), str(page.dtype), page.photometric.name)


def _rows(page: tifffile.TiffPage, lo: int, hi: int) -> np.ndarray:
    """Rows lo..hi-1 of the page, (hi - lo, X). Of a page in strips only the strips of those rows are read and
    decoded; a tiled page is decoded whole."""
    width = int(page.shape[1])
    if lo >= hi:
        return np.empty((0, width), page.dtype)
    if page.is_tiled:
        return np.asarray(page.asarray())[lo:hi]
    fh = page.parent.filehandle
    rps = min(int(page.rowsperstrip), int(page.shape[0]))
    strips = []
    for i in range(lo // rps, (hi - 1) // rps + 1):
        fh.seek(page.dataoffsets[i])
        segment = page.decode(fh.read(page.databytecounts[i]), i, jpegtables=page.jpegtables)[0]
        strips.append(np.asarray(segment).reshape(-1, width))
    first = lo // rps * rps
    return np.concatenate(strips)[lo - first:hi - first]


def _span(sel: int | slice, n: int) -> tuple[int, int]:
    """The rows lo..hi-1 that a y index of an axis of length n needs; an int out of range is an IndexError."""
    if not isinstance(sel, slice):
        k = range(n)[sel]
        return k, k + 1
    picked = range(n)[sel]
    return (min(picked), max(picked) + 1) if len(picked) else (0, 0)


class _Planes:
    axes = "zyx"
    access = "plane"            # one file per plane, staged whole: any region of it costs the file
    voxel_size_nm = None        # the files' resolution tags are not read as a calibration

    def __init__(self, io: IO, urls: list[str], y_first: int | None, y_last: int | None):
        """`urls[z]` is the file of plane z; rows y_first..y_last of each page are the plane."""
        self._io, self._urls = io, urls
        with _tiff(io.fetch(urls[0]), self._what(0)) as tif:    # header only: no pixel is decoded at open
            _, self._layout = _page(tif, self._what(0))
        (height, nx), dtype, _ = self._layout
        self._top = 0 if y_first is None else y_first
        bottom = height - 1 if y_last is None else y_last
        if not 0 <= self._top <= bottom < height:
            raise ValueError(f"params.y_first {y_first!r} and params.y_last {y_last!r} must be rows of the page, "
                             f"0 <= y_first <= y_last <= {height - 1}: the files' pages have {height} rows of {nx} "
                             f"pixels ({self._what(0)})")
        self.shape: tuple[int, ...] = (len(urls), bottom - self._top + 1, nx)
        self.dtype = np.dtype(dtype)
        self._last: tuple[int, int, int, np.ndarray] | None = None      # the last rows decoded: z, lo, hi, rows

    def _what(self, z: int) -> str:
        return f"{self._urls[z]} (plane {z}, url {z + 1} of {len(self._urls)} of the binding)"

    def _plane_rows(self, z: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of plane z, (hi - lo, X): rows lo + y_first.. of its file's page."""
        lo, hi = lo + self._top, hi + self._top
        if self._last is not None and self._last[0] == z and self._last[1] <= lo and hi <= self._last[2]:
            return self._last[3][lo - self._last[1]:hi - self._last[1]]
        with _tiff(self._io.fetch(self._urls[z]), self._what(z)) as tif:
            page, layout = _page(tif, self._what(z))
            if layout != self._layout:
                raise ValueError(f"{self._what(z)}: {layout[1]} {layout[0]}, photometric {layout[2]}, differs from "
                                 f"the first file's {self._layout[1]} {self._layout[0]}, photometric "
                                 f"{self._layout[2]} ({self._what(0)}); all files of one array must have one "
                                 "height, width, dtype and photometric. Bind files of another layout as an array of "
                                 "their own")
            rows = _rows(page, lo, hi)
        self._last = (z, lo, hi, rows)
        return rows

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sel = {a: region.get(a, slice(None)) for a in self.axes}
        nz, ny, nx = self.shape
        picked = range(nz)[sel["z"]]            # IndexError when an int is out of range, like numpy
        zs = [picked] if isinstance(picked, int) else list(picked)
        lo, hi = _span(sel["y"], ny)
        ys: int | np.ndarray = np.arange(ny)[sel["y"]] - lo if isinstance(sel["y"], slice) else 0
        probe = np.empty((hi - lo, nx), bool)[ys][..., sel["x"]]        # the shape one plane gives; x checked
        out = np.empty((len(zs),) + probe.shape, self.dtype)
        for j, z in enumerate(zs):
            out[j] = self._plane_rows(z, lo, hi)[ys][..., sel["x"]]
        return out[0] if isinstance(picked, int) else out               # an int drops its axis


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    urls = list(src.urls)
    if not urls:
        raise ValueError("this snippet takes the urls of the files of the array, one file per z plane, in the order "
                         "of the planes; the binding has none")
    other = [f"{_said(u)} (url {k + 1})" for k, u in enumerate(urls) if "::" in u]
    if other:
        raise ValueError(f"{len(other)} of the binding's {len(urls)} urls {'is' if len(other) == 1 else 'are'} a "
                         f"zip member or a glob (`::`): {_some(other)}. This snippet reads plain file urls, one "
                         "file per z plane in the binding's order, and expands nothing: the order of what a glob "
                         "matches is by name, not the binding's")
    first: dict[str, int] = {}
    twice = [f"{_said(u)} (urls {first[u] + 1} and {k + 1})" for k, u in enumerate(urls)
             if first.setdefault(u, k) != k]
    if twice:
        raise ValueError(f"{len(twice)} of the binding's {len(urls)} urls {'is' if len(twice) == 1 else 'are'} "
                         f"there a second time: {_some(twice)}. Each url is one z plane, so a file bound twice "
                         "is the same image twice; bind each file once")
    count, y_first, y_last = p.get("count"), p.get("y_first"), p.get("y_last")
    for what, value, least in (("count", count, 1), ("y_first", y_first, 0), ("y_last", y_last, 0)):
        if value is not None and (not _whole(value) or value < least):
            raise ValueError(f"params.{what} must be a whole number, at least {least}, got {value!r}")
    if count is not None and len(urls) != count:
        raise ValueError(f"the binding has {len(urls)} urls ({_said(urls[0])} .. {_said(urls[-1])}), not "
                         f"params.count {count}: each url is one file and one z plane, so the list is not the "
                         "complete listing that count was taken from, or count is wrong")
    return _Planes(io, urls, y_first, y_last)
