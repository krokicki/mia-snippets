"""A label only: a tiled TIFF / OME-TIFF of ids that lies on its own pixel grid, presented on the grid of
another image through the 3x3 affine matrix that a small text file (CSV) gives.

urls are three files, told apart by their content, in any order: two TIFFs and the matrix. `mask` names the
TIFF that holds the ids; the other TIFF is read for its header only and gives the array its shape (the grid of
the raw image the label pairs with) and its voxel size.

The array is `yx` with the grid image's height and width and the mask's dtype. Grid pixel (row y, column x)
holds the id of the mask pixel nearest to M (x, y, 1): the matrix takes a grid pixel's (x, y) = (column, row)
index to the mask's (x, y), as the file writes it (`maps` and `order` say so when a deposit writes it the other
way). Ids are never mixed: every pixel is one mask pixel's value (nearest neighbour), and a grid pixel whose
point lies outside the mask is 0. A read computes the mask pixels of the box it is asked for and fetches and
decodes only the mask tiles those lie in.
"""
import time
from collections import OrderedDict
from typing import BinaryIO, Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-tiled-affine-label-grid-krokicki-562"
TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
NM = {"pm": 1e-3, "Å": 0.1, "nm": 1.0, "µm": 1e3, "μm": 1e3, "um": 1e3, "mm": 1e6, "cm": 1e7, "m": 1e9}  # OME units
MAPS = ("grid-to-mask", "mask-to-grid")
ORDER = ("xy", "yx")
MATRIX_BYTES = 1 << 16          # a 3x3 matrix as text is a few hundred bytes; a longer file is not one
BLOCK = 1024                    # a read works through its box in blocks of this many grid rows and columns
CACHE_BYTES = 128 << 20         # decoded mask tiles kept between blocks and reads
WAITS = (0.5, 1.0, 2.0, 4.0, 8.0, 8.0, 8.0)     # seconds before each further try of a step that makes requests
T = TypeVar("T")


def _transient(e: Exception) -> bool:
    """A failure worth asking again for: the HTTP client's transport errors and 429/5xx answers. Told by class
    name, since a snippet may not import the client."""
    names = {c.__name__ for c in type(e).__mro__}
    status = getattr(getattr(e, "response", None), "status_code", None)
    return "TransportError" in names or ("HTTPStatusError" in names and isinstance(status, int)
                                         and (status == 429 or status >= 500))


def _retry(step: Callable[[], T]) -> T:
    """`step()`, tried again after each of WAITS while it fails in transit; any other error is raised at once."""
    for wait in (*WAITS, None):
        try:
            return step()
        except Exception as e:      # BudgetExceeded, HostNotAllowed, NeedsFetch, ValueError: not transient
            if wait is None or not _transient(e):
                raise
            time.sleep(wait)
    raise AssertionError("unreachable")


def _open(io: IO, url: str) -> tuple[BinaryIO, str]:
    """The file and how it is read: by range ("chunk"), or staged whole where ranges will not do ("file")."""
    try:
        return _retry(lambda: io.open(url)), "chunk"
    except NeedsFetch:
        return open(_retry(lambda: io.fetch(url)), "rb"), "file"


def _bounds(sel: int | slice, n: int) -> tuple[int, int, int | slice]:
    """A numpy selection on an axis of length n as (lo, hi, the same selection inside [lo, hi))."""
    if not isinstance(sel, slice):
        k = range(n)[sel]           # IndexError when out of range, like numpy
        return k, k + 1, 0
    r = range(n)[sel]
    if len(r) == 0:
        return 0, 0, slice(0, 0)
    lo, hi = min(r[0], r[-1]), max(r[0], r[-1]) + 1
    stop = r.stop - lo
    return lo, hi, slice(r.start - lo, stop if stop >= 0 else None, r.step)


def _level0(url: str, tif: tifffile.TiffFile) -> tifffile.TiffPageSeries:
    if not tif.series:
        raise ValueError(f"{url}: the TIFF holds no image")
    return tif.series[0].levels[0]


