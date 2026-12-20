"""A tiled image TIFF and the tiled TIFF of label ids that belongs to it but lies on its own pixel grid, the two
related by the 3x3 affine matrix of a small csv file. One snippet reads both, so that both can be presented as the
same window of the image's grid.

    urls: [<image tiff>]                                the image: `cyx`, a page per channel (`yx` for one page)
    urls: [<label tiff>, <matrix csv>, <image tiff>]    the label: `yx`, on the image's y/x grid

The matrix M maps an image pixel to a label pixel, x being the column and y the row in both:

    (x', y', 1) = M * (x, y, 1)

Image pixel (row y, column x) holds the one stored id of the label pixel whose centre is nearest to (x', y'), a
pixel's index being the coordinate of its centre, and 0 where that point lies outside the label. No id is
interpolated, averaged or voted on. Of the image TIFF the label reads only the header (its y/x size and pixel
size), never a pixel.

`params.window` `[first row, first column, rows, columns]` presents that box of the image's level 0 instead of
all of it, the same box for the image and for its label: for an image that is a small cutout on a large blank
canvas. Values are as stored; a read fetches by range and decodes only the tiles it lands on.
"""
from collections import OrderedDict

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-tiled-label-affine-csv-tiff-grid-i1386"
NM = {"pm": 1e-3, "Å": 0.1, "nm": 1.0, "µm": 1e3, "μm": 1e3, "um": 1e3, "mm": 1e6, "cm": 1e7, "m": 1e9}   # OME units
BLOCK = 1024                # a read is made in pieces of at most BLOCK x BLOCK image pixels
CACHE_BYTES = 128 << 20     # decoded tiles kept, per opened file, between pieces and reads
CSV_BYTES = 1 << 16         # a matrix file is a few lines; a longer second url is not one


def _text(data: bytes, n: int = 200) -> str:
    """The start of a file's bytes as it goes into an error message: cut, with `?` for what is not plain text."""
    return "".join(chr(b) if 32 <= b < 127 else " | " if b == 10 else "" if b == 13 else "?" for b in data[:n])


def _tiff(url: str, io: IO, which: str) -> tuple[tifffile.TiffFile, str]:
    """The TIFF opened by range (`chunk`), or staged whole where it cannot be read by range (`file`)."""
    try:
        try:
            return tifffile.TiffFile(io.open(url)), "chunk"
        except NeedsFetch:      # a server without Range, a deflated zip member
            return tifffile.TiffFile(io.fetch(url)), "file"
    except tifffile.TiffFileError as e:
        raise ValueError(f"the {which}, and {url} does not open as a TIFF ({e}); {NAME} takes urls [image tiff] "
                         "for the image and [label tiff, matrix csv, image tiff] for the label") from e


def _matrix(url: str, io: IO) -> np.ndarray:
    """The csv's 3x3 affine matrix (rows of three numbers; the third row, 0 0 1, may be left out)."""
    try:
        with io.open(url) as fh:
            data = fh.read(CSV_BYTES + 1)
    except NeedsFetch:          # a server without Range, a deflated zip member
        data = io.fetch(url).read_bytes()[:CSV_BYTES + 1]
    what = f"the second url is the matrix csv, {url}"
    if len(data) > CSV_BYTES:
        raise ValueError(f"{what}: it is longer than {CSV_BYTES} bytes and starts {_text(data)!r}; {NAME} takes "
                         "urls [label tiff, matrix csv, image tiff], the csv holding 3 rows of 3 numbers")
    lines = [ln for ln in data.decode("utf-8-sig", "replace").splitlines() if ln.strip()]
    try:
        rows = [[float(v) for v in ln.replace(";", ",").replace("\t", ",").split(",") if v.strip()] for ln in lines]
    except ValueError:
        rows = []
    if len(rows) not in (2, 3) or any(len(r) != 3 for r in rows):
        raise ValueError(f"{what}: it does not hold 3 rows of 3 comma-separated numbers (or the 2 rows above "
                         f"0,0,1); it holds {len(lines)} line(s): {_text(data)!r}")
    m = np.array(rows + [[0.0, 0.0, 1.0]] * (3 - len(rows)), np.float64)
    if not np.all(np.isfinite(m)) or not np.array_equal(m[2], [0.0, 0.0, 1.0]):
        raise ValueError(f"{what}: its third row is {rows[-1]}, not 0,0,1, or a number is not finite; {NAME} "
                         f"takes an affine matrix: {_text(data)!r}")
    if abs(np.linalg.det(m[:2, :2])) < 1e-12:
        raise ValueError(f"{what}: the matrix maps the plane onto a line or a point (determinant 0): {_text(data)!r}")
    return m


