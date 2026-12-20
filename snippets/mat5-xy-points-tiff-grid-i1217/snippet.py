"""A label only: the points of one table of a MATLAB v5 MAT-file, marked on the pixel grid of the one-plane TIFF
they were placed on, as instance ids.

The table is one variable of the .mat file (`params.key`), a real numeric array of N rows and 2 columns: column 1
is x, counted along the TIFF's columns, and column 2 is y, counted along its rows. `params.origin` is the
coordinate that the table gives the centre of the image's first (upper left) pixel, so a row lies in the pixel

    column = floor(x - origin + 0.5)        row = floor(y - origin + 0.5)        counted from 0

`urls`, in any order, told apart by their first bytes: the MAT-file and the TIFF whose grid the label takes (the
file the paired raw reads; only its header is used, never its pixels). The MAT-file is parsed here (level 5
format: a 128-byte header, then one element per variable, usually zlib-compressed) with numpy and the standard
library; of a variable that is not a point table only the first bytes are read.

A marked pixel holds the row's number in the table, from 1 as MATLAB numbers rows; every other pixel is 0. Of
several rows that fall in one pixel the lowest row number is painted. With `radius`, every pixel within that many
pixels of a row's pixel is marked too. A row outside the image is refused unless `outside` says what becomes of
it. `read` paints only the region it is asked for.
"""
import struct
import zlib
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "mat5-xy-points-tiff-grid-i1217"
MAT = b"MATLAB 5.0 MAT-file"
MAT_HEADER = 128            # descriptive text, subsystem offset, version, then the endian indicator
MI_INT8, MI_INT32, MI_UINT32, MI_MATRIX, MI_COMPRESSED = 1, 5, 6, 14, 15
STORED = {1: "i1", 2: "u1", 3: "<i2", 4: "<u2", 5: "<i4", 6: "<u4", 7: "<f4", 9: "<f8", 12: "<i8", 13: "<u8"}
NUMERIC = range(6, 16)      # the array classes double, single and the eight integer types
CLASSES = {1: "cell", 2: "struct", 3: "object", 4: "char", 5: "sparse", 6: "double", 7: "single", 8: "int8",
           9: "uint8", 10: "int16", 11: "uint16", 12: "int32", 13: "uint32", 14: "int64", 15: "uint64",
           16: "function handle", 17: "opaque"}
OPAQUE = 17                 # the one class whose element has no dimensions before its name
LOGICAL, COMPLEX = 0x02, 0x08       # bits of the array flags' second byte
HEAD = 4096                 # bytes of a variable read (and inflated) to learn its name, class and dimensions
MAX_POINTS = 1_000_000      # a table of more rows is not a list of marked points
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
ORIGINS = {
    1.0: "MATLAB's pixel coordinates: pixels are counted from 1 and a whole number is a pixel's centre",
    0.0: "pixels are counted from 0 and a whole number is a pixel's centre (array indices)",
    0.5: "pixels are counted from 0 and a whole number is a pixel's corner: the image spans 0 to its width (ImageJ)",
}
OUTSIDE = ("refuse", "edge", "drop")
AXES = ("zyx", "yx")
RADIUS_MAX = 16
SHOWN = 40                  # variables listed in an error before the list is cut
URLS = ("urls are, in any order: one MATLAB v5 MAT-file that holds the point table and the one-plane TIFF the "
        "points were placed on (the file the paired raw reads)")
Index = int | slice


# ---- the MAT-file

class _Var(NamedTuple):
    """A top-level variable: what its header says, and its values when it is a point table."""
    name: str
    mclass: int
    flags: int
    dims: tuple[int, ...]
    xy: np.ndarray | None       # (N, 2) float64: column 1 and column 2; None of a variable that is no point table
    why: str                    # why it is not one

    def describe(self) -> str:
        kind = "logical" if self.flags & LOGICAL else CLASSES.get(self.mclass, f"class {self.mclass}")
        what = f"{self.name!r} ({kind} {list(self.dims)}"
        if self.xy is not None and len(self.xy):
            what += f": {_spans(self.xy)}"
        return what + ")"


def _spans(xy: np.ndarray) -> str:
    """The least and greatest value of each column (a column of only NaN has none)."""
    def span(v: np.ndarray) -> str:
        v = v[np.isfinite(v)]
        return f"{v.min():g} to {v.max():g}" if v.size else "no finite value"
    return f"column 1 (x) {span(xy[:, 0])}, column 2 (y) {span(xy[:, 1])}"


