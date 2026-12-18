"""Single-page TIFF images chosen by glob (zip members, an HTTP directory, or urls one by one), one file per z
plane on a canvas, where a label file is a row of tiles that were segmented one by one.

Such a mask is several images set side by side (three or four microfluidic trenches, each 300 px wide), and the
ids of every tile start again at 1: id 7 is one cell in the first tile and another cell in the second. With
`tile_width` the ids are made unique within the plane: the id `k` of tile `t` (counted from 0, left to right) is
returned as `t * tile_id_step + k`, and 0 stays 0. Nothing else is changed: no pixel moves, and no id is split or
merged.

An array has one shape, so every plane is `params.canvas` (height, width): a file's pixels sit unchanged in the
centre of its plane and the rest of the plane is 0. A file larger than the canvas raises. `count` pins the number
of planes, and `dtype` names the array's dtype: whole numbers stored as floats (label ids in a float64 mask) are
returned as unsigned integers, checked to be the same numbers, and a raw's own dtype can be stated.

Files are opened lazily: `open_array` lists the files and reads the first one only for what the binding does not
say (the plane size without `canvas`, the dtype without `dtype`); `read` fetches the files it needs.
"""
from io import BytesIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
UINTS = ("uint8", "uint16", "uint32")       # what params.dtype may name for ids
DTYPES = UINTS + ("float32", "float64")
STEP = 1000         # params.tile_id_step when the binding gives none


def _files(urls: tuple[str, ...], io: IO, count: int | None) -> list[str]:
    """The array's files in plane order: each url expanded (a glob's files sorted by name), in binding order."""
    files = [u for url in urls for u in io.expand(url)]
    if len(set(files)) != len(files):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    if count is not None and len(files) != count:
        raise ValueError(f"the urls stand for {len(files)} files, not params.count {count}: the listing changed, "
                         f"or the binding is wrong (first {files[0]}, last {files[-1]})")
    return files


def _divisors(n: int) -> list[int]:
    return [d for d in range(1, n + 1) if n % d == 0]


