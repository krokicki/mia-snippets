"""A cutout kept on the canvas of the slide it was cut from: a tiled TIFF / OME-TIFF whose image is one block
of tiles, every tile around it blank padding. Read as the image, or as a label of ids put on the image's grid.

One url, the image TIFF: the array is the image's **cutout**, the block of whole tiles that holds its first
page's data, with the file's own axes (`cyx` for channels as pages or an RGB sample axis). The blank tiles
around the block are not part of the array. A file without blank tiles around its image is read whole.

Three urls, told apart by their content, in any order: the image TIFF, a mask TIFF of ids that lies on its own
pixel grid (`mask` names it), and a small text file (CSV) with the 3x3 affine matrix between the two. The array
is `yx` on the image's cutout, so it pairs with the image read alone: pixel (row y, column x) holds the id of
the mask pixel nearest to M (x, y, 1), where (x, y) = (column, row) is the pixel's index on the image's whole
canvas, the frame the matrix is written in (`maps` and `order` say so when a deposit writes it the other way).
Ids are never mixed: every pixel is one mask pixel's value (nearest neighbour), and a pixel whose point lies
outside the mask is 0.

A read fetches by range and decodes only the tiles its box needs: the image's tiles under the box, or the mask
tiles that the pixels of the box map to.
"""
import time
from collections import OrderedDict
from typing import BinaryIO, Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-tiled-cutout-affine-label-krokicki-562"
TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
AXIS = {"Z": "z", "Q": "z", "I": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}   # tifffile letter -> czyx
NM = {"pm": 1e-3, "Å": 0.1, "nm": 1.0, "µm": 1e3, "μm": 1e3, "um": 1e3, "mm": 1e6, "cm": 1e7, "m": 1e9}  # OME units
MAPS = ("image-to-mask", "mask-to-image")
ORDER = ("xy", "yx")
MATRIX_BYTES = 1 << 16          # a 3x3 matrix as text is a few hundred bytes; a longer file is not one
BLOCK = 1024                    # a label read works through its box in blocks of this many rows and columns
CACHE_BYTES = 128 << 20         # decoded tiles kept by one file between blocks and reads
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


