"""One colour-rendered instance mask PNG per file (8-bit RGBA with an opaque alpha, or 8-bit RGB), from plain URLs,
zip members or files chosen by glob, stacked along z. Such a file is a picture of a label image: every object is
drawn in a colour of its own, chosen file by file (a colour ramp over the file's ids, for example), on a background
that has a colour too and need not be black. So no colour table fits a set of files, and the background is not
known from the pixels: the binding names it (`params.background`, an [r, g, b] colour) and it reads as 0.

The ids are made per file. With `ids: colour` (the default) every other colour of a file is one id; with
`ids: region` every connected region of one such colour is, for files in which a colour is used for several
objects. Ids are numbered from 1 in the order of each id's first pixel (top row first, left to right). The array
is one integer plane per file (`yx` / `zyx`) and never the R, G, B, alpha samples.

`open_array` reads the first file's header only (a binding without `background` has it decode that file and raise
with the colours it holds); `read` fetches and decodes the files it needs, one file per z plane, and numbers the
whole plane, because an id depends on the ids before it. A file that does not hold the background colour raises
with the colours it does hold: a wrong background is never read as one more object.
"""
import struct

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEADER = 33                         # the signature (8 bytes) and the IHDR chunk (length 4, type 4, data 13, CRC 4)
SAMPLES = {2: 3, 6: 4}              # IHDR colour type -> samples per pixel: RGB, RGBA
IDS = ("colour", "region")          # params.ids: what one id is
CONNECTIVITY = (4, 8)               # params.connectivity: neighbours across an edge, or across an edge or a corner
SHOWN = 32                          # colours named in an error, the most frequent first
ALPHAS = 8                          # alpha values named in the error for a mask that is not opaque


def _background(value: object) -> int | None:
    """params.background as r << 16 | g << 8 | b; None when the binding gives none."""
    if value is None:
        return None
    if (not isinstance(value, (list, tuple)) or len(value) != 3
            or any(type(v) is not int or not 0 <= v <= 255 for v in value)):
        raise ValueError(f"params.background must be one colour as [r, g, b], three integers 0..255 (three also "
                         f"for files with alpha), got {value!r}")
    return value[0] << 16 | value[1] << 8 | value[2]


def _ids(value: object) -> str:
    if value is None:
        return "colour"
    if value not in IDS:
        raise ValueError(f"params.ids must be 'colour' (every colour of a file but the background is one id; the "
                         f"default) or 'region' (every connected region of one such colour is), got {value!r}")
    return str(value)


def _connectivity(value: object, ids: str) -> int:
    if value is None:
        return 4
    if ids != "region":
        raise ValueError(f"params.connectivity says which pixels of one colour form one region and applies with "
                         f"ids: region only; ids is {ids!r}, where an id is a colour wherever its pixels lie")
    if type(value) is not int or value not in CONNECTIVITY:
        raise ValueError(f"params.connectivity must be 4 (pixels of one colour that share an edge are one region; "
                         f"the default) or 8 (those that share an edge or a corner), got {value!r}")
    return value


def _plane_shape(head: bytes, url: str) -> tuple[int, int]:
    """(height, width) from the first HEADER bytes of an 8-bit RGB or RGBA PNG; any other file raises."""
    if head[:8] != PNG:
        raise ValueError(f"{url}: not a PNG file: header={head[:8]!r}")
    if len(head) < HEADER or head[8:16] != b"\x00\x00\x00\rIHDR":
        raise ValueError(f"{url}: PNG does not start with a 13-byte IHDR chunk")
    width, height, depth, colour = struct.unpack(">IIBB", head[16:26])
    if colour not in SAMPLES or depth != 8:
        raise ValueError(f"{url}: PNG colour type {colour}, bit depth {depth}; this snippet reads 8-bit RGBA "
                         "(colour type 6) and 8-bit RGB (colour type 2) colour-rendered instance masks only. A "
                         "greyscale or palette mask stores one value per pixel, which is not what this snippet "
                         "numbers")
    return height, width


