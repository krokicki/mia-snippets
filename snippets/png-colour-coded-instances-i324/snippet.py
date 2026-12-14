"""One colour-coded instance mask PNG per file (8-bit RGBA with an opaque alpha, or 8-bit RGB), from plain URLs,
zip members or files chosen by glob, stacked along z. In such a mask every object is filled with one of a few
colours, chosen so that objects that touch differ, and the same colour is used again for objects that do not
touch: a colour is not an id. The ids are the connected regions of one colour: within each file, every region of
equally coloured, non-black pixels gets its own id, numbered from 1 in the order of each region's first pixel
(top row first, left to right). Black is 0. The array is one integer plane per file (`yx` / `zyx`) and never the
R, G, B, alpha samples.

`open_array` reads the first file's header only; `read` fetches and decodes the files it needs, one file per z
plane, and labels the whole plane, because a region's id depends on the regions before it.
"""
import struct

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEADER = 33                         # the signature (8 bytes) and the IHDR chunk (length 4, type 4, data 13, CRC 4)
SAMPLES = {2: 3, 6: 4}              # IHDR colour type -> samples per pixel: RGB, RGBA
CONNECTIVITY = (4, 8)               # params.connectivity: neighbours across an edge, or across an edge or a corner
SHOWN = 8                           # alpha values named in the error for a mask that is not opaque


def _connectivity(value: object) -> int:
    if value is None:
        return 4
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
                         "(colour type 6) and 8-bit RGB (colour type 2) colour-coded instance masks only. A "
                         "greyscale or palette mask stores one value per pixel, which is not what this snippet "
                         "labels")
    return height, width


def _colours(a: np.ndarray, url: str) -> np.ndarray:
    """(Y, X, 3 or 4) uint8 samples as (Y, X) uint32 colours, r << 16 | g << 8 | b, so black is 0. An alpha sample
    must be opaque everywhere: what a transparent pixel of a mask means is not known here."""
    if a.shape[2] == 4:
        alpha = a[:, :, 3]
        if int(alpha.min()) != 255:
            values, counts = np.unique(alpha, return_counts=True)
            named = ", ".join(f"{int(v)} ({int(n)} px)" for v, n in zip(values[:SHOWN], counts[:SHOWN]))
            more = f" and {len(values) - SHOWN} more" if len(values) > SHOWN else ""
            raise ValueError(f"{url}: the alpha sample is not 255 everywhere: {named}{more}. This snippet reads "
                             "opaque colour-coded masks; it does not decide whether a transparent pixel is "
                             "background")
    c = a[:, :, 0].astype(np.uint32) << 16
    c |= a[:, :, 1].astype(np.uint32) << 8
    c |= a[:, :, 2]
    return c


def _label(c: np.ndarray, connectivity: int) -> np.ndarray:
    """(Y, X) colours, 0 the background, as (Y, X) uint32 ids: each connected region of one nonzero colour gets
    an id of its own, 1, 2, ... in the order of the regions' first pixels (row by row, left to right).

    Runs of one colour along a row are the nodes; a run is joined to each run of the same colour that it touches
    in the row below (directly below, and diagonally below for connectivity 8), by union-find over the distinct
    run pairs, each tree rooted at its first run."""
    height, width = c.shape
    out = np.zeros((height, width), np.uint32)
    fg = c != 0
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
    def __init__(self, io: IO, urls: list[str], connectivity: int):
        self._io, self._urls, self._connectivity = io, urls, connectivity
        self._last: tuple[int, np.ndarray] | None = None        # the last file decoded, as ids
        self._plane_shape = _plane_shape(self._head(urls[0]), urls[0])     # every file must match
        self.dtype = np.dtype(np.uint32)        # the number of regions is not known before a file is read
        self.axes = "zyx" if len(urls) > 1 else "yx"
        self.shape = ((len(urls),) if len(urls) > 1 else ()) + self._plane_shape
        self.access = "plane"           # one file per z plane: any region of it costs the whole file, and a
        self.voxel_size_nm = None       # region's id is known only once the whole plane is labelled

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
        ids = _label(_colours(a, url), self._connectivity)
        self._last = (k, ids)
        return ids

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
    connectivity = _connectivity(src.params.get("connectivity"))
    return _InstancePlanes(io, _expand(src.urls, io), connectivity)