def _says(url: str, tif: tifffile.TiffFile) -> str:
    """What a TIFF offers, for an error that lists the choices."""
    s = _level0(url, tif)
    return f"{url} ({s.axes} {tuple(s.shape)} {np.dtype(s.dtype).name})"


def _matrix(url: str, data: bytes) -> np.ndarray:
    """The 3x3 matrix of a text file: three rows of three numbers, separated by commas, semicolons, tabs or
    spaces. Two rows are an affine whose last row (0, 0, 1) is left out."""
    shown = repr(data[:200].decode("utf-8", "replace"))
    try:
        rows = [[float(v) for v in line.replace(",", " ").replace(";", " ").split()]
                for line in data.decode("utf-8-sig").splitlines() if line.strip()]
    except ValueError:
        raise ValueError(f"{url}: not a matrix of numbers; the file starts {shown}") from None
    if len(rows) == 2:
        rows.append([0.0, 0.0, 1.0])
    if len(rows) != 3 or any(len(r) != 3 for r in rows):
        raise ValueError(f"{url}: expected 3 rows of 3 numbers (a 3x3 affine), got rows of "
                         f"{[len(r) for r in rows]} numbers; the file starts {shown}")
    m = np.array(rows, np.float64)
    if not np.all(np.isfinite(m)) or not np.allclose(m[2], (0.0, 0.0, 1.0), rtol=0.0, atol=1e-9):
        raise ValueError(f"{url}: the last row of an affine is 0, 0, 1; this matrix is {m.tolist()}")
    if abs(np.linalg.det(m[:2, :2])) < 1e-12:
        raise ValueError(f"{url}: the matrix {m.tolist()} cannot be inverted, it maps the plane onto a line")
    return m


def _grid_to_mask(m: np.ndarray, maps: str, order: str) -> np.ndarray:
    """The file's matrix as the one that takes a grid pixel's (x, y, 1) to the mask's (x, y, 1)."""
    if order == "yx":               # written for (row, column, 1) vectors: swap both sides to (x, y, 1)
        swap = np.array([[0.0, 1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]])
        m = swap @ m @ swap
    return m if maps == "grid-to-mask" else np.linalg.inv(m)