def _packed(a: np.ndarray, url: str) -> np.ndarray:
    """(Y, X, 3 or 4) uint8 samples as (Y, X) uint32 colours, r << 16 | g << 8 | b. An alpha sample must be opaque
    everywhere: what a transparent pixel of a mask means is not known here."""
    if a.shape[2] == 4:
        alpha = a[:, :, 3]
        if int(alpha.min()) != 255:
            values, counts = np.unique(alpha, return_counts=True)
            named = ", ".join(f"{int(v)} ({int(n)} px)" for v, n in zip(values[:ALPHAS], counts[:ALPHAS]))
            more = f" and {len(values) - ALPHAS} more" if len(values) > ALPHAS else ""
            raise ValueError(f"{url}: the alpha sample is not 255 everywhere: {named}{more}. This snippet reads "
                             "opaque colour-rendered masks; it does not decide whether a transparent pixel is "
                             "background")
    c = a[:, :, 0].astype(np.uint32) << 16
    c |= a[:, :, 1].astype(np.uint32) << 8
    c |= a[:, :, 2]
    return c


def _runs(c: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The runs of one colour along the rows of (Y, X) colours, in raster order: each run's colour and its
    length. A mask of flat objects has few runs, so what follows works on them and not on every pixel."""
    start = np.ones(c.shape, bool)
    start[:, 1:] = c[:, 1:] != c[:, :-1]
    at = np.flatnonzero(start.ravel())
    return c.ravel()[at], np.diff(at, append=c.size)


def _counted(c: np.ndarray) -> str:
    """The colours of a plane with their pixel counts, the most frequent first, for an error message."""
    colours, lengths = _runs(c)
    values, inverse = np.unique(colours, return_inverse=True)
    counts = np.bincount(inverse, weights=lengths).astype(np.int64)
    order = np.argsort(-counts, kind="stable")[:SHOWN]
    named = ", ".join(f"[{int(v) >> 16}, {int(v) >> 8 & 255}, {int(v) & 255}] ({int(n)} px)"
                      for v, n in zip(values[order], counts[order]))
    more = f" and {len(values) - SHOWN} more" if len(values) > SHOWN else ""
    return f"{len(values)} colour(s): {named}{more}"


def _by_colour(c: np.ndarray, background: int) -> np.ndarray:
    """(Y, X) colours as (Y, X) uint32 ids: the background colour is 0 and every other colour one id, 1, 2, ... in
    the order of the colours' first pixels (row by row, left to right)."""
    colours, lengths = _runs(c)
    values, first, inverse = np.unique(colours, return_index=True, return_inverse=True)
    objects = values != background
    order = np.argsort(first, kind="stable")                # the colours in the order of their first runs
    order = order[objects[order]]
    ids = np.zeros(len(values), np.uint32)
    ids[order] = np.arange(1, len(order) + 1, dtype=np.uint32)
    return np.repeat(ids[inverse], lengths).reshape(c.shape)


def _by_region(c: np.ndarray, background: int, connectivity: int) -> np.ndarray:
    """(Y, X) colours as (Y, X) uint32 ids: the background colour is 0 and each connected region of one other
    colour gets an id of its own, 1, 2, ... in the order of the regions' first pixels (row by row, left to right).

    Runs of one colour along a row are the nodes; a run is joined to each run of the same colour that it touches
    in the row below (directly below, and diagonally below for connectivity 8), by union-find over the distinct
    run pairs, each tree rooted at its first run."""
    height, width = c.shape
    out = np.zeros((height, width), np.uint32)
    fg = c != background
    start = fg.copy()                               # the first pixel of each run
    start[:, 1:] &= c[:, 1:] != c[:, :-1]
    n = int(np.count_nonzero(start))
    if n == 0:
        return out
    run = (np.cumsum(start.ravel(), dtype=np.int64) - 1).reshape(height, width)    # meaningful where fg

    def joined(upper: tuple[slice, slice], lower: tuple[slice, slice]) -> np.ndarray:
        same = fg[upper] & (c[upper] == c[lower])
        return np.unique(run[upper][same] * n + run[lower][same])      # upper run < lower run

    whole, top, bottom = slice(None), slice(None, -1), slice(1, None)
    pairs = [joined((top, whole), (bottom, whole))]
    if connectivity == 8:
        pairs.append(joined((top, top), (bottom, bottom)))             # down and to the right
        pairs.append(joined((top, bottom), (bottom, top)))             # down and to the left
    edges = np.unique(np.concatenate(pairs))

    parent = list(range(n))
    for i, j in zip((edges // n).tolist(), (edges % n).tolist()):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        while parent[j] != j:
            parent[j] = parent[parent[j]]
            j = parent[j]
        if i < j:
            parent[j] = i
        elif j < i:
            parent[i] = j
    root = np.asarray(parent, np.int64)
    while True:                                     # every run to its tree's root
        up = root[root]
        if np.array_equal(up, root):
            break
        root = up
    ids = np.cumsum(root == np.arange(n), dtype=np.uint32)[root]       # roots numbered in run order, from 1
    out[fg] = ids[run[fg]]
    return out


class _InstancePlanes:
    def __init__(self, io: IO, urls: list[str], background: int | None, ids: str, connectivity: int):
        self._io, self._urls = io, urls
        self._ids, self._connectivity = ids, connectivity
        self._last: tuple[int, np.ndarray] | None = None        # the last file decoded, as ids
        self._plane_shape = _plane_shape(self._head(urls[0]), urls[0])     # every file must match
        if background is None:
            raise ValueError(self._no_background())
        self._background = background
        self.dtype = np.dtype(np.uint32)        # the number of ids is not known before a file is read
        self.axes = "zyx" if len(urls) > 1 else "yx"
        self.shape = ((len(urls),) if len(urls) > 1 else ()) + self._plane_shape
        self.access = "plane"           # one file per z plane: any region of it costs the whole file, and an
        self.voxel_size_nm = None       # id is known only once the whole plane is numbered

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in "yx")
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
        """File k as (Y, X) instance ids."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        url = self._urls[k]
        c = self._colours(k)
        if not (c == self._background).any():
            b = self._background
            raise ValueError(f"{url}: no pixel has the background colour [{b >> 16}, {b >> 8 & 255}, {b & 255}] "
                             f"(params.background), so every pixel would be read as an object. The file holds "
                             f"{_counted(c)}")
        ids = (_by_colour(c, self._background) if self._ids == "colour"
               else _by_region(c, self._background, self._connectivity))
        self._last = (k, ids)
        return ids

    def _colours(self, k: int) -> np.ndarray:
        """File k decoded, as (Y, X) packed colours."""
        url = self._urls[k]
        try:
            with self._io.open(url) as fh:
                data = fh.read()
        except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
            data = self._io.fetch(url).read_bytes()
        shape = _plane_shape(data[:HEADER], url)
        if shape != self._plane_shape:
            raise ValueError(f"{url}: {shape} differs from the first file's {self._plane_shape} (y, x); all "
                             "files of one array must agree")
        a = np.asarray(imagecodecs.png_decode(data))
        if a.ndim != 3 or a.shape[:2] != shape or a.shape[2] not in (3, 4) or a.dtype != np.uint8:
            raise ValueError(f"{url}: decoded to {a.dtype} {a.shape}, not uint8 {shape} with 3 or 4 samples as "
                             "its header says")
        return _packed(a, url)

    def _no_background(self) -> str:
        """The error of a binding without `background`: what the first file offers."""
        return (f"params.background is missing: the colour of the pixels that belong to no object, as [r, g, b]; "
                f"it is read as 0 and every other colour of a file as an object. The first of the "
                f"{len(self._urls)} file(s), {self._urls[0]}, holds {_counted(self._colours(0))}. Other files "
                "may hold other colours; a file without the background colour raises at read and names its own")

    def _head(self, url: str) -> bytes:
        try:
            with self._io.open(url) as fh:
                return fh.read(HEADER)
        except NeedsFetch:
            with self._io.fetch(url).open("rb") as fh:
                return fh.read(HEADER)


def _expand(urls: tuple[str, ...], io: IO) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching files, sorted by name; other urls
    pass through. Binding order is kept across urls."""
    out = [u for url in urls for u in io.expand(url)]
    if not out:
        raise ValueError("the urls name no file")
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return out


def open_array(src: Source, io: IO) -> Array:
    ids = _ids(src.params.get("ids"))
    connectivity = _connectivity(src.params.get("connectivity"), ids)
    background = _background(src.params.get("background"))
    return _InstancePlanes(io, _expand(src.urls, io), background, ids, connectivity)
