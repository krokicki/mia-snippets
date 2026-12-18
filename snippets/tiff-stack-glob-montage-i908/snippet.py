"""Small grey TIFF stacks, one patch per file, chosen by glob over an HTTP directory index (`<dir url>/::<glob>`),
over a zip's members, or named one by one, and tiled side by side into one montage volume.

Every file is one object: a grey z stack of P pages of (h, w), the same P, h, w and dtype in all of them, as
tifffile writes a 3D array (a "shaped" TIFF, `{"shape": [16, 64, 64]}`, one page per plane) or as an ImageJ or
OME z stack. The files of one array do not share an axis: file k (in url order, then name order) is tile k of a
grid of `columns` tiles a row, filled row by row. The array is `zyx` (P, rows * h, columns * w), or `yx` when
the files have one page. z is the files' own z. Tiles after the last file are 0.

`open_array` lists the files and reads the first one's header. `read` opens only the files whose tiles the
region touches, a few at once, checks each against the first, and decodes only the pages asked for.
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from math import isqrt
from typing import BinaryIO, Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-stack-glob-montage-i908"
STACK_AXES = "ZQI"      # tifffile's letters for a run of pages read as z: depth (ImageJ, OME), and the two it
#                         gives the pages of a shaped or plain multi-page TIFF, whose metadata names no axis
GLOB_CHARS = "*?["
WHOLE = 1 << 20         # a file this short is one block of io's range cache, one request however it is read:
#                         it is parsed from memory. A longer one is read by range, its IFDs and the pages asked for
PARALLEL = 4            # files a read opens at once
OFFERED = 40            # folders or suffixes an error lists before it cuts the list
S = TypeVar("S")
T = TypeVar("T")

_Layout = tuple[int, tuple[int, int], np.dtype]     # pages, (height, width), dtype in native byte order


class _Montage:
    def __init__(self, io: IO, urls: list[str], columns: int | None):
        self._io, self._urls = io, urls         # one file per tile
        n = len(urls)
        (self._pages, self._tile, self.dtype), _ = self._file(0, [])    # every file must match the first
        self._cols = min(columns, n) if columns else _columns(n)
        self._rows = -(-n // self._cols)
        h, w = self._tile
        self.axes = "zyx" if self._pages > 1 else "yx"
        self.shape = ((self._pages,) if self._pages > 1 else ()) + (self._rows * h, self._cols * w)
        self.voxel_size_nm = None       # not read from the files: see the README
        self.access = "chunk"           # a region costs the files whose tiles it touches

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
        tiles = [(r, c) for r in range(r0, r1 + 1) for c in range(c0, c1 + 1)
                 if r * self._cols + c < len(self._urls)]       # the tiles after the last file stay 0
        for (r, c), (_, planes) in zip(tiles, _together(lambda t: self._file(t[0] * self._cols + t[1], pages), tiles)):
            block[:, (r - r0) * h:(r - r0 + 1) * h, (c - c0) * w:(c - c0 + 1) * w] = planes
        out = block[np.ix_([pages.index(int(z)) for z in picked["z"]], picked["y"] - r0 * h, picked["x"] - c0 * w)]
        return out[drop]

    def _file(self, k: int, pages: list[int]) -> tuple[_Layout, np.ndarray]:
        """The layout of file k and its `pages` as (len(pages), h, w). File 0 gives the layout of the array; every
        other file is checked against it before any of its pages is decoded."""
        url = self._urls[k]
        tif, fh = _tiff(self._io, url)
        try:
            got = _layout(tif, url)
            if k and got != (self._pages, self._tile, self.dtype):
                raise ValueError(f"{url}: {got[0]} page(s) of {got[1]} {got[2]} differ from the first file's "
                                 f"{self._pages} page(s) of {self._tile} {self.dtype} ({self._urls[0]}). All "
                                 "files of one array agree in pages, height, width and dtype: bind the files of "
                                 "another kind as their own array, with a glob that matches them alone")
            series = tif.series[0]
            planes = [np.asarray(series.pages[z].asarray()).reshape(got[1]) for z in pages]
        finally:
            tif.close()
            if fh is not None:
                fh.close()
        return got, (np.stack(planes).astype(got[2], copy=False) if planes else np.empty((0,) + got[1], got[2]))


def _together(work: Callable[[S], T], items: list[S]) -> list[T]:
    """`work` on each item, several at once when there are several (every file is a request or two of its own, and
    io bounds those in flight); the results in the items' order."""
    if len(items) < 2:
        return [work(item) for item in items]
    with ThreadPoolExecutor(PARALLEL) as pool:
        return list(pool.map(work, items))


def _tiff(io: IO, url: str) -> tuple[tifffile.TiffFile, BinaryIO | None]:
    """The TIFF at `url` and the handle to close with it: parsed from memory when it is at most one block long,
    read by range when longer, staged whole where ranges won't do (a deflated zip member, a server without
    Range)."""
    fh: BinaryIO | None = None
    try:
        try:
            fh = io.open(url)
            size = fh.seek(0, 2)
            fh.seek(0)
            return tifffile.TiffFile(BytesIO(fh.read()) if size <= WHOLE else fh), fh
        except NeedsFetch:
            if fh is not None:
                fh.close()
            fh = None
            return tifffile.TiffFile(io.fetch(url)), None
    except tifffile.TiffFileError as e:
        if fh is not None:
            fh.close()
        raise ValueError(f"{url}: not a TIFF ({e}); {NAME} reads TIFF stacks only, so the glob must match "
                         "nothing else (end it with the files' suffix)") from e


