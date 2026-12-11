"""A label only: centre line tracings in SWC files (text; `id type x y z radius parent` lines, x and y in pixels of
an image, parent -1 at a root), one file per image, drawn on the pixel grid of the image with the same file name.

`urls` name the images and the tracings together, as files or globs, in any order: a file whose name ends `.swc`
is a tracing, every other file an image (JPEG, PNG or TIFF, read for its header only: no pixel of it). The array
has one plane per image, in the order of the image urls, and plane k holds the tracing whose name without folder
and extension is that of image k (`Images- MAX/07.jpg` and `Labels- tracing/07.swc`). A node (x, y) marks the pixel
(row floor(y), column floor(x)): pixel i spans [i, i + 1), so a whole number is where a pixel begins. With `edges`,
every pixel that the straight line from a node to its parent passes through is marked too. A pixel holds the number of the
tree its node belongs to (the nodes joined to one another through their parents, numbered from 1 in the order in
which the file first names them), or 1 with `ids: file`; every other pixel is 0. z of a node is not read: the
plane is the tracing seen along z.

`open_array` reads the listing the globs need and the first image's header. `read` fetches, for each plane it is
asked for, that plane's image header and SWC file, and refuses a node outside the grid.
"""
import math
import struct
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

IDS = ("tree", "file")
JPEG, PNG = b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n"
TIFF = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")             # TIFF and BigTIFF, little and big endian
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}     # JPEG frame headers; C4, C8 and CC are tables
HEAD = 1 << 16                  # bytes of an image read first: a JPEG's frame header lies behind its APP segments
MAX_ID = int(np.iinfo(np.uint16).max)
SHOWN = 20                      # entries listed in an error at most
Index = int | slice


def _name(url: str) -> str:
    """The file name of a url or of a zip member, without its folder (and without a plain url's query)."""
    name = url[url.rfind("/") + 1:]
    if "::" in name:
        return name.split("::", 1)[1]
    return name if "::" in url else name.split("?", 1)[0]


def _stem(url: str) -> str:
    """The file name without its last extension: what a tracing and its image share."""
    name = _name(url)
    head, dot, _ = name.rpartition(".")
    return head if dot and head else name


def _some(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    """(rows, columns) from the frame header of a JPEG, or None when `data` ends before it."""
    pos = 2
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xFF:                                          # a fill byte before the marker
            pos += 1
        elif marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:      # markers without a length
            pos += 2
        elif marker in SOF:
            if pos + 9 > len(data):
                return None
            return int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big")
        elif marker == 0xDA:                                        # scan data: no frame header came before it
            break
        else:
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    return None


def _size(fh: BinaryIO, url: str) -> tuple[int, int]:
    """(rows, columns) from the header of an open image: a JPEG's frame header, a PNG's IHDR, a TIFF's first page."""
    head = fh.read(HEAD)
    size: tuple[int, int] | None = None
    if head[:3] == JPEG:
        size = _jpeg_size(head) or _jpeg_size(head + fh.read())
    elif head[:8] == PNG and head[12:16] == b"IHDR" and len(head) >= 24:
        columns, rows = struct.unpack(">II", head[16:24])
        size = (rows, columns)
    elif head[:4] in TIFF:
        fh.seek(0)
        with tifffile.TiffFile(fh) as tif:
            page = tif.pages[0]
            size = (int(page.imagelength), int(page.imagewidth))
    else:
        raise ValueError(f"{url}: neither a JPEG, a PNG nor a TIFF (it starts {head[:8]!r}), so it gives no "
                         "pixel grid to draw a tracing on. Every url whose name does not end .swc is read as "
                         "the image of the tracing with the same name")
    if size is None or size[0] < 1 or size[1] < 1:
        raise ValueError(f"{url}: no image size in its header (found {size})")
    return size


def _grid(io: IO, url: str) -> tuple[int, int]:
    """(rows, columns) of an image, from its header; no pixel is decoded."""
    try:
        with io.open(url) as fh:
            return _size(fh, url)
    except NeedsFetch:          # a deflated zip member, a server without Range: stage the whole file
        with open(io.fetch(url), "rb") as fh:
            return _size(fh, url)


def _swc(data: bytes, url: str) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[int]]:
    """One SWC file as (x, y of each node (n, 2); edges as (child, parent) node indices (m, 2); the tree number of
    each node, from 1; the line each node is first on). `#` lines are comments. A node id on a second line at the
    same x, y is the same node with another parent, as Vaa3D writes a node where two paths join."""
    text = data.decode("utf-8", "replace").lstrip("﻿")
    index: dict[int, int] = {}                  # node id -> its position among the nodes
    xy: list[tuple[float, float]] = []
    lines: list[int] = []
    links: list[tuple[int, int, int]] = []      # node position, the parent's id, line
    for n, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split()
        try:
            if len(fields) < 7:
                raise ValueError
            node, parent, x, y = int(fields[0]), int(fields[6]), float(fields[2]), float(fields[3])
            if not (math.isfinite(x) and math.isfinite(y)):
                raise ValueError
        except ValueError:
            raise ValueError(f"{url} line {n}: {line[:80]!r} is not an SWC node `id type x y z radius parent` (id "
                             "and parent whole numbers, x and y finite numbers)") from None
        k = index.get(node)
        if k is None:
            k = index[node] = len(xy)
            xy.append((x, y))
            lines.append(n)
        elif xy[k] != (x, y):
            raise ValueError(f"{url} line {n}: node id {node} is at ({x:g}, {y:g}) here and at ({xy[k][0]:g}, "
                             f"{xy[k][1]:g}) on line {lines[k]}. An id on two lines is read as one node with two "
                             "parents, which it is only at one place")
        if parent != -1:
            links.append((k, parent, n))
    if not xy:
        raise ValueError(f"{url}: no node line `id type x y z radius parent` in its {len(text)} characters (it "
                         f"starts {text[:60]!r}). A tracing without nodes is not drawn as an empty plane: leave "
                         "its image out of the urls")
    root = list(range(len(xy)))                 # union-find: the nodes joined through their parents are one tree

    def find(k: int) -> int:
        while root[k] != k:
            root[k] = root[root[k]]
            k = root[k]
        return k

    edges = np.empty((len(links), 2), np.int64)
    for i, (k, parent, n) in enumerate(links):
        if parent not in index:
            raise ValueError(f"{url} line {n}: parent {parent} is not a node id of the file")
        edges[i] = k, index[parent]
        a, b = find(k), find(index[parent])
        root[max(a, b)] = min(a, b)             # the earliest node of a tree stands for it
    first = [find(k) for k in range(len(xy))]
    number = {k: i for i, k in enumerate(sorted(set(first)), 1)}
    return np.array(xy, np.float64), edges, np.array([number[k] for k in first], np.int64), lines


