"""One CATMAID image stack, as its stack info document describes it (`<catmaid>/<project>/stack/<stack>/info`):
the tile volume of one of its mirrors, or the manual tracings of the project marked on the same grid.

Without `marks` the array is the raw volume, `zyx` uint8 with the info's `dimension` and `resolution`. The second
url is the `image_base` of one of the info's mirrors, a tile source of type 1: one grey JPEG (or PNG) tile per
file, `<image_base><section>/<row>_<col>_<zoom>.<ext>`, of which the zoom-0 tiles are placed at
(row * tile_height, col * tile_width) and cut to the stack's dimension (the tile grid is larger). `read` fetches
only the tiles its region overlaps. A section the info lists under `broken_slices` has no tiles and reads as 0.

A tile file that the mirror serves with no bytes at all (HTTP 200, length 0) holds no image: its
tile_height x tile_width area reads as 0, as CATMAID draws the stack's placeholder colour there. That is missing
data, not dark tissue. A file with bytes that is neither a JPEG nor a PNG still raises, and so does a tile the
mirror does not have (its 404).

With `marks: nodes` or `marks: connectors` the array is a label on that grid. The second url is the project's
skeleton list (`<catmaid>/<project>/skeletons/`); each listed skeleton's `compact-detail` JSON is fetched at the
first `read`. A treenode marks its pixel with its skeleton's id (uint32), a connector (synapse) marks its pixel
with 1 (uint8); every other pixel is 0. Project coordinates (nm) become pixels by the info's `translation` and
`resolution`.

`open_array` reads the stack info (and, for a label, the skeleton list) and no pixel.
"""
import json
import operator

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

MARKS = ("nodes", "connectors")
JPEG = b"\xff\xd8\xff"
PNG = b"\x89PNG\r\n\x1a\n"
KEPT_TILES = 64          # decoded tiles kept between reads (16 MiB of 512x512 tiles)


def _json(io: IO, url: str, what: str) -> object:
    """The JSON document at `url`, staged whole (the CATMAID API answers no range request)."""
    data = io.fetch(url).read_bytes()
    try:
        return json.loads(data)
    except ValueError as e:
        raise ValueError(f"{url}: not JSON, so not {what} ({e}); it starts {data[:60]!r}") from None


def _index(sel: object, n: int, axis: str) -> tuple[np.ndarray, bool]:
    """The indices along one axis that `sel` (an int, a slice or nothing) asks for, and whether the axis is dropped."""
    if sel is None:
        return np.arange(n), False
    if isinstance(sel, slice):
        return np.arange(n)[sel], False
    i = operator.index(sel)
    if not -n <= i < n:
        raise IndexError(f"{axis} {i} is outside the array's {n}")
    return np.array([i % n]), True


def _run(idx: np.ndarray) -> bool:
    """Whether the indices are one ascending run without gaps, which is read in place."""
    return idx.size > 0 and int(idx[-1]) - int(idx[0]) + 1 == idx.size and (idx.size == 1 or int(idx[1]) > int(idx[0]))


class _Stack:
    """What the stack info states: the grid, the voxel size, the mirrors, and how nm become pixels."""

    def __init__(self, info: object, url: str) -> None:
        if not isinstance(info, dict) or not isinstance(info.get("dimension"), dict):
            raise ValueError(f"{url}: not a CATMAID stack info (a JSON object with dimension, resolution, mirrors; "
                             "<catmaid>/<project>/stack/<stack>/info)")
        try:
            self.shape = tuple(int(info["dimension"][k]) for k in "zyx")
            self.resolution = {k: float(info["resolution"][k]) for k in "zyx"}
            translation = info.get("translation") or {}
            self.translation = {k: float(translation.get(k, 0.0)) for k in "zyx"}
            self.broken = frozenset(int(k) for k in (info.get("broken_slices") or {}))
            self.mirrors = [dict(m) for m in info.get("mirrors") or []]
        except (KeyError, TypeError, ValueError) as e:
            raise ValueError(f"{url}: the stack info has no usable dimension/resolution/mirrors "
                             f"({type(e).__name__}: {e})") from None
        if min(self.shape) < 1 or min(self.resolution.values()) <= 0:
            raise ValueError(f"{url}: dimension {info['dimension']} or resolution {info['resolution']} is not positive")
        if info.get("orientation", 0) != 0:
            raise ValueError(f"{url}: stack orientation {info['orientation']!r} (1 = XZ, 2 = ZY); this snippet reads "
                             "an XY stack (orientation 0), whose sections are z")