class _Tiles:
    """Level 0 of series 0 of a tiled TIFF: the tile tables of its pages, its tiles decoded one at a time, and
    the cutout, the block of tiles that holds the first page's data."""

    def __init__(self, url: str, tif: tifffile.TiffFile, access: str):
        self.url, self.tif, self.access = url, tif, access
        if not tif.series:
            raise ValueError(f"{url}: the TIFF holds no image")
        s = tif.series[0].levels[0]
        key = s.keyframe
        self.says = f"{url} ({s.axes} {tuple(s.shape)} {np.dtype(s.dtype).name})"
        if not key.is_tiled or key.imagedepth != 1 or key.tiledepth != 1:
            raise ValueError(f"{self.says} is not stored in 2D tiles (tiled: {key.is_tiled}, image depth "
                             f"{key.imagedepth}); {NAME} reads tiled pages")
        self.series, self.key = s, key
        self.dtype = np.dtype(s.dtype).newbyteorder("=")
        self.ny, self.nx = int(key.imagelength), int(key.imagewidth)
        self.th, self.tw = int(key.tilelength), int(key.tilewidth)
        self.across, self.down = -(-self.nx // self.tw), -(-self.ny // self.th)
        self.planes = int(key.shaped[0])                # sample planes stored as runs of tiles of their own
        self._decode = key.decode                       # fails here, not at the first crop, for an unknown codec
        self._tables: dict[int, tuple[tuple[int, ...], tuple[int, ...]]] = {}
        self._cache: OrderedDict[tuple[int, int], np.ndarray | None] = OrderedDict()
        self._keep = max(4, CACHE_BYTES // (self.th * self.tw * self.dtype.itemsize * int(key.shaped[4])))
        self._pad: int | None = None
        self._cut: tuple[int, int, int, int] | None = None
        _retry(lambda: self.table(0))

    def table(self, k: int) -> tuple[tuple[int, ...], tuple[int, ...]]:
        """(offsets, byte counts) of the tiles of page k of the series; read once per page."""
        if k not in self._tables:
            page = self.series[k]
            if page is None:
                raise ValueError(f"{self.url}: page {k} of the series is missing from the file")
            if page.keyframe.hash != self.key.hash:
                raise ValueError(f"{self.url}: page {k} of the series is not laid out like its first page")
            offsets, counts = tuple(page.dataoffsets), tuple(page.databytecounts)
            want = self.across * self.down * self.planes
            if len(offsets) != want or len(counts) != want:
                raise ValueError(f"{self.url}: page {k} lists {len(offsets)} tiles, its size needs {want}")
            self._tables[k] = offsets, counts
        return self._tables[k]

    def _bytes(self, offset: int, count: int) -> bytes:
        fh: BinaryIO = self.tif.filehandle
        fh.seek(offset)
        data = fh.read(count)
        if len(data) != count:
            raise ValueError(f"{self.url}: file ends inside a tile ({count} bytes at {offset})")
        return data

    def tile(self, k: int, i: int) -> np.ndarray | None:
        """Tile i of page k as (tile rows, tile columns, samples in the tile); None for a tile the file leaves
        out (byte count 0), which reads as 0."""
        if (k, i) in self._cache:
            self._cache.move_to_end((k, i))
            return self._cache[k, i]
        offsets, counts = _retry(lambda: self.table(k))
        tile: np.ndarray | None = None
        if counts[i] and offsets[i]:
            data = _retry(lambda: self._bytes(offsets[i], counts[i]))
            decoded, _, (_, h, w, _) = self._decode(data, i, jpegtables=self.key.jpegtables)
            if decoded is not None:
                tile = np.asarray(decoded).reshape(h, w, -1)
        self._cache[k, i] = tile
        while len(self._cache) > self._keep:
            self._cache.popitem(last=False)
        return tile

    def _padding(self) -> int | None:
        """The byte count of a blank tile of the first page, or None when the tile table cannot tell one. A
        writer that pads a canvas stores every blank tile as the same bytes, the fewest a tile compresses to;
        so the smallest tile of the page is decoded, and when it holds a single value, its byte count is the
        blank tile's. Uncompressed tiles all have one size, which says nothing."""
        offsets, counts = self.table(0)
        stored = [i for i in range(len(counts)) if counts[i] and offsets[i]]
        if int(self.key.compression) == 1 or not stored:
            return None
        i = min(stored, key=counts.__getitem__)
        tile = self.tile(0, i)
        if tile is None:
            return None
        ty0, tx0 = (i // self.across % self.down) * self.th, (i % self.across) * self.tw
        part = tile[:self.ny - ty0, :self.nx - tx0]         # the part of the tile inside the image
        return int(counts[i]) if part.min() == part.max() else None

    def held(self, k: int) -> np.ndarray:
        """bool (tile rows, tile columns): the tiles of page k that hold data, in any of its sample planes: those
        the file stores (byte count above 0) that are not blank padding."""
        offsets, counts = (np.asarray(v, np.int64).reshape(self.planes, self.down, self.across)
                           for v in _retry(lambda: self.table(k)))
        data = (counts > 0) & (offsets > 0)
        if self._pad is not None:
            data &= counts != self._pad
        return data.any(axis=0)

    def cutout(self) -> tuple[int, int, int, int]:
        """(first row, first column, rows, columns): the smallest block of whole tiles, cut at the image's edge,
        that holds every tile of the first page with data. The whole image when no tile holds any. Found once,
        from the first page's tile table and one blank tile."""
        if self._cut is None:
            self._pad = self._padding()
            held = self.held(0)
            self._cut = (0, 0, self.ny, self.nx)
            if held.any():
                rows, cols = np.flatnonzero(held.any(axis=1)), np.flatnonzero(held.any(axis=0))
                y0, x0 = int(rows[0]) * self.th, int(cols[0]) * self.tw
                self._cut = (y0, x0, min((int(rows[-1]) + 1) * self.th, self.ny) - y0,
                             min((int(cols[-1]) + 1) * self.tw, self.nx) - x0)
        return self._cut

    def check(self, k: int) -> None:
        """Raises when page k holds data outside the cutout, which is the first page's: nothing is dropped
        unseen."""
        y0, x0, h, w = self.cutout()
        outside = self.held(k)
        outside[y0 // self.th:-(-(y0 + h) // self.th), x0 // self.tw:-(-(x0 + w) // self.tw)] = False
        if outside.any():
            ty, tx = (int(v[0]) for v in np.nonzero(outside))
            raise ValueError(f"{self.url}: page {k} holds data outside the cutout of the first page (rows {y0} to "
                             f"{y0 + h}, columns {x0} to {x0 + w}): {int(outside.sum())} tiles, the first at tile "
                             f"row {ty}, column {tx}. {NAME} reads an image whose pages share one cutout")


def _voxel_size(tif: tifffile.TiffFile, axes: str) -> dict[str, float] | None:
    """The image's pixel size per spatial axis of `axes`, from its first OME image's PhysicalSizeX/Y/Z and their
    units (µm when the unit is left out); None when the file is not OME or does not state them."""
    if not (tif.is_ome and tif.ome_metadata):
        return None
    try:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        out = {a: float(px[f"PhysicalSize{a.upper()}"]) * NM[px.get(f"PhysicalSize{a.upper()}Unit", "µm")]
               for a in "zyx" if a in axes and (a != "z" or "PhysicalSizeZ" in px)}
    except (KeyError, TypeError, ValueError):
        return None
    return out if out and all(np.isfinite(v) and v > 0 for v in out.values()) else None


class _Image:
    """The cutout of a tiled image: the series with its size-1 axes dropped, a sample axis (RGB stored as YXS)
    the leading `c` of `cyx`, y and x those of the cutout."""

    def __init__(self, t: _Tiles):
        self._t, self.access = t, t.access
        s, key = t.series, t.key
        page = tuple(key.shape)
        n_outer = len(s.shape) - len(page)
        if tuple(s.shape[n_outer:]) != page or len(s.axes) != len(s.shape):
            raise ValueError(f"{t.url}: series shape {tuple(s.shape)} does not end in its page shape {page}")
        if key.axes not in ("YX", "YXS", "SYX"):
            raise ValueError(f"{t.url}: page axes {key.axes!r} are not YX, YXS or SYX")
        self._outer = tuple(s.shape[:n_outer])              # the dims that index pages
        self._samples = int(key.shaped[0] * key.shaped[4])  # 1 for a grey page
        self._has_s = "S" in key.axes
        self._y0, self._x0, self._h, self._w = t.cutout()
        # the series as (outer..., S, Y, X): the order the array presents, with size-1 axes dropped
        letters = s.axes[:n_outer] + ("S" if self._has_s else "") + "YX"
        sizes = self._outer + ((self._samples,) if self._has_s else ()) + (self._h, self._w)
        self._kept = [i for i, (a, n) in enumerate(zip(letters, sizes)) if n > 1 or a in "YX"]
        self._full = "".join(AXIS.get(a, "?") for a in letters)
        self.axes = "".join(self._full[i] for i in self._kept)
        if "?" in self.axes or len(set(self.axes)) != len(self.axes):
            raise ValueError(f"{t.url}: tifffile axes {s.axes!r} {tuple(s.shape)} do not map to distinct czyx axes")
        self.shape = tuple(sizes[i] for i in self._kept)
        self.dtype = t.dtype
        self.voxel_size_nm = _voxel_size(t.tif, self.axes)
        self._checked = {0}

    def _box(self, k: int, y0: int, y1: int, x0: int, x1: int, samples: list[int]) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 of page k (on the canvas) as (len(samples), y1 - y0, x1 - x0), from the
        tiles that overlap them; a tile the file leaves out stays 0."""
        t = self._t
        out = np.zeros((len(samples), y1 - y0, x1 - x0), self.dtype)
        if out.size == 0:
            return out
        if k not in self._checked:
            t.check(k)
            self._checked.add(k)
        planes = samples if t.planes > 1 else [0]           # separate samples: one run of tiles per sample
        for ty in range(y0 // t.th, (y1 - 1) // t.th + 1):
            for tx in range(x0 // t.tw, (x1 - 1) // t.tw + 1):
                for p in planes:
                    tile = t.tile(k, (p * t.down + ty) * t.across + tx)
                    if tile is None:
                        continue
                    ty0, tx0 = ty * t.th, tx * t.tw
                    ys = slice(max(y0, ty0), min(y1, ty0 + t.th))
                    xs = slice(max(x0, tx0), min(x1, tx0 + t.tw))
                    part = tile[ys.start - ty0:ys.stop - ty0, xs.start - tx0:xs.stop - tx0]
                    dst = (slice(ys.start - y0, ys.stop - y0), slice(xs.start - x0, xs.stop - x0))
                    if t.planes > 1:
                        out[(samples.index(p), *dst)] = part[:, :, 0]
                    else:
                        out[(slice(None), *dst)] = np.moveaxis(part[:, :, samples], 2, 0)
        return out

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = set(region) - set(self.axes)
        if unknown:
            raise ValueError(f"{self._t.url}: the array has axes {self.axes}, the region names {sorted(unknown)}")
        idx: list[int | slice] = [0] * len(self._full)              # dropped size-1 axes are index 0
        for i in self._kept:
            idx[i] = region.get(self._full[i], slice(None))
        n = len(self._outer)
        y0, y1, ysel = _bounds(idx[-2], self._h)
        x0, x1, xsel = _bounds(idx[-1], self._w)
        box = (y0 + self._y0, y1 + self._y0, x0 + self._x0, x1 + self._x0)      # on the canvas
        ssel: int | slice = idx[n] if self._has_s else 0
        samples = [int(v) for v in np.atleast_1d(np.arange(self._samples)[ssel])]
        keys = np.arange(int(np.prod(self._outer, dtype=np.int64))).reshape(self._outer)[tuple(idx[:n])]
        tail: tuple[int | slice, ...] = (slice(None) if isinstance(ssel, slice) and self._has_s else 0, ysel, xsel)
        boxes = [self._box(int(k), *box, samples)[tail] for k in np.ravel(keys)]
        if not boxes:       # an empty selection of pages
            return np.empty(np.shape(keys) + np.empty((len(samples), y1 - y0, x1 - x0))[tail].shape, self.dtype)
        return np.stack(boxes).reshape(np.shape(keys) + boxes[0].shape)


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


def _image_to_mask(m: np.ndarray, maps: str, order: str) -> np.ndarray:
    """The file's matrix as the one that takes an image pixel's (x, y, 1) to the mask's (x, y, 1)."""
    if order == "yx":               # written for (row, column, 1) vectors: swap both sides to (x, y, 1)
        swap = np.array([[0.0, 1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]])
        m = swap @ m @ swap
    return m if maps == "image-to-mask" else np.linalg.inv(m)


def _points(m: np.ndarray, ys: np.ndarray, xs: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(mask rows, mask columns), int64 of shape (len(ys), len(xs)): the mask pixel nearest to M (x, y, 1) for
    every canvas row of ys and column of xs. Pixel indices are the coordinates (pixel k spans k - 0.5 .. k + 0.5)."""
    mx = (m[0, 0] * xs)[None, :] + (m[0, 1] * ys + m[0, 2])[:, None]
    my = (m[1, 0] * xs)[None, :] + (m[1, 1] * ys + m[1, 2])[:, None]
    limit = float(1 << 62)          # a point far outside stays outside instead of overflowing int64
    return (np.floor(np.clip(my, -limit, limit) + 0.5).astype(np.int64),
            np.floor(np.clip(mx, -limit, limit) + 0.5).astype(np.int64))


def _inside(m: np.ndarray, cutout: tuple[int, int, int, int], mask: tuple[int, int]) -> float:
    """The share of the cutout's pixels (a 65 x 65 lattice of them) whose point lies inside the mask."""
    y0, x0, h, w = cutout
    ys, xs = (lo + np.unique(np.linspace(0, n - 1, 65).round()) for lo, n in ((y0, h), (x0, w)))
    my, mx = _points(m, ys, xs)
    return float(np.mean((my >= 0) & (my < mask[0]) & (mx >= 0) & (mx < mask[1])))


class _Label:
    """A mask of ids on the cutout of the image it annotates, each pixel the mask pixel its point is nearest to."""
    axes = "yx"

    def __init__(self, mask: _Tiles, m: np.ndarray, cutout: tuple[int, int, int, int],
                 voxel_size_nm: dict[str, float] | None):
        s, key = mask.series, mask.key
        if [n for n in s.shape if n != 1] != [mask.ny, mask.nx] or key.samplesperpixel != 1:
            raise ValueError(f"{mask.says}: the mask must be one 2D page of ids")
        if mask.dtype.kind not in "biu":
            raise ValueError(f"{mask.says}: the mask must hold integer ids; nearest-neighbour sampling is for "
                             "ids, not for intensities")
        self._mask, self._m, self.access = mask, m, mask.access
        self._y0, self._x0, h, w = cutout
        self.shape = (h, w)
        self.dtype = mask.dtype
        self.voxel_size_nm = voxel_size_nm

    def _block(self, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Canvas rows y0..y1 and columns x0..x1, each pixel from the one mask tile its point lies in."""
        t = self._mask
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        my, mx = _points(self._m, np.arange(y0, y1, dtype=np.float64), np.arange(x0, x1, dtype=np.float64))
        at = np.flatnonzero((my >= 0) & (my < t.ny) & (mx >= 0) & (mx < t.nx))
        if at.size == 0:
            return out
        my, mx = my.ravel()[at], mx.ravel()[at]
        tiles = (my // t.th) * t.across + mx // t.tw
        by_tile = np.argsort(tiles, kind="stable")
        at, my, mx, tiles = at[by_tile], my[by_tile], mx[by_tile], tiles[by_tile]
        starts = np.concatenate(([0], np.flatnonzero(np.diff(tiles)) + 1, [tiles.size]))
        flat = out.reshape(-1)
        for a, b in zip(starts[:-1], starts[1:]):
            i = int(tiles[a])
            tile = t.tile(0, i)
            if tile is not None:
                ty0, tx0 = (i // t.across) * t.th, (i % t.across) * t.tw
                flat[at[a:b]] = tile[my[a:b] - ty0, mx[a:b] - tx0, 0]
        return out

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = set(region) - set(self.axes)
        if unknown:
            raise ValueError(f"{self._mask.url}: the array has axes yx, the region names {sorted(unknown)}")
        y0, y1, ysel = _bounds(region.get("y", slice(None)), self.shape[0])
        x0, x1, xsel = _bounds(region.get("x", slice(None)), self.shape[1])
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        for by in range(y0, y1, BLOCK):
            for bx in range(x0, x1, BLOCK):
                ey, ex = min(by + BLOCK, y1), min(bx + BLOCK, x1)
                out[by - y0:ey - y0, bx - x0:ex - x0] = self._block(by + self._y0, ey + self._y0,
                                                                    bx + self._x0, ex + self._x0)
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
    if (len(tiffs), len(texts)) not in ((1, 0), (2, 1)):
        raise ValueError(f"{NAME} reads one url, the image TIFF, or three for a label on its grid: the mask TIFF, "
                         f"the image TIFF and the text file of the 3x3 matrix; got {len(tiffs)} TIFF "
                         f"{[u for u, _, _ in tiffs]} and {len(texts)} other {[u for u, _ in texts]}")
    opened = [_retry(lambda: (f.seek(0), _Tiles(u, tifffile.TiffFile(f), a))[1]) for u, f, a in tiffs]  # from byte 0
    if not texts:
        if src.params:
            raise ValueError(f"{NAME}: the params {sorted(src.params)} are a label's (three urls: mask, image and "
                             f"matrix); the image read alone ({opened[0].says}) takes none")
        return _Image(opened[0])
    url, fh = texts[0]
    matrix = _matrix(url, _retry(lambda: (fh.seek(0), fh.read(MATRIX_BYTES))[1]))
    offers = "; ".join(t.says for t in opened)
    name = src.params.get("mask")
    if not isinstance(name, str) or not name:
        raise ValueError(f"{NAME}: param mask is required: the url of the TIFF that holds the ids, or a part of "
                         f"it that the other TIFF's url does not contain. The TIFFs are: {offers}")
    hits = [k for k, t in enumerate(opened) if name in t.url]
    if len(hits) != 1:
        raise ValueError(f"{NAME}: param mask {name!r} is part of {len(hits)} of the TIFF urls, it must be part "
                         f"of exactly one. The TIFFs are: {offers}")
    mask, image = opened[hits[0]], opened[1 - hits[0]]
    cutout = image.cutout()
    label = _Label(mask, _image_to_mask(matrix, maps, order), cutout, _voxel_size(image.tif, "yx"))
    size = (mask.ny, mask.nx)
    if _inside(label._m, cutout, size) == 0.0:
        y0, x0, h, w = cutout
        shares = ", ".join(f"maps {a} order {b}: {_inside(_image_to_mask(matrix, a, b), cutout, size):.0%}"
                           for a in MAPS for b in ORDER)
        raise ValueError(f"{NAME}: with maps {maps} and order {order} the matrix of {url} puts no pixel of the "
                         f"cutout of {image.url} (rows {y0} to {y0 + h}, columns {x0} to {x0 + w}) inside the "
                         f"mask {size} of {mask.url}. Share of the cutout inside the mask for each reading of "
                         f"the matrix: {shares}. A share above 0 does not show a reading is right: look at the "
                         "labels on the image")
    return label