def _tag(buf: bytes, pos: int) -> tuple[int, int, int, int]:
    """(type, byte count, data offset, next element's offset) of the sub-element whose tag is at `pos`. A small
    element (1 to 4 data bytes) packs type and count into the first word and the data into the second."""
    word, = struct.unpack_from("<I", buf, pos)
    if word >> 16:
        if word >> 16 > 4:
            raise ValueError(f"a small data element of {word >> 16} bytes")
        return word & 0xFFFF, word >> 16, pos + 4, pos + 8
    n, = struct.unpack_from("<I", buf, pos + 4)
    return word, n, pos + 8, pos + 8 + n + (-n % 8)


def _variable(fh: BinaryIO, mtype: int, n: int) -> _Var | None:
    """The variable whose top-level element (type `mtype`, `n` bytes after its tag) starts at the file's position:
    its name, class and dimensions from the element's first HEAD bytes, and all of it only when it is a point
    table. None for an element without a name (an empty one, or an opaque object)."""
    first = fh.read(min(n, HEAD))
    if mtype == MI_COMPRESSED:
        inflate = zlib.decompressobj()
        buf = inflate.decompress(first, HEAD)
    elif mtype == MI_MATRIX:
        buf = struct.pack("<II", mtype, n) + first
    else:
        raise ValueError(f"type {mtype}, neither miMATRIX ({MI_MATRIX}) nor miCOMPRESSED ({MI_COMPRESSED})")
    inner, size = struct.unpack_from("<II", buf, 0)
    if inner != MI_MATRIX:
        raise ValueError(f"an element of type {inner} where a miMATRIX ({MI_MATRIX}) belongs")
    if size == 0:
        return None
    t, count, start, pos = _tag(buf, 8)
    if t != MI_UINT32 or count != 8:
        raise ValueError(f"array flags of type {t} and {count} bytes, not miUINT32 and 8")
    word, = struct.unpack_from("<I", buf, start)
    mclass, flags = word & 0xFF, (word >> 8) & 0xFF
    if mclass == OPAQUE:
        return None
    t, count, start, pos = _tag(buf, pos)
    if t != MI_INT32 or count % 4:
        raise ValueError(f"dimensions of type {t} and {count} bytes, not miINT32")
    dims = struct.unpack_from(f"<{count // 4}i", buf, start)
    t, count, start, pos = _tag(buf, pos)
    if t != MI_INT8 or start + count > len(buf):
        raise ValueError(f"a name of type {t} and {count} bytes, not miINT8 within the first {len(buf)} bytes")
    name = buf[start:start + count].decode("latin-1")
    why = ("not a numeric array" if mclass not in NUMERIC else "logical" if flags & LOGICAL else
           "complex" if flags & COMPLEX else
           "not of N rows and 2 columns" if len(dims) != 2 or dims[1] != 2 else
           f"of more than {MAX_POINTS} rows" if dims[0] > MAX_POINTS else "")
    if why:
        return _Var(name, mclass, flags, dims, None, why)
    rest = fh.read(n - len(first))          # a point table is small: all of its element
    if mtype == MI_COMPRESSED:
        buf += inflate.decompress(inflate.unconsumed_tail + rest) + inflate.flush()
    else:
        buf += rest
    t, count, start, _ = _tag(buf, pos)
    if t not in STORED:
        raise ValueError(f"variable {name!r}: its data is of type {t}, not a numeric type")
    stored = np.dtype(STORED[t])            # MATLAB stores a double array in a narrower type when the values fit
    if count != dims[0] * 2 * stored.itemsize or start + count > len(buf):
        raise ValueError(f"variable {name!r}: its data is {count} bytes of {stored}, of which {len(buf) - start} "
                         f"are there, not {dims[0] * 2} values")
    xy = np.frombuffer(buf, stored, dims[0] * 2, start).reshape((dims[0], 2), order="F").astype(np.float64)
    return _Var(name, mclass, flags, dims, xy, "")


def _variables(fh: BinaryIO, url: str) -> list[_Var]:
    """The named variables of a MAT-file, in file order."""
    fh.seek(0)
    head = fh.read(MAT_HEADER)
    if len(head) < MAT_HEADER or head[:len(MAT)] != MAT:
        raise ValueError(f"{url}: not a MATLAB v5 MAT-file: it starts {head[:20]!r}")
    if head[126:128] != b"IM":
        raise ValueError(f"{url}: endian indicator {head[126:128]!r}, not b'IM': a big-endian (b'MI') or damaged "
                         "MAT-file, which this snippet does not read")
    found, pos = [], MAT_HEADER
    while True:
        tag = fh.read(8)
        if not tag:
            return found
        try:
            if len(tag) < 8:
                raise ValueError("the file ends inside its tag")
            mtype, n = struct.unpack("<II", tag)
            var = _variable(fh, mtype, n)
        except (ValueError, struct.error, zlib.error) as e:
            raise ValueError(f"{url}: the element at byte {pos} is not a MAT v5 variable: {e}") from None
        if var is not None:
            found.append(var)
        pos += 8 + n                        # top-level elements follow each other without padding
        fh.seek(pos)