class _Tiles:
    axes = "zyx"
    access = "plane"            # one file per z plane: any region of it costs the whole file
    voxel_size_nm = None        # the files carry no calibration

    def __init__(self, io: IO, urls: list[str], canvas: tuple[int, int] | None, dtype: str | None,
                 tile_width: int | None, step: int):
        self._io, self._urls, self._dtype, self._tile_width, self._step = io, urls, dtype, tile_width, step
        self._last: tuple[int, np.ndarray] | None = None    # the last file read, as `_image` returns it
        # what the binding does not say, the first file does: it is read at open only then
        self._canvas = canvas if canvas is not None else (self._image(0).shape[0], self._image(0).shape[1])
        self._given = canvas is not None
        self.dtype = np.dtype(dtype if dtype is not None else self._image(0).dtype)
        self.shape = (len(urls), *self._canvas)
        if tile_width is not None and self.dtype.kind not in "ui":
            raise ValueError(f"params.tile_width renumbers label ids, and the files are {self.dtype}: give "
                             f"params.dtype, one of {UINTS}, for whole-number ids stored as floats")

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._urls))[sel])[idx]    # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._urls))[sel]]
        if not planes:
            return np.empty((0,) + np.empty(self._canvas, self.dtype)[idx].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """File k centred on a canvas of zeros (the file itself where it has the canvas's size)."""
        image, url = self._image(k), self._urls[k]
        if image.dtype != self.dtype:
            raise ValueError(f"{url}: dtype {image.dtype} differs from the first file's {self.dtype}; all files "
                             "of one array must have one dtype")
        (h, w), (H, W) = image.shape, self._canvas
        if (h, w) == (H, W):
            return image
        if not self._given:
            raise ValueError(f"{url}: the file is {h}x{w} (height x width) and the first file is {H}x{W}; files "
                             "of differing size need params.canvas, [height, width] of the largest of them")
        if h > H or w > W:
            raise ValueError(f"{url}: the file is {h}x{w} (height x width), larger than params.canvas {H}x{W}; "
                             "nothing is cropped, so give a canvas that holds the largest file of the array")
        plane = np.zeros(self._canvas, image.dtype)
        y, x = (H - h) // 2, (W - w) // 2
        plane[y:y + h, x:x + w] = image
        return plane

    def _image(self, k: int) -> np.ndarray:
        """File k as stored, (Y, X): in `dtype` when the binding names one, its ids made unique with `tile_width`."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        url = self._urls[k]
        try:
            with self._io.open(url) as fh:
                data = fh.read()
        except NeedsFetch:      # a deflated zip member, or a server without Range: stage the whole file
            data = self._io.fetch(url).read_bytes()
        if data[:4] not in TIFF:
            raise ValueError(f"{url}: not a TIFF file ({len(data)} bytes): header={data[:8]!r}")
        with tifffile.TiffFile(BytesIO(data)) as tif:
            s = tif.series[0]
            if len(tif.series) != 1 or s.axes != "YX":
                raise ValueError(f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)} in {len(tif.series)} series; "
                                 "this snippet reads single-page YX images only")
            a = np.asarray(s.asarray())
        if self._dtype is not None and a.dtype != self._dtype:      # a file in the dtype named is returned as it is
            with np.errstate(invalid="ignore", over="ignore"):      # a number outside the dtype fails the comparison
                b = a.astype(self._dtype)
            if not np.array_equal(b, a, equal_nan=a.dtype.kind == "f" and b.dtype.kind == "f"):
                raise ValueError(f"{url}: {a.dtype} values from {a.min()} to {a.max()} are not all numbers that "
                                 f"{self._dtype} holds exactly (whole and in range, for an integer dtype), so "
                                 f"params.dtype {self._dtype} would change them")
            a = b
        if self._tile_width is not None and a.dtype.kind in "ui":   # another kind raises at open
            a = self._unique(a, url)
        self._last = (k, a)
        return a

    def _unique(self, a: np.ndarray, url: str) -> np.ndarray:
        """`a` with the nonzero ids of tile t (columns t * tile_width onward) raised by t * step."""
        width, step, top = self._tile_width, self._step, int(np.iinfo(a.dtype).max)
        if a.shape[1] % width:
            raise ValueError(f"{url}: the file is {a.shape[1]} px wide, which is not a whole number of tiles "
                             f"{width} px wide (params.tile_width); the widths that divide it are "
                             f"{_divisors(a.shape[1])}")
        out = a.copy()
        for t in range(a.shape[1] // width):
            tile = out[:, t * width:(t + 1) * width]        # a view: the ids are raised in place
            low, high = int(tile.min()), int(tile.max())
            if low < 0 or high >= step:
                raise ValueError(f"{url}: tile {t} (columns {t * width} to {(t + 1) * width - 1}) holds ids from "
                                 f"{low} to {high}, outside 0 to {step - 1}; give a params.tile_id_step above the "
                                 "largest id")
            if t * step + high > top:
                raise ValueError(f"{url}: id {high} of tile {t} becomes {t * step + high} with params.tile_id_step "
                                 f"{step}, beyond {a.dtype} ({top}); give a wider params.dtype {UINTS} or a "
                                 "smaller tile_id_step")
            if t and high:
                tile[tile != 0] += a.dtype.type(t * step)
        return out


def _int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    canvas = p.get("canvas")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_int(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if p.get("dtype") is not None and p["dtype"] not in DTYPES:
        raise ValueError(f"params.dtype must be one of {DTYPES}, got {p['dtype']!r}")
    for key in ("count", "tile_width", "tile_id_step"):
        if p.get(key) is not None and not _int(p[key]):
            raise ValueError(f"params.{key} must be a positive whole number, got {p[key]!r}")
    if p.get("tile_id_step") is not None and p.get("tile_width") is None:
        raise ValueError("params.tile_id_step is the step between the ids of neighbouring tiles and needs "
                         "params.tile_width, the width of a tile in pixels")
    files = _files(src.urls, io, p.get("count"))
    return _Tiles(io, files, (canvas[0], canvas[1]) if canvas is not None else None, p.get("dtype"),
                  p.get("tile_width"), p.get("tile_id_step") or STEP)