class _Volume:
    """A stack-shaped array; subclasses fill a (y, x) box of one section."""
    axes = "zyx"
    access = "chunk"
    dtype: np.dtype

    def __init__(self, stack: _Stack) -> None:
        self.stack = stack
        self.shape = stack.shape
        self.voxel_size_nm = dict(stack.resolution)

    def _fill(self, out: np.ndarray, z: int, y0: int, x0: int) -> None:
        raise NotImplementedError

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = set(region) - set(self.axes)
        if unknown:
            raise KeyError(f"region names {sorted(unknown)}; the array's axes are {self.axes}")
        (zi, zd), (yi, yd), (xi, xd) = (_index(region.get(k), n, k) for k, n in zip(self.axes, self.shape))
        out = np.zeros((zi.size, yi.size, xi.size), self.dtype)
        if out.size:
            y0, x0 = int(yi.min()), int(xi.min())
            whole = _run(yi) and _run(xi)
            for k, z in enumerate(zi.tolist()):
                if whole:
                    self._fill(out[k], z, y0, x0)
                else:   # a stepped or reversed region: its bounding box, then the pixels asked for
                    box = np.zeros((int(yi.max()) - y0 + 1, int(xi.max()) - x0 + 1), self.dtype)
                    self._fill(box, z, y0, x0)
                    out[k] = box[np.ix_(yi - y0, xi - x0)]
        return out[0 if zd else slice(None), 0 if yd else slice(None), 0 if xd else slice(None)]