# ---- the TIFF

def _grid(tif: tifffile.TiffFile, url: str) -> tuple[int, int]:
    """(height, width) of a TIFF that holds one plane: one page, whose series has no axis longer than 1 besides
    its rows, columns and samples. Only the header and the first two IFDs are read."""
    page, series = tif.pages[0], tif.series[0]
    h, w = int(page.imagelength), int(page.imagewidth)
    sizes = dict(zip(series.axes, series.shape))
    lead = [n for a, n in zip(series.axes, series.shape) if a not in "YXS"]
    if (tif.pages.is_multipage or len(tif.series) != 1 or (sizes.get("Y"), sizes.get("X")) != (h, w)
            or any(n != 1 for n in lead)):
        raise ValueError(
            f"{url}: a TIFF of {'several pages' if tif.pages.is_multipage else '1 page'} and {len(tif.series)} "
            f"series; tifffile reads series 0 as axes {series.axes!r} {tuple(series.shape)}. The points of the "
            "table have an x and a y and no plane, channel or time, so they are marked on a TIFF that holds ONE "
            "plane only (one page; YX, or with axes of length 1 before it)")
    return h, w


# ---- the array

def _disc(radius: int) -> list[tuple[np.ndarray, np.ndarray]]:
    """The pixel offsets (dy, dx) within `radius`, in groups of equal distance, the farthest group first."""
    d = np.arange(-radius, radius + 1)
    dy, dx = (v.ravel() for v in np.meshgrid(d, d, indexing="ij"))
    d2 = dy * dy + dx * dx
    return [(dy[d2 == v], dx[d2 == v]) for v in np.unique(d2[d2 <= radius * radius])[::-1].tolist()]