def _points(m: np.ndarray, ys: np.ndarray, xs: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(mask rows, mask columns), int64 of shape (len(ys), len(xs)): the mask pixel nearest to M (x, y, 1) for
    every grid row of ys and column of xs. Pixel indices are the coordinates (pixel k spans k - 0.5 .. k + 0.5)."""
    mx = (m[0, 0] * xs)[None, :] + (m[0, 1] * ys + m[0, 2])[:, None]
    my = (m[1, 0] * xs)[None, :] + (m[1, 1] * ys + m[1, 2])[:, None]
    limit = float(1 << 62)          # a point far outside stays outside instead of overflowing int64
    return (np.floor(np.clip(my, -limit, limit) + 0.5).astype(np.int64),
            np.floor(np.clip(mx, -limit, limit) + 0.5).astype(np.int64))


def _inside(m: np.ndarray, grid: tuple[int, int], mask: tuple[int, int]) -> float:
    """The share of the grid's pixels (a 65 x 65 lattice of them) whose point lies inside the mask."""
    ys, xs = (np.unique(np.linspace(0, n - 1, 65).round()) for n in grid)
    my, mx = _points(m, ys, xs)
    return float(np.mean((my >= 0) & (my < mask[0]) & (mx >= 0) & (mx < mask[1])))


def _voxel_size(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """The grid image's pixel size, from its first OME image's PhysicalSizeX/Y and their units (µm when the
    unit is left out); None when the file is not OME or does not state both."""
    if not (tif.is_ome and tif.ome_metadata):
        return None
    try:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        out = {a: float(px[f"PhysicalSize{a.upper()}"]) * NM[px.get(f"PhysicalSize{a.upper()}Unit", "µm")]
               for a in "yx"}
    except (KeyError, TypeError, ValueError):
        return None
    return out if all(np.isfinite(v) and v > 0 for v in out.values()) else None


class _AffineLabel:
    axes = "yx"

    def __init__(self, url: str, tif: tifffile.TiffFile, access: str, m: np.ndarray, grid: tuple[int, int],
                 voxel_size_nm: dict[str, float] | None):
        self._url, self._tif, self.access, self._m = url, tif, access, m
        s = _level0(url, tif)
        key = s.keyframe
        if [n for n in s.shape if n != 1] != [key.imagelength, key.imagewidth] or key.samplesperpixel != 1:
            raise ValueError(f"{url}: the mask must be one 2D page of ids, this TIFF is {s.axes} {tuple(s.shape)}")
        if np.dtype(s.dtype).kind not in "biu":
            raise ValueError(f"{url}: the mask must hold integer ids, this TIFF is {np.dtype(s.dtype).name}; "
                             "nearest-neighbour sampling is for ids, not for intensities")
        if not key.is_tiled or key.imagedepth != 1 or key.tiledepth != 1:
            raise ValueError(f"{url}: the mask is not stored in 2D tiles (tiled: {key.is_tiled}, image depth "
                             f"{key.imagedepth}); {NAME} reads tiled pages")
        self._key = key
        self._ny, self._nx = key.imagelength, key.imagewidth
        self._th, self._tw = key.tilelength, key.tilewidth
        self._across, self._down = -(-self._nx // self._tw), -(-self._ny // self._th)
        self.shape = grid
        self.dtype = np.dtype(s.dtype).newbyteorder("=")
        self.voxel_size_nm = voxel_size_nm
        self._decode = key.decode                       # fails here, not at the first crop, for an unknown codec
        self._offsets, self._counts = _retry(lambda: (tuple(key.dataoffsets), tuple(key.databytecounts)))
        want = self._across * self._down
        if len(self._offsets) != want or len(self._counts) != want:
            raise ValueError(f"{url}: the mask lists {len(self._offsets)} tiles, its size needs {want}")
        self._cache: OrderedDict[int, np.ndarray | None] = OrderedDict()
        self._keep = max(4, CACHE_BYTES // (self._th * self._tw * self.dtype.itemsize))

    def _bytes(self, offset: int, count: int) -> bytes:
        fh: BinaryIO = self._tif.filehandle
        fh.seek(offset)
        data = fh.read(count)
        if len(data) != count:
            raise ValueError(f"{self._url}: file ends inside a tile ({count} bytes at {offset})")
        return data

    def _tile(self, i: int) -> np.ndarray | None:
        """Tile i of the mask as (rows, columns) from its first pixel, the part inside the image; None for a tile
        the file leaves out (byte count 0), which reads as 0."""
        if i in self._cache:
            self._cache.move_to_end(i)
            return self._cache[i]
        tile: np.ndarray | None = None
        if self._counts[i] and self._offsets[i]:
            data = _retry(lambda: self._bytes(self._offsets[i], self._counts[i]))
            decoded, _, (_, h, w, _) = self._decode(data, i, jpegtables=self._key.jpegtables)
            if decoded is not None:
                tile = np.asarray(decoded).reshape(h, w)
        self._cache[i] = tile
        while len(self._cache) > self._keep:
            self._cache.popitem(last=False)
        return tile

    def _block(self, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Grid rows y0..y1 and columns x0..x1, each pixel from the one mask tile its point lies in."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        my, mx = _points(self._m, np.arange(y0, y1, dtype=np.float64), np.arange(x0, x1, dtype=np.float64))
        at = np.flatnonzero((my >= 0) & (my < self._ny) & (mx >= 0) & (mx < self._nx))
        if at.size == 0:
            return out
        my, mx = my.ravel()[at], mx.ravel()[at]
        tiles = (my // self._th) * self._across + mx // self._tw
        by_tile = np.argsort(tiles, kind="stable")
        at, my, mx, tiles = at[by_tile], my[by_tile], mx[by_tile], tiles[by_tile]
        starts = np.concatenate(([0], np.flatnonzero(np.diff(tiles)) + 1, [tiles.size]))
        flat = out.reshape(-1)
        for a, b in zip(starts[:-1], starts[1:]):
            i = int(tiles[a])
            tile = self._tile(i)
            if tile is not None:
                ty0, tx0 = (i // self._across) * self._th, (i % self._across) * self._tw
                flat[at[a:b]] = tile[my[a:b] - ty0, mx[a:b] - tx0]
        return out

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = set(region) - set(self.axes)
        if unknown:
            raise ValueError(f"{self._url}: the array has axes yx, the region names {sorted(unknown)}")
        y0, y1, ysel = _bounds(region.get("y", slice(None)), self.shape[0])
        x0, x1, xsel = _bounds(region.get("x", slice(None)), self.shape[1])
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        for by in range(y0, y1, BLOCK):
            for bx in range(x0, x1, BLOCK):
                ey, ex = min(by + BLOCK, y1), min(bx + BLOCK, x1)
                out[by - y0:ey - y0, bx - x0:ex - x0] = self._block(by, ey, bx, ex)
        return out[ysel, xsel]


def _choice(params: dict, key: str, choices: tuple[str, ...]) -> str:
    value = params.get(key, choices[0])
    if value not in choices:
        raise ValueError(f"{NAME}: param {key} is {value!r}; it is one of {list(choices)} (default {choices[0]})")
    return value


def open_array(src: Source, io: IO) -> Array:
    maps, order = _choice(src.params, "maps", MAPS), _choice(src.params, "order", ORDER)
    tiffs: list[tuple[str, BinaryIO, str]] = []
    texts: list[tuple[str, BinaryIO]] = []
    for url in src.urls:
        fh, access = _open(io, url)
        if _retry(lambda: (fh.seek(0), fh.read(4))[1]) in TIFF_MAGIC:
            tiffs.append((url, fh, access))
        else:
            texts.append((url, fh))
    if len(tiffs) != 2 or len(texts) != 1:
        raise ValueError(f"{NAME} reads three urls: the mask TIFF, the TIFF of the image whose grid the label is "
                         f"put on, and the text file of the 3x3 matrix; got {len(tiffs)} TIFF "
                         f"{[u for u, _, _ in tiffs]} and {len(texts)} other {[u for u, _ in texts]}")
    url, fh = texts[0]
    matrix = _matrix(url, _retry(lambda: (fh.seek(0), fh.read(MATRIX_BYTES))[1]))
    opened = [(u, _retry(lambda: (f.seek(0), tifffile.TiffFile(f))[1]), a) for u, f, a in tiffs]   # from byte 0
    offers = "; ".join(_says(u, t) for u, t, _ in opened)
    name = src.params.get("mask")
    if not isinstance(name, str) or not name:
        raise ValueError(f"{NAME}: param mask is required: the url of the TIFF that holds the ids, or a part of "
                         f"it that the other TIFF's url does not contain. The TIFFs are: {offers}")
    hits = [k for k, (u, _, _) in enumerate(opened) if name in u]
    if len(hits) != 1:
        raise ValueError(f"{NAME}: param mask {name!r} is part of {len(hits)} of the TIFF urls, it must be part "
                         f"of exactly one. The TIFFs are: {offers}")
    (mask_url, mask_tif, access), (grid_url, grid_tif, _) = opened[hits[0]], opened[1 - hits[0]]
    key = _level0(grid_url, grid_tif).keyframe
    grid = (int(key.imagelength), int(key.imagewidth))
    label = _AffineLabel(mask_url, mask_tif, access, _grid_to_mask(matrix, maps, order), grid,
                         _voxel_size(grid_tif))
    size = (label._ny, label._nx)
    if _inside(label._m, grid, size) == 0.0:
        shares = ", ".join(f"maps {a} order {b}: {_inside(_grid_to_mask(matrix, a, b), grid, size):.0%}"
                           for a in MAPS for b in ORDER)
        raise ValueError(f"{NAME}: with maps {maps} and order {order} the matrix of {url} puts no pixel of the "
                         f"grid {grid} of {grid_url} inside the mask {size} of {mask_url}. "
                         f"Share of the grid inside the mask for each reading of the matrix: {shares}. A share "
                         "above 0 does not show a reading is right: look at the labels on the image")
    return label
