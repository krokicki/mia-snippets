"""Small grey TIFF stacks chosen by glob from the members of a zip, tiled side by side into one montage volume.
The zip is whatever `io` can open or fetch: a plain URL, or a member of another zip (a zip nested in the
dataset's zip).

Each url names one zip (`<zip url>` or `<outer zip url>::<inner zip member>`); `params.glob` picks the TIFFs
inside it. Every TIFF is one object: a grey z stack of P pages (h, w), the same P, h, w and dtype in all of
them. Object k (in url order, then member name order) is tile k of a grid of `columns` tiles a row, filled row
by row; the array is `zyx` (P, rows * h, columns * w), or `yx` when the files have one page. z is the files'
own z. Tiles after the last object are 0.

`open_array` reads each zip's directory and the first TIFF's header; `read` inflates and decodes only the
files whose tiles the region touches, and of those only the pages asked for.
"""
from collections import Counter
from fnmatch import fnmatchcase
from io import BytesIO
from math import isqrt
from zipfile import ZipFile

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

STACK_AXES = "ZQI"      # tifffile's letters for a run of pages that this snippet reads as z: depth (ImageJ, OME),
#                         and the two it gives pages no metadata names
SIDECARS = "__MACOSX/"  # macOS zips repeat every member here as an AppleDouble file of the same name; never an image
OFFERED = 40            # folders an error lists before it cuts the list