class _Points:
    """Instance ids on one plane: each kept row's number at its pixel, or in a disc around it; every other pixel
    0."""
    access: str = "plane"       # the plane costs no bytes (the table is read at open): the harness may search it
    voxel_size_nm: dict[str, float] | None = None   # the table states no pixel size; the grid's raw states its own

    def __init__(self, h: int, w: int, ids: np.ndarray, rows: np.ndarray, cols: np.ndarray, radius: int,
                 axes: str) -> None:
        self.axes: str = axes
        self.shape: tuple[int, ...] = (1, h, w) if axes == "zyx" else (h, w)
        self.dtype: np.dtype = np.dtype("uint32")
        flat = rows * w + cols
        order = np.lexsort((ids, flat))                     # by pixel, row by row, and by id inside a pixel
        first = np.ones(order.size, bool)
        first[1:] = flat[order][1:] != flat[order][:-1]     # the lowest row number of each pixel
        order = order[first]
        self._ids = ids[order].astype(np.uint32)
        self._r, self._c = rows[order], cols[order]         # sorted by row
        self._radius = radius
        self._disc = _disc(radius)
        self.n_rows: int = int(ids.size)                    # rows marked
        self.n_pixels: int = int(order.size)                # pixels they mark at radius 0

    def _paint(self, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 (ends excluded). A pixel in reach of several points takes the nearest,
        measured between pixels, and the lower row number of two equally near: each pixel is decided alone, so a
        region reads as the same pixels of the whole array."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        width, reach = x1 - x0, self._radius
        a, b = np.searchsorted(self._r, [y0 - reach, y1 + reach])      # the points whose rows reach the region
        near = (self._c[a:b] >= x0 - reach) & (self._c[a:b] < x1 + reach)
        ids, r, c = self._ids[a:b][near], self._r[a:b][near], self._c[a:b][near]
        if not ids.size:
            return out
        for dy, dx in self._disc:                           # nearer groups are painted later, over farther ones
            y, x = (r[None, :] + dy[:, None]).ravel(), (c[None, :] + dx[:, None]).ravel()
            value = np.broadcast_to(ids, (dy.size, ids.size)).ravel()
            inside = (y >= y0) & (y < y1) & (x >= x0) & (x < x1)
            flat, value = (y[inside] - y0) * width + (x[inside] - x0), value[inside]
            order = np.lexsort((value, flat))
            flat, value = flat[order], value[order]
            first = np.ones(flat.size, bool)
            first[1:] = flat[1:] != flat[:-1]               # of the points equally near a pixel, the lowest row
            out.reshape(-1)[flat[first]] = value[first]
        return out

    def read(self, region: dict[str, Index]) -> np.ndarray:
        h, w = self.shape[-2:]
        rows = np.arange(h)[region.get("y", slice(None))]   # an int out of range raises, as numpy
        cols = np.arange(w)[region.get("x", slice(None))]
        ys, xs = np.atleast_1d(rows), np.atleast_1d(cols)
        if ys.size and xs.size:
            y0, x0 = int(ys.min()), int(xs.min())
            box = self._paint(y0, int(ys.max()) + 1, x0, int(xs.max()) + 1)
            plane = box[np.ix_(ys - y0, xs - x0)].reshape(rows.shape + cols.shape)
        else:
            plane = np.zeros(rows.shape + cols.shape, self.dtype)
        if self.axes == "yx":
            return plane
        planes = np.arange(1)[region.get("z", slice(None))]
        if planes.ndim == 0:
            return plane
        return np.broadcast_to(plane, planes.shape + plane.shape).copy()


# ---- open

def _open(io: IO, url: str) -> tuple[BinaryIO, bytes]:
    """The file, read by range where it can be and staged whole where not, and its first bytes."""
    try:
        fh = io.open(url)
        head = fh.read(MAT_HEADER)
    except NeedsFetch:
        fh = open(io.fetch(url), "rb")
        head = fh.read(MAT_HEADER)
    fh.seek(0)
    return fh, head


def _number(v: float) -> str:
    return f"{v:g}"


def _pixels(xy: np.ndarray, origin: float) -> tuple[np.ndarray, np.ndarray]:
    """(row, column) of every point, counted from 0, as whole numbers held in float64 (NaN stays NaN)."""
    return np.floor(xy[:, 1] - origin + 0.5), np.floor(xy[:, 0] - origin + 0.5)


def _outside(xy: np.ndarray, origin: float, h: int, w: int) -> np.ndarray:
    """Which points do not fall in a pixel of the image (a point that is not a finite number is outside)."""
    row, col = _pixels(xy, origin)
    return ~((row >= 0) & (row < h) & (col >= 0) & (col < w))


def _origins(xy: np.ndarray, h: int, w: int) -> str:
    """What each origin means for this table on this image: the span of the image and the rows left outside."""
    return "; ".join(
        f"origin {_number(o)} ({what}): the image spans x {_number(o - 0.5)} to {_number(o - 0.5 + w)} and y "
        f"{_number(o - 0.5)} to {_number(o - 0.5 + h)}, {int(_outside(xy, o, h, w).sum())} of the {len(xy)} rows "
        "fall outside it" for o, what in ORIGINS.items())


def open_array(src: Source, io: IO) -> Array:
    key, origin = src.params.get("key"), src.params.get("origin")
    radius, outside, axes = src.params.get("radius", 0), src.params.get("outside", "refuse"), src.params.get(
        "axes", "zyx")
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= RADIUS_MAX:
        raise ValueError(f"params.radius must be a whole number of pixels from 0 to {RADIUS_MAX}, got {radius!r}")
    if outside not in OUTSIDE:
        raise ValueError(f"params.outside must be one of {', '.join(OUTSIDE)}, got {outside!r}")
    if axes not in AXES:
        raise ValueError(f"params.axes must be 'zyx' (one z plane, the default) or 'yx', got {axes!r}")
    if origin is not None and (isinstance(origin, bool) or not isinstance(origin, (int, float))
                               or float(origin) not in ORIGINS):
        raise ValueError(f"params.origin must be 1, 0 or 0.5, got {origin!r}: the coordinate that the table gives "
                         "the centre of the image's first (upper left) pixel. "
                         + "; ".join(f"{_number(o)}: {what}" for o, what in ORIGINS.items()))
    if key is not None and not isinstance(key, str):
        raise ValueError(f"params.key must be the name of a variable of the MAT-file, as text, got {key!r}")
    if len(src.urls) != 2 or src.urls[0] == src.urls[1]:
        raise ValueError(f"{NAME}: {URLS}; got {len(src.urls)}: {', '.join(src.urls) or 'no urls'}")

    found: list[_Var] | None = None
    size: tuple[int, int] | None = None
    mat_url = tif_url = ""
    for url in src.urls:
        fh, head = _open(io, url)
        with fh:
            if head[:4] in TIFF:
                if size is not None:
                    raise ValueError(f"{NAME}: two TIFFs are bound, {tif_url} and {url}; {URLS}")
                try:
                    with tifffile.TiffFile(fh) as tif:
                        size, tif_url = _grid(tif, url), url
                except tifffile.TiffFileError as e:
                    raise ValueError(f"{url} starts as a TIFF and is not read as one ({e})") from None
            elif head[:len(MAT)] == MAT:
                if found is not None:
                    raise ValueError(f"{NAME}: two MAT-files are bound, {mat_url} and {url}; {URLS}")
                found, mat_url = _variables(fh, url), url
            elif head[:8] == b"\x89HDF\r\n\x1a\n" or head[:10] == b"MATLAB 7.3":
                raise ValueError(f"{url} is a MATLAB v7.3 file (HDF5), which this snippet does not read; {URLS}")
            else:
                raise ValueError(f"{url} is neither a TIFF nor a MATLAB v5 MAT-file: it starts {head[:12]!r}; "
                                 f"{URLS}")
    if found is None or size is None:
        missing = " and ".join(w for w, got in (("a MAT-file", found), ("a TIFF", size)) if got is None)
        raise ValueError(f"{NAME}: {missing} is not among the urls; {URLS}; got {', '.join(src.urls)}")
    h, w = size

    holds = ", ".join(v.describe() for v in found[:SHOWN]) or "no variables"
    holds = (f"{mat_url} holds (class [rows, columns]): {holds}{', ...' if len(found) > SHOWN else ''}. "
             f"{tif_url} is {h} x {w} pixels (height x width)")
    var = next((v for v in found if v.name == key), None)
    if var is None:
        said = "params.key is not set" if key is None else f"no variable {key!r} for params.key"
        raise ValueError(f"{said}: it names the point table, a real numeric variable of N rows and 2 columns "
                         f"(column 1 x, column 2 y). {holds}")
    if var.xy is None:
        raise ValueError(f"params.key: variable {var.describe()} is {var.why}; a point table is a real numeric "
                         f"variable of N rows and 2 columns (column 1 x, column 2 y). {holds}")
    xy = var.xy
    table = f"{len(xy)} rows of {key!r} in {mat_url}"
    grid = f"{tif_url}, {h} x {w} pixels (height x width)"
    if origin is None:
        raise ValueError(f"params.origin is not set: the coordinate that the table gives the centre of the "
                         f"image's first (upper left) pixel, 1, 0 or 0.5. The file does not say which, and each "
                         f"gives a label of the right shape; what wrote or reads the table says it. The {table} "
                         f"span {_spans(xy)}, on {grid}. {_origins(xy, h, w)}. That every row falls inside does "
                         "not show an origin to be the right one")
    origin = float(origin)

    bad = np.flatnonzero(~np.isfinite(xy).all(axis=1))
    if bad.size:
        k = int(bad[0])
        raise ValueError(f"{bad.size} of the {table} are not finite numbers, the first is row {k + 1}: "
                         f"x={xy[k, 0]:g} y={xy[k, 1]:g}; such a row has no pixel and is not dropped silently")
    row, col = _pixels(xy, origin)
    out = _outside(xy, origin, h, w)
    near = out & (row >= -1) & (row <= h) & (col >= -1) & (col <= w)        # less than one pixel outside
    refused = out if outside == "refuse" else out & ~near if outside == "edge" else np.zeros(len(xy), bool)
    if refused.any():
        k = int(np.flatnonzero(refused)[0])
        far = int((out & ~near).sum())
        raise ValueError(
            f"{int(out.sum())} of the {table} fall outside {grid}, with origin {_number(origin)}: the first "
            f"{'refused ' if outside == 'edge' else ''}is row {k + 1} at x={xy[k, 0]:g} y={xy[k, 1]:g}, pixel "
            f"column {int(col[k])} row {int(row[k])} counted from 0. The table spans {_spans(xy)}. "
            f"Rows less than one pixel beyond the image's edge: {int(near.sum())}; rows farther out: {far}. "
            f"{_origins(xy, h, w)}. A row outside is refused, not dropped: the TIFF may not be the image "
            "the points were placed on, or the origin another. Where the table is this image's and its origin is "
            "known, params.outside says what becomes of such rows: 'edge' marks a row less than one pixel "
            "outside on the nearest pixel of the image's edge (a click on the border) and still refuses one "
            "farther out; 'drop' leaves every row outside unmarked")
    keep = ~out if outside == "drop" else np.ones(len(xy), bool)
    ids = np.arange(1, len(xy) + 1, dtype=np.int64)[keep]
    rows = np.clip(row[keep], 0, h - 1).astype(np.int64)     # only 'edge' has rows left to clip
    cols = np.clip(col[keep], 0, w - 1).astype(np.int64)
    return _Points(h, w, ids, rows, cols, radius, axes)