class _Tiles(_Volume):
    """The zoom-0 tiles of one mirror (tile source type 1) as the stack's volume."""
    dtype = np.dtype("uint8")

    def __init__(self, stack: _Stack, mirror: dict, io: IO) -> None:
        super().__init__(stack)
        self.io = io
        try:
            self.base = str(mirror["image_base"])
            self.ext = str(mirror["file_extension"])
            self.th, self.tw = int(mirror["tile_height"]), int(mirror["tile_width"])
        except (KeyError, TypeError, ValueError) as e:
            raise ValueError(f"the stack info's mirror {mirror} has no usable file_extension, tile_height or "
                             f"tile_width ({type(e).__name__}: {e})") from None
        if self.th < 1 or self.tw < 1:
            raise ValueError(f"the stack info's mirror {mirror} has a tile size that is not positive")
        self.kept: dict[tuple[int, int, int], np.ndarray | None] = {}

    def _decode(self, url: str, data: bytes) -> np.ndarray:
        if data[:3] == JPEG:
            tile = imagecodecs.jpeg_decode(data)
        elif data[:8] == PNG:
            tile = imagecodecs.png_decode(data)
        else:   # bytes that are no image (an error page, a cut file) are a fault, not a gap in the data
            raise ValueError(f"{url}: {len(data)} bytes that are neither a JPEG nor a PNG (it starts {data[:8]!r}); "
                             "only a tile file of no bytes at all reads as 0")
        if tile.ndim != 2 or tile.dtype != self.dtype:
            raise ValueError(f"{url}: a tile of shape {tile.shape} {tile.dtype}; this snippet reads grey 8-bit "
                             "tiles as zyx uint8")
        if tile.shape[0] > self.th or tile.shape[1] > self.tw:
            raise ValueError(f"{url}: a {tile.shape[0]}x{tile.shape[1]} tile, larger than the "
                             f"{self.th}x{self.tw} the stack info gives this mirror")
        return tile

    def _tile(self, z: int, row: int, col: int) -> np.ndarray | None:
        """The decoded zoom-0 tile, or None where the mirror serves a file of no bytes: the tile has a file and the
        file has no image, so none of its pixels exist (`_fill` leaves them 0)."""
        key = (z, row, col)
        if key not in self.kept:
            url = f"{self.base}{z}/{row}_{col}_0.{self.ext}"
            data = self.io.fetch(url).read_bytes()     # io checks the length it was told, so empty is not cut short
            tile = self._decode(url, data) if data else None
            if len(self.kept) >= KEPT_TILES:
                del self.kept[next(iter(self.kept))]
            self.kept[key] = tile
        return self.kept[key]

    def _fill(self, out: np.ndarray, z: int, y0: int, x0: int) -> None:
        if z in self.stack.broken:
            return   # CATMAID shows no image for a broken section and the mirror holds no tiles for it
        y1, x1 = y0 + out.shape[0], x0 + out.shape[1]
        for row in range(y0 // self.th, (y1 - 1) // self.th + 1):
            for col in range(x0 // self.tw, (x1 - 1) // self.tw + 1):
                ty, tx = row * self.th, col * self.tw
                a, b = max(y0, ty), min(y1, ty + self.th)     # the part of the box this tile holds
                c, d = max(x0, tx), min(x1, tx + self.tw)
                tile = self._tile(z, row, col)
                if tile is None:      # an empty tile file: missing data, 0 over the whole tile like a broken section
                    out[a - y0:b - y0, c - x0:d - x0] = 0
                    continue
                if tile.shape[0] < b - ty or tile.shape[1] < d - tx:
                    raise ValueError(f"{self.base}{z}/{row}_{col}_0.{self.ext}: a {tile.shape[0]}x{tile.shape[1]} "
                                     f"tile does not reach row {b - 1}, column {d - 1} of the stack, which the "
                                     f"{self.th}x{self.tw} tile at ({row}, {col}) has to hold")
                out[a - y0:b - y0, c - x0:d - x0] = tile[a - ty:b - ty, c - tx:d - tx]


class _Marks(_Volume):
    """The treenodes or the connectors of the listed skeletons as points on the stack's grid."""

    def __init__(self, stack: _Stack, io: IO, list_url: str, skeletons: list[int], marks: str, radius: int) -> None:
        super().__init__(stack)
        self.io, self.list_url, self.skeletons, self.marks, self.radius = io, list_url, skeletons, marks, radius
        self.dtype = np.dtype("uint32" if marks == "nodes" else "uint8")
        self.points: np.ndarray | None = None      # rows (z, y, x, value), sorted by z; loaded at the first read

    def _pixel(self, nm: list, url: str, what: str) -> tuple[int, int, int]:
        """The voxel (z, y, x) holding a project coordinate (x, y, z in nm): the section nearest in z, and in y
        and x the pixel the point falls in (pixel i spans [i, i + 1) stack units, as CATMAID draws its tiles)."""
        s = self.stack
        x, y, z = ((float(v) - s.translation[k]) / s.resolution[k] for v, k in zip(nm, "xyz"))
        at = (int(np.floor(z + 0.5)), int(np.floor(y)), int(np.floor(x)))
        if not all(0 <= v < n for v, n in zip(at, s.shape)):
            raise ValueError(f"{url}: {what} at x, y, z = {nm} nm is voxel z, y, x = {list(at)}, outside the stack "
                             f"{list(s.shape)} (translation {s.translation}, resolution {s.resolution} from the "
                             "stack info): the tracings are not on this stack's grid")
        return at

    def _load(self) -> np.ndarray:
        rows: dict[tuple[int, int, int], int] = {}
        for skeleton in self.skeletons:
            url = f"{self.list_url}{skeleton}/compact-detail?with_connectors=true"
            detail = _json(self.io, url, "a skeleton's compact-detail")
            if not (isinstance(detail, list) and len(detail) >= 2 and all(isinstance(p, list) for p in detail[:2])):
                raise ValueError(f"{url}: not a compact-detail answer ([nodes, connectors, ...])")
            try:
                if self.marks == "nodes":      # [id, parent, user, x, y, z, radius, confidence]
                    for node in detail[0]:
                        rows[self._pixel(node[3:6], url, f"treenode {node[0]}")] = skeleton
                else:                          # [treenode, connector, relation, x, y, z]
                    for link in detail[1]:
                        rows[self._pixel(link[3:6], url, f"connector {link[1]}")] = 1
            except (IndexError, TypeError) as e:
                raise ValueError(f"{url}: a {self.marks} row without x, y, z at positions 3 to 5 "
                                 f"({type(e).__name__}: {e})") from None
        points = np.array([(*at, value) for at, value in rows.items()], np.int64).reshape(-1, 4)
        return points[np.argsort(points[:, 0], kind="stable")]

    def _fill(self, out: np.ndarray, z: int, y0: int, x0: int) -> None:
        if self.points is None:
            self.points = self._load()
        p, r = self.points, self.radius
        p = p[np.searchsorted(p[:, 0], z, "left"):np.searchsorted(p[:, 0], z, "right")]
        h, w = out.shape
        p = p[(p[:, 1] >= y0 - r) & (p[:, 1] < y0 + h + r) & (p[:, 2] >= x0 - r) & (p[:, 2] < x0 + w + r)]
        if r == 0:
            out[p[:, 1] - y0, p[:, 2] - x0] = p[:, 3]
            return
        nearest: dict[tuple[int, int], int] = {}     # squared distance to the point a pixel is marked from
        for _, py, px, value in p.tolist():
            for y in range(max(py - r, y0), min(py + r + 1, y0 + h)):
                for x in range(max(px - r, x0), min(px + r + 1, x0 + w)):
                    d = (y - py) ** 2 + (x - px) ** 2
                    if d <= r * r and d < nearest.get((y, x), r * r + 1):
                        nearest[y, x] = d
                        out[y - y0, x - x0] = value


def _offers(stack: _Stack) -> str:
    return "; ".join(f"{m.get('image_base')} (title {m.get('title')!r}, tile source type {m.get('tile_source_type')}, "
                     f"{m.get('tile_height')}x{m.get('tile_width')} .{m.get('file_extension')})"
                     for m in stack.mirrors) or "no mirror"


def open_array(src: Source, io: IO) -> Array:
    marks, radius = src.params.get("marks"), src.params.get("radius", 0)
    if marks is not None and marks not in MARKS:
        raise ValueError(f"params.marks {marks!r}: one of {list(MARKS)} for a label of the project's tracings, or "
                         "leave it out for the stack's tile volume")
    if isinstance(radius, bool) or not isinstance(radius, int) or radius < 0 or (radius and marks is None):
        raise ValueError(f"params.radius {radius!r}: a whole number of pixels >= 0, and only with params.marks "
                         "(the tile volume has no points)")
    plain = [u for u in src.urls if not u.endswith("/")]
    folders = [u for u in src.urls if u.endswith("/")]
    second = "the project's skeleton list <catmaid>/<project>/skeletons/" if marks else \
        "the image_base of one of the stack info's mirrors"
    if len(plain) != 1 or len(folders) > 1:
        raise ValueError(f"urls {list(src.urls)}: two are needed, the stack info "
                         f"(<catmaid>/<project>/stack/<stack>/info, no trailing /) and {second} (with its trailing /)")
    stack = _Stack(_json(io, plain[0], "a CATMAID stack info"), plain[0])
    if marks is None:
        if not folders:
            raise ValueError(f"urls {list(src.urls)}: add as second url the image_base of the mirror to read. "
                             f"The stack info offers: {_offers(stack)}")
        found = [m for m in stack.mirrors if str(m.get("image_base")) == folders[0]]
        if not found:
            raise ValueError(f"{folders[0]} is not the image_base of a mirror of {plain[0]}, which offers: "
                             f"{_offers(stack)}")
        if found[0].get("tile_source_type") != 1:
            raise ValueError(f"{folders[0]}: tile source type {found[0].get('tile_source_type')!r}; this snippet "
                             "reads type 1 (<image_base><section>/<row>_<col>_<zoom>.<ext>). The stack info offers: "
                             f"{_offers(stack)}")
        return _Tiles(stack, found[0], io)
    if not folders:
        raise ValueError(f"urls {list(src.urls)}: add as second url {second}, the JSON list of skeleton ids whose "
                         f"{marks} are marked")
    skeletons = _json(io, folders[0], "a CATMAID skeleton list, which the url ending in / has to be with params.marks "
                                      "(<catmaid>/<project>/skeletons/)")
    if not isinstance(skeletons, list) or not all(isinstance(s, int) and not isinstance(s, bool) and 0 < s < 2 ** 32
                                                  for s in skeletons):
        raise ValueError(f"{folders[0]}: not a list of skeleton ids (a JSON list of whole numbers, as "
                         "<catmaid>/<project>/skeletons/ answers); with params.marks the url ending in / is the "
                         f"skeleton list, not a tile mirror ({_offers(stack)})")
    return _Marks(stack, io, folders[0], skeletons, marks, radius)