def _pixel_nm(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """An OME-TIFF's PhysicalSizeX/Y of its first image in nm; None for any other file or one that does not say."""
    out: dict[str, float] = {}
    if tif.is_ome and tif.ome_metadata:
        try:
            img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
            px = (img[0] if isinstance(img, list) else img)["Pixels"]
            for a in "yx":
                v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
                if v and unit in NM and float(v) > 0:
                    out[a] = float(v) * NM[unit]
        except (KeyError, TypeError, ValueError):
            return None
    return out if len(out) == 2 else None


def _said(url: str, tif: tifffile.TiffFile) -> str:
    s = tif.series[0]
    return f"{url}: tifffile series 0 axes {s.axes!r} {tuple(s.shape)} {s.dtype}, {len(tif.series)} series"


def _filled(level: tifffile.TiffPageSeries) -> str:
    """Where the level's data lies, as far as its tile table shows it: the box of the tiles that are not stored at
    the size most of its tiles have (a tile of one value compresses to one size). For the error that lists the
    windows a binding can choose from; header only."""
    key = level.keyframe
    if not key.is_tiled:
        return "It is stored in strips, so its header does not show where its data lies."
    th, tw = int(key.tilelength), int(key.tilewidth)
    rows, cols = int(key.imagelength), int(key.imagewidth)
    down, across = -(-rows // th), -(-cols // tw)
    counts = [np.asarray(page.databytecounts, np.int64) for page in level.pages if page is not None]
    if not counts or any(c.size == 0 or c.size % (down * across) for c in counts):
        return "Its pages do not all list their tiles, so its header does not show where its data lies."
    sizes = np.concatenate([c.reshape(-1, down, across) for c in counts])       # (pages x samples, down, across)
    values, n = np.unique(sizes, return_counts=True)
    blank, most = int(values[np.argmax(n)]), int(n.max())
    said = f"Its tiles are {th} x {tw}, {down} x {across} of them on each of {sizes.shape[0]} page(s)"
    if 2 * most < sizes.size:
        return (f"{said}; no stored size is that of most tiles (the commonest, {blank} B, is that of {most} of "
                f"{sizes.size}), so its header does not show a blank canvas.")
    other = (sizes != blank).any(axis=0)
    if not other.any():
        return f"{said}, every one stored in {blank} B: the header shows no data."
    ys, xs = np.flatnonzero(other.any(axis=1)), np.flatnonzero(other.any(axis=0))
    y0, x0 = int(ys[0]) * th, int(xs[0]) * tw
    y1, x1 = min((int(ys[-1]) + 1) * th, rows), min((int(xs[-1]) + 1) * tw, cols)
    return (f"{said}; {most} of the {sizes.size} tiles are stored in {blank} B (the size of a tile of one value), "
            f"and the tiles stored otherwise on any page lie in tile rows {ys[0]}..{ys[-1]} and columns "
            f"{xs[0]}..{xs[-1]}: window [{y0}, {x0}, {y1 - y0}, {x1 - x0}] holds all of them.")


def _window(params: dict, url: str, level: tifffile.TiffPageSeries) -> tuple[int, int, int, int]:
    """(first row, first column, rows, columns) of the image's level 0 that is presented: params.window, or all."""
    key = level.keyframe
    rows, cols = int(key.imagelength), int(key.imagewidth)
    w = params.get("window")
    if w is None:
        return 0, 0, rows, cols
    if (not isinstance(w, (list, tuple)) or len(w) != 4 or any(type(v) is not int for v in w)
            or w[0] < 0 or w[1] < 0 or w[2] < 1 or w[3] < 1 or w[0] + w[2] > rows or w[1] + w[3] > cols):
        raise ValueError(
            f"params.window {w!r} is not a box of the image: {NAME} takes [first row, first column, rows, columns], "
            f"four whole numbers, inside level 0 of the image TIFF {url}, which has {rows} rows x {cols} columns "
            f"(window [0, 0, {rows}, {cols}], or no window, is all of it). {_filled(level)}")
    return int(w[0]), int(w[1]), int(w[2]), int(w[3])


def _grid(url: str, io: IO, params: dict) -> tuple[tuple[int, int, int, int], dict[str, float] | None, str]:
    """(window, pixel size, what the file says) of the image TIFF: level 0 of series 0. Header only."""
    tif, _ = _tiff(url, io, "third url is the image TIFF whose y/x grid the label is presented on")
    with tif:
        return _window(params, url, tif.series[0].levels[0]), _pixel_nm(tif), _said(url, tif)


class _Tiles:
    """Level 0 of series 0 of a tiled TIFF whose pages hold one sample each: its tiles, fetched by range and
    decoded when a read lands on them, the last CACHE_BYTES of them kept."""

    def __init__(self, url: str, io: IO, which: str):
        self.tif, self.access = _tiff(url, io, which)
        try:
            self._init(url, io, which)
        except Exception:
            self.tif.close()
            raise

    def _init(self, url: str, io: IO, which: str) -> None:
        tif = self.tif
        s = tif.series[0].levels[0]
        key = s.keyframe
        self.url, self.said, self.level = url, _said(url, tif), s
        takes = f"the {which}, and {NAME} takes there tiled pages of one sample each (YX)"
        if (key.axes != "YX" or len(s.axes) != len(s.shape)
                or tuple(s.shape[-2:]) != (key.imagelength, key.imagewidth)):
            raise ValueError(f"{takes}, but its pages are {key.axes!r} {tuple(key.shape)}: {self.said}")
        if not key.is_tiled or key.imagedepth != 1 or key.tiledepth != 1:
            raise ValueError(f"{takes}, but the pages are stored in strips or in tiles with depth, which {NAME} "
                             f"does not read by region: {self.said}")
        self.outer = "".join(a for a, n in zip(s.axes[:-2], s.shape[:-2]) if n > 1)    # the axes that count pages
        self.n_pages = int(np.prod(s.shape[:-2], dtype=np.int64))
        self.rows, self.cols = int(key.imagelength), int(key.imagewidth)
        self.th, self.tw = int(key.tilelength), int(key.tilewidth)
        self.across, self.down = -(-self.cols // self.tw), -(-self.rows // self.th)
        self.dtype = np.dtype(s.dtype).newbyteorder("=")
        self._key, self._decode, self._jpegtables = key, key.decode, key.jpegtables
        # several tiles in one call where the harness has it and the file is read by range (never a zip member)
        self._many = getattr(io, "read_many", None) if self.access == "chunk" and "::" not in url else None
        self._tables: dict[int, tuple[tuple[int, ...], tuple[int, ...]]] = {}
        self._cache: OrderedDict[tuple[int, int], np.ndarray | None] = OrderedDict()
        self._held = 0
        # as many tiles decoded at once as the cache may hold
        self.batch = max(1, min(64, CACHE_BYTES // (self.th * self.tw * self.dtype.itemsize)))
        self._table(0)

    def close(self) -> None:
        self.tif.close()

    def __del__(self) -> None:      # the harness never closes arrays; the file's handle goes with the array
        tif = getattr(self, "tif", None)
        if tif is not None:
            tif.close()

    def _table(self, k: int) -> tuple[tuple[int, ...], tuple[int, ...]]:
        """(offsets, byte counts) of the tiles of page k; read once per page."""
        if k not in self._tables:
            page = self.level.pages[k]
            if page is None or page.keyframe.hash != self._key.hash:
                raise ValueError(f"{self.url}: page {k} of the series is missing or is not laid out like its "
                                 f"first page: {self.said}")
            offsets, counts = tuple(page.dataoffsets), tuple(page.databytecounts)
            want = self.across * self.down
            if len(offsets) != want or len(counts) != want:
                raise ValueError(f"{self.url}: page {k} lists {len(offsets)} tiles, its size needs {want}")
            self._tables[k] = offsets, counts
        return self._tables[k]

    def _bodies(self, k: int, tiles: list[int]) -> list[bytes]:
        """The stored bytes of tiles of page k, asked for together where the harness reads several ranges in one
        call."""
        offsets, counts = self._table(k)
        spans = [(offsets[i], offsets[i] + counts[i]) for i in tiles]
        if self._many is not None:
            bodies = self._many([(self.url, a, b) for a, b in spans])
        else:
            fh, bodies = self.tif.filehandle, []
            for a, b in spans:
                fh.seek(a)
                bodies.append(fh.read(b - a))
        for i, (a, b), body in zip(tiles, spans, bodies):
            if body is None or len(body) != b - a:
                raise OSError(f"{self.url}: tile {i} of page {k} is {b - a} bytes at {a}, of which "
                              f"{0 if body is None else len(body)} were read; the file ends early or is not there")
        return bodies

    def load(self, k: int, tiles: list[int]) -> None:
        """Decode into the cache those of page k's `tiles` it does not hold. A tile the file leaves out is None
        (zeros)."""
        offsets, counts = self._table(k)
        new = [i for i in tiles if (k, i) not in self._cache]
        stored = [i for i in new if counts[i] and offsets[i]]
        for i in new:
            self._cache[(k, i)] = None
        for i, body in zip(stored, self._bodies(k, stored)):
            tile, _, (_, h, w, _) = self._decode(body, i, jpegtables=self._jpegtables)
            if tile is not None:
                # as stored: tifffile cuts a tile at the page's edge to the rows and columns the page has
                self._cache[(k, i)] = np.asarray(tile).reshape(h, w).astype(self.dtype, copy=False)
                self._held += h * w * self.dtype.itemsize

    def tile(self, k: int, i: int) -> np.ndarray | None:
        """A loaded tile; its first pixel is page pixel (i // across * th, i % across * tw)."""
        self._cache.move_to_end((k, i))
        return self._cache[(k, i)]

    def trim(self) -> None:
        while self._held > CACHE_BYTES and self._cache:
            _, tile = self._cache.popitem(last=False)
            self._held -= 0 if tile is None else tile.nbytes

    def box(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 of page k, from the tiles that overlap them."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        need = [ty * self.across + tx for ty in range(y0 // self.th, (y1 - 1) // self.th + 1)
                for tx in range(x0 // self.tw, (x1 - 1) // self.tw + 1)]
        for a in range(0, len(need), self.batch):
            self.load(k, need[a:a + self.batch])
            for i in need[a:a + self.batch]:
                data = self.tile(k, i)
                if data is None:
                    continue
                ty0, tx0 = (i // self.across) * self.th, (i % self.across) * self.tw
                ya, yb = max(y0, ty0), min(y1, ty0 + data.shape[0])
                xa, xb = max(x0, tx0), min(x1, tx0 + data.shape[1])
                if ya < yb and xa < xb:
                    out[ya - y0:yb - y0, xa - x0:xb - x0] = data[ya - ty0:yb - ty0, xa - tx0:xb - tx0]
            self.trim()
        return out


def _selected(region: dict[str, int | slice], axes: str, shape: tuple[int, ...]) -> tuple[list, list[np.ndarray]]:
    """The region's selection per axis (all of an axis it does not name) and the indices each selects, as numpy
    selects them (ints, steps, reversed and empty slices; IndexError for an int out of range)."""
    sel = [region.get(a, slice(None)) for a in axes]
    return sel, [np.atleast_1d(np.arange(n)[s]) for s, n in zip(sel, shape)]


class _Image:
    """The image TIFF's level 0, a page per channel, or the window of it."""

    def __init__(self, tiles: _Tiles, params: dict):
        if tiles.outer not in ("", "C"):
            raise ValueError(f"the only url is the image TIFF, and {NAME} takes there one page (yx) or a page per "
                             f"channel (cyx), but its pages run along {tiles.outer!r}: {tiles.said}")
        self._tiles = tiles
        self._y0, self._x0, h, w = _window(params, tiles.url, tiles.level)
        self.axes = "cyx" if tiles.outer else "yx"
        self.shape = (tiles.n_pages, h, w) if tiles.outer else (h, w)
        self.dtype, self.access = tiles.dtype, tiles.access
        self.voxel_size_nm = _pixel_nm(tiles.tif)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sel, idx = _selected(region, self.axes, self.shape)
        pages = idx[0] if self.axes == "cyx" else np.zeros(1, np.int64)
        ys, xs = idx[-2] + self._y0, idx[-1] + self._x0
        out = np.zeros((len(pages), len(ys), len(xs)), self.dtype)
        for n, k in enumerate(pages):
            for i in range(0, len(ys), BLOCK):          # in pieces, so that a stepped read holds no whole plane
                for j in range(0, len(xs), BLOCK):
                    y, x = ys[i:i + BLOCK], xs[j:j + BLOCK]
                    ya, xa = int(y.min()), int(x.min())
                    box = self._tiles.box(int(k), ya, int(y.max()) + 1, xa, int(x.max()) + 1)
                    out[n, i:i + BLOCK, j:j + BLOCK] = box[np.ix_(y - ya, x - xa)]
        full = out if self.axes == "cyx" else out[0]
        return full[tuple(slice(None) if isinstance(s, slice) else 0 for s in sel)]


class _Placed:
    """The label TIFF's one page of ids, looked up through the matrix on the image's grid or the window of it."""

    def __init__(self, tiles: _Tiles, matrix: np.ndarray,
                 grid: tuple[tuple[int, int, int, int], dict[str, float] | None, str]):
        first = f"the first url is the label and {NAME} takes there one tiled page of integer ids (YX)"
        if tiles.n_pages != 1:
            raise ValueError(f"{first}, but its series holds {tiles.n_pages} pages: {tiles.said}. The urls are "
                             "[label tiff, matrix csv, image tiff]")
        if tiles.dtype.kind not in "biu":
            raise ValueError(f"{first}, but its dtype is {tiles.dtype}: {tiles.said}")
        self._tiles, self._m = tiles, matrix
        (self._y0, self._x0, ny, nx), nm, grid_said = grid
        self.axes, self.shape = "yx", (ny, nx)
        self.dtype, self.access = tiles.dtype, tiles.access
        self.voxel_size_nm = nm
        # the corner pixels of what is presented, in the label: a matrix that puts all of it beside the label is
        # the wrong file, the wrong direction or the wrong order of x and y
        xa, xb, ya, yb = self._x0, self._x0 + nx - 1, self._y0, self._y0 + ny - 1
        corners = np.array([[xa, ya, 1], [xb, ya, 1], [xa, yb, 1], [xb, yb, 1]], np.float64) @ matrix.T
        self.corners = [(float(x), float(y)) for x, y, _ in corners]
        lo, hi = corners[:, :2].min(axis=0), corners[:, :2].max(axis=0)
        if hi[0] < -0.5 or hi[1] < -0.5 or lo[0] >= tiles.cols - 0.5 or lo[1] >= tiles.rows - 0.5:
            scale = float(np.sqrt(abs(np.linalg.det(matrix[:2, :2]))))
            raise ValueError(
                f"the matrix puts no pixel of the image on the label. {NAME} takes M as image pixel -> label "
                "pixel, (x', y', 1) = M * (x, y, 1) with x the column and y the row."
                f"\n  matrix {matrix[:2].tolist()}, {scale:.6g} label pixels per image pixel"
                f"\n  image (third url) rows {ya}..{yb}, columns {xa}..{xb} are presented: {grid_said}"
                f"\n  label (first url) {tiles.rows} rows x {tiles.cols} columns: {tiles.said}"
                f"\n  the corners (x min,y min), (x max,y min), (x min,y max), (x max,y max) of what is presented "
                "map to label (x', y') " + ", ".join(f"({x:.1f}, {y:.1f})" for x, y in self.corners))

    def _piece(self, ys: np.ndarray, xs: np.ndarray) -> np.ndarray:
        """The ids of image rows `ys` and columns `xs`, shape (len(ys), len(xs))."""
        m, t = self._m, self._tiles
        x, y = xs.astype(np.float64)[None, :], ys.astype(np.float64)[:, None]
        # the label pixel whose centre is nearest: a pixel's index is the coordinate of its centre
        cx = np.floor(m[0, 0] * x + m[0, 1] * y + m[0, 2] + 0.5).astype(np.int64)
        cy = np.floor(m[1, 0] * x + m[1, 1] * y + m[1, 2] + 0.5).astype(np.int64)
        out = np.zeros(cx.shape, self.dtype)
        inside = np.flatnonzero((cx >= 0) & (cx < t.cols) & (cy >= 0) & (cy < t.rows))
        if inside.size == 0:
            return out
        cx, cy = cx.ravel()[inside], cy.ravel()[inside]
        tile = (cy // t.th) * t.across + cx // t.tw
        order = np.argsort(tile, kind="stable")
        inside, cx, cy, tile = inside[order], cx[order], cy[order], tile[order]
        starts = np.concatenate(([0], np.flatnonzero(np.diff(tile)) + 1, [tile.size]))
        t.load(0, [int(tile[a]) for a in starts[:-1]])
        flat = out.reshape(-1)
        for a, b in zip(starts[:-1], starts[1:]):
            i = int(tile[a])
            data = t.tile(0, i)
            if data is not None:
                ty0, tx0 = (i // t.across) * t.th, (i % t.across) * t.tw
                flat[inside[a:b]] = data[cy[a:b] - ty0, cx[a:b] - tx0]
        t.trim()
        return out

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sel, (ys, xs) = _selected(region, self.axes, self.shape)
        ys, xs = ys + self._y0, xs + self._x0       # rows and columns of the image's level 0
        out = np.zeros((len(ys), len(xs)), self.dtype)
        for i in range(0, len(ys), BLOCK):
            for j in range(0, len(xs), BLOCK):
                out[i:i + BLOCK, j:j + BLOCK] = self._piece(ys[i:i + BLOCK], xs[j:j + BLOCK])
        return out[tuple(slice(None) if isinstance(s, slice) else 0 for s in sel)]


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) == 1:
        tiles = _Tiles(src.urls[0], io, "only url is the image TIFF")
        try:
            return _Image(tiles, src.params)
        except Exception:
            tiles.close()
            raise
    if len(src.urls) != 3:
        raise ValueError(f"{NAME} takes one url, [image tiff], for the image, or three, [label tiff, matrix csv, "
                         "image tiff], for the label: the tiled TIFF of label ids, the csv with the 3x3 affine that "
                         "maps an image pixel (x, y) to a label pixel, and the image TIFF whose y/x grid the label "
                         f"is presented on; got {len(src.urls)}: {list(src.urls)}")
    label_url, csv_url, image_url = src.urls
    matrix = _matrix(csv_url, io)
    grid = _grid(image_url, io, src.params)
    tiles = _Tiles(label_url, io, "first url is the label TIFF")
    try:
        return _Placed(tiles, matrix, grid)
    except Exception:
        tiles.close()
        raise