def _layout(tif: tifffile.TiffFile, url: str) -> _Layout:
    """(pages, (height, width), dtype in native byte order) of a grey stack stored one page per plane; any other
    TIFF raises, saying what it is."""
    if len(tif.series) != 1:
        raise ValueError(f"{url}: {len(tif.series)} series ("
                         + ", ".join(f"{t.axes} {tuple(t.shape)}" for t in tif.series[:8])
                         + f"); {NAME} reads files of one series, so that no image of a file is passed over")
    s = tif.series[0]
    kept = [(a, n) for a, n in zip(s.axes, s.shape) if n > 1 or a in "YX"]     # size-1 axes say nothing
    axes = "".join(a for a, _ in kept)
    if axes == "YX":
        pages = 1
    elif len(axes) == 3 and axes[1:] == "YX" and axes[0] in STACK_AXES:
        pages = kept[0][1]
    else:
        raise ValueError(f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)}; {NAME} reads grey z stacks only (one "
                         "sample per pixel and one run of pages along z: YX, ZYX, or the QYX and IYX of a shaped "
                         "or plain multi-page TIFF), not channels, time, colour or a 4D shape")
    if s.is_truncated or len(s.pages) != pages or any(p is None for p in s.pages):
        raise ValueError(f"{url}: {pages} planes behind {len(s.pages)} page(s); {NAME} reads one page per plane")
    return pages, (kept[-2][1], kept[-1][1]), np.dtype(s.dtype).newbyteorder("=")


def _columns(n: int) -> int:
    """Tiles per row for n files when the binding names none: the smallest number from ceil(sqrt(n)) to twice
    that which divides n, so that no tile is fill (16 for 128 files: 8 rows of 16); ceil(sqrt(n)), the smallest
    square that holds them, when none does."""
    side = isqrt(n - 1) + 1
    return next((c for c in range(side, 2 * side + 1) if n % c == 0), side)


def _split(url: str) -> tuple[str, str | None]:
    """(container or file url, the member or glob after `::`; None for a plain url)."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _offered(io: IO, container: str) -> str:
    """What a directory index or a zip holds, for an error that asks for another url: its subfolders, and its
    files counted by suffix with the first and last name of each kind."""
    names = io.list(container)
    folders = sorted(n for n in names if n.endswith("/"))
    kinds: dict[str, list[str]] = {}
    for n in sorted(n for n in names if not n.endswith("/")):
        folder, _, base = n.rpartition("/")         # a zip's members carry their folders; an index has none
        suffix = "." + base.rpartition(".")[2].lower() if "." in base.lstrip(".") else "no suffix"
        kinds.setdefault(f"{folder}/ {suffix}" if folder else suffix, []).append(n)
    files = [f"{len(found)} {kind} ({found[0]}" + (f" ... {found[-1]})" if len(found) > 1 else ")")
             for kind, found in sorted(kinds.items())]
    parts = ([f"folders {', '.join(folders[:OFFERED])}" + (f", ... ({len(folders)} in all)"
                                                           if len(folders) > OFFERED else "")] if folders else [])
    parts += files[:OFFERED] + ([f"... ({len(files)} kinds of file in all)"] if len(files) > OFFERED else [])
    return "; ".join(parts) or "nothing"


def _files(src: Source, io: IO) -> list[str]:
    """The urls of the files, one per tile: each glob url as its matches sorted by name, the urls in binding
    order."""
    if not src.urls:
        raise ValueError(f"{NAME} needs at least one url: a file, or '<dir url>/::<glob>' for the files of a folder")
    files: list[str] = []
    for url in src.urls:
        container, member = _split(url)
        if member is None and url.endswith("/"):
            raise ValueError(f"{url} is a folder: name its files with a glob over their names, '{url}::<glob>' (e.g. "
                             f"'{url}::*_BF.tiff'). It holds: {_offered(io, url)}")
        if member is not None and any(ch in member for ch in GLOB_CHARS):
            try:
                files += io.expand(url)
            except ValueError as e:     # io.expand's "no member ... matches": say what there is to match
                raise ValueError(f"{e}. {container} holds: {_offered(io, container)}") from e
        else:
            files.append(url)
    if len(set(files)) != len(files):
        twice = [u for u, c in Counter(files).items() if c > 1]
        raise ValueError(f"the urls (after glob expansion) name {len(twice)} file(s) twice, e.g. {twice[0]}; "
                         "every file is one tile")
    return files


def open_array(src: Source, io: IO) -> Array:
    columns = src.params.get("columns")
    if columns is not None and (isinstance(columns, bool) or not isinstance(columns, int) or columns < 1):
        raise ValueError(f"params.columns must be a whole number of tiles per row, 1 or more, got {columns!r}")
    return _Montage(io, _files(src, io), columns)