class _Montage:
    def __init__(self, files: list[tuple[ZipFile, str, str]], columns: int | None, access: str):
        self._files = files                     # (open zip, its url, member name), one per tile
        n = len(files)
        with tifffile.TiffFile(BytesIO(self._bytes(0))) as tif:
            self._pages, self._tile, self.dtype = _layout(tif, self._name(0))   # every file must match the first
        self._cols = min(columns, n) if columns else isqrt(n - 1) + 1           # default: the smallest square
        self._rows = -(-n // self._cols)
        h, w = self._tile
        self.axes = "zyx" if self._pages > 1 else "yx"
        self.shape = ((self._pages,) if self._pages > 1 else ()) + (self._rows * h, self._cols * w)
        self.voxel_size_nm = None       # not read from the files: see the README
        self.access = access

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region names {sorted(set(region) - set(self.axes))}, but the axes are {self.axes!r}")
        h, w = self._tile
        sel = {"z": region.get("z", slice(None)) if "z" in self.axes else 0,
               "y": region.get("y", slice(None)), "x": region.get("x", slice(None))}
        size = {"z": self._pages, "y": self._rows * h, "x": self._cols * w}
        # each axis as the indices it picks, in the order asked for (an int out of range raises, as numpy does)
        picked = {a: np.arange(size[a])[s] if isinstance(s, slice) else np.array([range(size[a])[s]])
                  for a, s in sel.items()}
        drop = tuple(0 if not isinstance(sel[a], slice) else slice(None) for a in "zyx")
        if any(len(p) == 0 for p in picked.values()):
            return np.empty(tuple(len(picked[a]) for a in "zyx"), self.dtype)[drop]
        pages = sorted({int(z) for z in picked["z"]})
        r0, r1 = int(picked["y"].min()) // h, int(picked["y"].max()) // h      # the tile rows and columns the
        c0, c1 = int(picked["x"].min()) // w, int(picked["x"].max()) // w      # region's bounding box touches
        block = np.zeros((len(pages), (r1 - r0 + 1) * h, (c1 - c0 + 1) * w), self.dtype)
        for r in range(r0, r1 + 1):
            for c in range(c0, c1 + 1):
                k = r * self._cols + c
                if k < len(self._files):        # the tiles after the last object stay 0
                    block[:, (r - r0) * h:(r - r0 + 1) * h, (c - c0) * w:(c - c0 + 1) * w] = self._object(k, pages)
        out = block[np.ix_([pages.index(int(z)) for z in picked["z"]], picked["y"] - r0 * h, picked["x"] - c0 * w)]
        return out[drop]

    def _name(self, k: int) -> str:
        return f"{self._files[k][1]}::{self._files[k][2]}"

    def _bytes(self, k: int) -> bytes:
        return self._files[k][0].read(self._files[k][2])    # zipfile inflates the member and checks its CRC

    def _object(self, k: int, pages: list[int]) -> np.ndarray:
        """The `pages` of file k as (len(pages), h, w), the file's layout checked against the first file's."""
        with tifffile.TiffFile(BytesIO(self._bytes(k))) as tif:
            got = _layout(tif, self._name(k))
            if got != (self._pages, self._tile, self.dtype):
                raise ValueError(f"{self._name(k)}: {got[0]} page(s) of {got[1]} {got[2]} differ from the first "
                                 f"file's {self._pages} page(s) of {self._tile} {self.dtype}; all files of one "
                                 "array must agree (narrow params.glob to the files that do)")
            return np.stack([tif.asarray(key=z, series=0) for z in pages])


def _layout(tif: tifffile.TiffFile, name: str) -> tuple[int, tuple[int, int], np.dtype]:
    """(pages, (height, width), dtype in native byte order) of a grey stack; any other TIFF raises, saying what
    it is."""
    s = tif.series[0]
    kept = [(a, n) for a, n in zip(s.axes, s.shape) if n > 1 or a in "YX"]     # size-1 axes say nothing
    axes = "".join(a for a, _ in kept)
    if axes == "YX":
        pages = 1
    elif len(axes) == 3 and axes[1:] == "YX" and axes[0] in STACK_AXES:
        pages = kept[0][1]
    else:
        raise ValueError(f"{name}: tifffile axes {s.axes!r} {tuple(s.shape)}; this snippet reads grey stacks only "
                         "(one sample per pixel, pages along z: YX or ZYX), not channels, time or colour")
    if s.is_truncated or len(s.pages) != pages:
        raise ValueError(f"{name}: {pages} planes behind {len(s.pages)} page(s); this snippet reads one page "
                         "per plane")
    return pages, (kept[-2][1], kept[-1][1]), np.dtype(s.dtype).newbyteorder("=")


def _open_zip(url: str, io: IO) -> tuple[ZipFile, bool]:
    """The zip at `url` and whether it was staged whole: read by range when it can be (a plain URL, a stored
    member of an outer zip), else fetched (a deflated member of an outer zip, a server without Range)."""
    try:
        return ZipFile(io.open(url)), False
    except NeedsFetch:
        return ZipFile(io.fetch(url)), True


def _offered(z: ZipFile) -> str:
    """What a zip holds, for an error that asks for another glob: each folder with its files counted by suffix."""
    folders: dict[str, Counter] = {}
    for n in z.namelist():
        if n.endswith("/") or n.startswith(SIDECARS):
            continue
        folder, _, base = n.rpartition("/")
        suffix = "." + base.rpartition(".")[2].lower() if "." in base.lstrip(".") else "no suffix"
        folders.setdefault(folder + "/" if folder else "", Counter())[suffix] += 1
    lines = [f"{f or '(top level)'} ({', '.join(f'{c} {s}' for s, c in sorted(k.items()))})"
             for f, k in sorted(folders.items())]
    return "; ".join(lines[:OFFERED]) + (f"; ... ({len(lines) - OFFERED} more folders)" if len(lines) > OFFERED else "")


def open_array(src: Source, io: IO) -> Array:
    glob, columns = src.params.get("glob"), src.params.get("columns")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'CD45.1/All_3D/*.tif', got {glob!r}")
    if columns is not None and (isinstance(columns, bool) or not isinstance(columns, int) or columns < 1):
        raise ValueError(f"params.columns must be a whole number of tiles per row, 1 or more, got {columns!r}")
    if not src.urls:
        raise ValueError("no urls: each url names one zip that holds the TIFFs")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the TIFFs (at most one '::'); the pattern "
                             "for the TIFFs inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    files: list[tuple[ZipFile, str, str]] = []
    staged = []
    for url in urls:
        z, whole = _open_zip(url, io)
        staged.append(whole)
        if glob is None:
            raise ValueError("params.glob is missing: a member name pattern for the TIFFs of one array, anchored "
                             f"at their folder ('<folder>/*.tif'). {url} holds: {_offered(z)}")
        names = sorted(n for n in z.namelist()
                       if not n.endswith("/") and not n.startswith(SIDECARS) and fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; it holds: {_offered(z)}")
        files += [(z, url, n) for n in names]
    # staged whole: every read is local. Read by range: a region costs the ranges of the files it touches
    return _Montage(files, columns, "file" if all(staged) else "chunk")