def _crossed(a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The pixels that the straight segments a[k] -> b[k] pass through (positions in pixel units, pixel i spanning
    [i, i + 1) on each axis), as (segment index, pixel (m, 2)). A segment is cut where it crosses a pixel edge, and
    each piece lies in the pixel of its midpoint."""
    lo = np.floor(np.minimum(a, b)).astype(np.int64)
    hi = np.floor(np.maximum(a, b)).astype(np.int64)
    every = np.arange(len(a))
    segment, t = [every, every], [np.zeros(len(a)), np.ones(len(a))]
    for k in range(a.shape[1]):
        count = hi[:, k] - lo[:, k]                         # pixel edges crossed along this axis
        e = np.repeat(every, count)
        edge = lo[e, k] + 1 + np.arange(e.size) - np.repeat(np.cumsum(count) - count, count)
        segment.append(e)
        t.append((edge - a[e, k]) / (b[e, k] - a[e, k]))    # count > 0: the ends differ on this axis
    seg, cut = np.concatenate(segment), np.concatenate(t)
    order = np.lexsort((cut, seg))
    seg, cut = seg[order], cut[order]
    piece = seg[1:] == seg[:-1]
    e = seg[:-1][piece]
    middle = a[e] + ((cut[:-1][piece] + cut[1:][piece]) / 2)[:, None] * (b[e] - a[e])
    return e, np.clip(np.floor(middle).astype(np.int64), lo[e], hi[e])


class _Traces:
    """One plane per image: the number of each tree of the image's tracing at the pixels of its nodes (and
    edges); every other pixel 0."""
    access: str = "plane"       # a plane is one small text file and an image header
    dtype: np.dtype = np.dtype(np.uint16)
    voxel_size_nm: dict[str, float] | None = None       # an SWC file gives positions, in pixels here, and no size

    def __init__(self, io: IO, pairs: list[tuple[str, str]], edges: bool, by: str) -> None:
        self._io, self._pairs, self._edges, self._by = io, pairs, edges, by
        self._grid = _grid(io, pairs[0][0])
        self._marks: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}     # plane -> rows, columns, ids
        self.axes: str = ("z" if len(pairs) > 1 else "") + "yx"
        self.shape: tuple[int, ...] = ((len(pairs),) if len(pairs) > 1 else ()) + self._grid

    def read(self, region: dict[str, Index]) -> np.ndarray:
        place, sizes, kept = [], [], []
        for axis, n in zip("yx", self._grid):
            sel = region.get(axis, slice(None))
            to = np.full(n, -1, np.int64)               # array index -> index in the output, -1 when not read
            if isinstance(sel, slice):
                picked = np.arange(n)[sel]
                to[picked] = np.arange(picked.size)
                sizes.append(picked.size)
            else:
                to[range(n)[sel]] = 0                   # an int out of range raises IndexError, like numpy
                sizes.append(1)
            kept.append(isinstance(sel, slice))
            place.append(to)
        sel = region.get("z", slice(None)) if "z" in self.axes else 0
        planes = range(len(self._pairs))[sel]           # an int out of range raises IndexError, like numpy
        planes = planes if isinstance(sel, slice) else [planes]
        out = np.zeros([len(planes)] + sizes, self.dtype)
        for i, k in enumerate(planes):
            rows, columns, ids = self._plane(k)
            y, x = place[0][rows], place[1][columns]
            hit = (y >= 0) & (x >= 0)
            out[i, y[hit], x[hit]] = ids[hit]
        return out.reshape([n for n, keep in zip([len(planes)] + sizes, [isinstance(sel, slice)] + kept) if keep])

    def _plane(self, k: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """The marked pixels of plane k (rows, columns, ids), each pixel once: where two trees meet in a pixel
        the lower number keeps it."""
        if k not in self._marks:
            image, tracing = self._pairs[k]
            ny, nx = self._grid
            if k and _grid(self._io, image) != self._grid:
                raise ValueError(f"{image}: {_grid(self._io, image)} pixels (rows, columns), but the first image "
                                 f"{self._pairs[0][0]} has {self._grid}; the images of one array share a grid. "
                                 "Bind images of another size as another array")
            xy, edges, tree, lines = _swc(self._io.fetch(tracing).read_bytes(), tracing)
            pixel = np.floor(xy).astype(np.int64)       # pixel i spans [i, i + 1) on each axis
            outside = np.flatnonzero(((pixel < 0) | (pixel >= (nx, ny))).any(axis=1))
            if outside.size:
                j = int(outside[0])
                raise ValueError(
                    f"{tracing}: {outside.size} of its {len(xy)} nodes lie outside the {nx} x {ny} pixels (x, y) "
                    f"of {image}, the first on line {lines[j]} at x {xy[j][0]:g}, y {xy[j][1]:g}. Its nodes span x "
                    f"{xy[:, 0].min():g} to {xy[:, 0].max():g} and y {xy[:, 1].min():g} to {xy[:, 1].max():g}; the "
                    f"grid takes x from 0 to below {nx} and y from 0 to below {ny}. The tracing is not in pixels "
                    "of this image, or it is of another image")
            if int(tree.max()) > MAX_ID and self._by == "tree":
                raise ValueError(f"{tracing}: {int(tree.max())} trees, more than the {MAX_ID} ids of the uint16 "
                                 f"label; params.ids is one of {list(IDS)}, and file draws them all as 1")
            marked, ids = [pixel], [tree]
            if self._edges and len(edges):
                apart = edges[(pixel[edges[:, 0]] != pixel[edges[:, 1]]).any(axis=1)]
                e, crossed = _crossed(xy[apart[:, 0]], xy[apart[:, 1]])
                marked.append(crossed)
                ids.append(tree[apart[e, 0]])
            pixel, number = np.concatenate(marked), np.concatenate(ids)
            if self._by == "file":
                number = np.ones_like(number)
            flat = pixel[:, 1] * nx + pixel[:, 0]
            order = np.lexsort((number, flat))
            flat, number = flat[order], number[order]
            once = np.ones(flat.size, bool)
            once[1:] = flat[1:] != flat[:-1]
            self._marks[k] = (flat[once] // nx, flat[once] % nx, number[once].astype(self.dtype))
        return self._marks[k]


def open_array(src: Source, io: IO) -> Array:
    edges = src.params.get("edges", False)
    if not isinstance(edges, bool):
        raise ValueError(f"params.edges must be true or false, got {edges!r}: false (default) marks the pixels of "
                         "the nodes, true also those of the straight lines from each node to its parent")
    by = src.params.get("ids", "tree")
    if not isinstance(by, str) or by not in IDS:
        raise ValueError(f"params.ids must be one of {list(IDS)}, got {by!r}: tree (default) numbers the trees of "
                         "each file from 1, file draws every node of a file as 1")
    urls = [u for url in src.urls for u in io.expand(url)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    images = [u for u in urls if not _name(u).lower().endswith(".swc")]
    tracings: dict[str, str] = {}
    for url in urls:
        if _name(url).lower().endswith(".swc"):
            if _stem(url) in tracings:
                raise ValueError(f"{url} and {tracings[_stem(url)]} are both named {_stem(url)!r}: a tracing is "
                                 "paired with its image by its file name without folder and extension, so one "
                                 "array takes one tracing of a name")
            tracings[_stem(url)] = url
    if not images or not tracings:
        raise ValueError(f"the urls must name the SWC files (names ending .swc: found {len(tracings)}) and the "
                         f"images they were traced on (every other file: found {len(images)}), a tracing and its "
                         f"image sharing the file name without folder and extension; got {_some(urls)}")
    stems = [_stem(u) for u in images]
    twice = sorted({s for s in stems if stems.count(s) > 1})
    bare = [u for u in images if _stem(u) not in tracings]
    spare = [u for s, u in tracings.items() if s not in stems]
    if twice or bare or spare:
        raise ValueError(
            "every image needs the tracing of its name and every tracing its image (the file name without folder "
            "and extension), once each. " + (f"Images sharing a name: {_some(twice)}. " if twice else "")
            + (f"Images without a tracing: {_some(bare)}. " if bare else "")
            + (f"Tracings without an image: {_some(spare)}. " if spare else "")
            + f"The images are named {_some(sorted(set(stems)))}; the tracings {_some(sorted(tracings))}. An image "
            "without a tracing is not known to be empty: leave it out of the urls, and bind the raw without it")
    return _Traces(io, [(u, tracings[_stem(u)]) for u in images], edges, by)
