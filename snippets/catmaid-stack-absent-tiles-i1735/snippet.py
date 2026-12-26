"""One CATMAID image stack, as its stack info document describes it (`<catmaid>/<project>/stack/<stack>/info`):
the tile volume of one of its mirrors, or the manual tracings of the project marked on the same grid.

Without `marks` the array is the raw volume, `zyx` uint8 with the info's `dimension` and `resolution`. The second
url is the `image_base` of one of the info's mirrors, a tile source of type 1: one grey JPEG (or PNG) tile per
file, `<image_base><section>/<row>_<col>_<zoom>.<ext>`, of which the zoom-0 tiles are placed at
(row * tile_height, col * tile_width) and cut to the stack's dimension (the tile grid is larger). `read` fetches
only the tiles its region overlaps. A section the info lists under `broken_slices` has no tiles and reads as 0.

Two kinds of zoom-0 tile hold no image, and their tile_height x tile_width area reads as 0, as CATMAID draws the
stack's placeholder colour there. That is missing data, not dark tissue, and the array names each one it met
(`zeroed_tiles`, `description`, a warning):

- a tile file that the mirror serves with no bytes at all (HTTP 200, length 0);
- a tile the mirror says is not there (404 or 410), where the index of its section's folder
  (`<image_base><section>/`) answers and does not list the tile. The index is asked for at the first such tile of
  a section, once, and kept. Where it lists the tile, lists no zoom-0 tile at all, or is itself not there, the
  read raises naming the tile: the mirror then does not say that the tile is missing.

Any other answer raises: a 5xx, bytes that are neither a JPEG nor a PNG, a tile of the wrong size. Nothing is
filled in from the coarser zoom levels.

With `marks: nodes` or `marks: connectors` the array is a label on that grid. The second url is the project's
skeleton list (`<catmaid>/<project>/skeletons/`); each listed skeleton's `compact-detail` JSON is fetched at the
first `read`. A treenode marks its pixel with its skeleton's id (uint32), a connector (synapse) marks its pixel
with 1 (uint8); every other pixel is 0. Project coordinates (nm) become pixels by the info's `translation` and
`resolution`.

`open_array` reads the stack info (and, for a label, the skeleton list) and no pixel.
"""
import json
import operator
import re
import warnings

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MARKS = ("nodes", "connectors")
JPEG = b"\xff\xd8\xff"
PNG = b"\x89PNG\r\n\x1a\n"
KEPT_TILES = 64          # decoded tiles kept between reads (16 MiB of 512x512 tiles)
BATCH = 32               # tiles asked for in one io.read_many: those a read needs next, never more than are kept
GONE = (404, 410)        # what a host answers for a file or a folder it does not have
NAMED = 20               # tiles read as 0 that `description` names; `zeroed_tiles` has all of them


def _json(io: IO, url: str, what: str) -> object:
    """The JSON document at `url`, staged whole (the CATMAID API answers no range request)."""
    data = io.fetch(url).read_bytes()
    try:
        return json.loads(data)
    except ValueError as e:
        raise ValueError(f"{url}: not JSON, so not {what} ({e}); it starts {data[:60]!r}") from None


def _status(error: Exception) -> int | None:
    """The HTTP status of an error `io` raised for a host's answer (it raises its client's status error), else None."""
    return getattr(getattr(error, "response", None), "status_code", None)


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

    def _begin(self, sections: list[int], y0: int, y1: int, x0: int, x1: int) -> None:
        """Told once per read, before any `_fill`: the sections it will fill, in order, and the (y, x) box of each."""

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = set(region) - set(self.axes)
        if unknown:
            raise KeyError(f"region names {sorted(unknown)}; the array's axes are {self.axes}")
        (zi, zd), (yi, yd), (xi, xd) = (_index(region.get(k), n, k) for k, n in zip(self.axes, self.shape))
        out = np.zeros((zi.size, yi.size, xi.size), self.dtype)
        if out.size:
            y0, x0 = int(yi.min()), int(xi.min())
            whole = _run(yi) and _run(xi)
            self._begin(zi.tolist(), y0, int(yi.max()) + 1, x0, int(xi.max()) + 1)
            for k, z in enumerate(zi.tolist()):
                if whole:
                    self._fill(out[k], z, y0, x0)
                else:   # a stepped or reversed region: its bounding box, then the pixels asked for
                    box = np.zeros((int(yi.max()) - y0 + 1, int(xi.max()) - x0 + 1), self.dtype)
                    self._fill(box, z, y0, x0)
                    out[k] = box[np.ix_(yi - y0, xi - x0)]
        return out[0 if zd else slice(None), 0 if yd else slice(None), 0 if xd else slice(None)]


class _Tiles(_Volume):
    """The zoom-0 tiles of one mirror (tile source type 1) as the stack's volume. A tile that holds no image (a
    file of no bytes, or no file where its section's index lists none) is 0 and is named in `zeroed_tiles`."""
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
        self.name = re.compile(rf"\d+_\d+_0\.{re.escape(self.ext)}/?")     # a zoom-0 tile in a section's index
        self.kept: dict[tuple[int, int, int], np.ndarray] = {}
        self.zeroed: dict[tuple[int, int, int], str] = {}     # the tiles met that hold no image -> why, in a word
        self.zeroed_tiles: list[str] = []                     # their urls, in the order met
        self.indexes: dict[int, frozenset[str]] = {}          # section -> the zoom-0 tiles its index lists
        self.ahead: list[tuple[int, int, int]] = []           # the tiles of the read under way, in its order
        self.at = 0                                           # how far into `ahead` the read has asked

    @property
    def description(self) -> str:
        """What the array did that its shape does not say: the tiles it read as 0 because they hold no image."""
        said = (f"zoom-0 tiles of the CATMAID mirror {self.base}; a tile file of no bytes, and a tile the mirror "
                "says is not there (404, 410) that the index of its section's folder does not list, read as 0 over "
                "the tile's area: missing data, not dark tissue. ")
        tiles = self.zeroed_tiles
        if not tiles:
            return said + "No such tile met so far"
        named = ", ".join(f"{url} ({why})" for url, why in zip(tiles[:NAMED], self.zeroed.values()))
        return said + f"{len(tiles)} met so far: {named}" + (
            f", and {len(tiles) - NAMED} more (zeroed_tiles has all)" if len(tiles) > NAMED else "")

    def _url(self, z: int, row: int, col: int) -> str:
        return f"{self.base}{z}/{row}_{col}_0.{self.ext}"

    def _decode(self, url: str, data: bytes) -> np.ndarray:
        if data[:3] == JPEG:
            tile = imagecodecs.jpeg_decode(data)
        elif data[:8] == PNG:
            tile = imagecodecs.png_decode(data)
        else:   # bytes that are no image (an error page, a cut file) are a fault, not a gap in the data
            raise ValueError(f"{url}: {len(data)} bytes that are neither a JPEG nor a PNG (it starts {data[:8]!r}); "
                             "only a tile file of no bytes at all, or a tile the mirror does not have and its "
                             "section's index does not list, reads as 0")
        if tile.ndim != 2 or tile.dtype != self.dtype:
            raise ValueError(f"{url}: a tile of shape {tile.shape} {tile.dtype}; this snippet reads grey 8-bit "
                             "tiles as zyx uint8")
        if tile.shape[0] > self.th or tile.shape[1] > self.tw:
            raise ValueError(f"{url}: a {tile.shape[0]}x{tile.shape[1]} tile, larger than the "
                             f"{self.th}x{self.tw} the stack info gives this mirror")
        return tile

    def _one(self, url: str) -> bytes | None:
        """One tile file whole, or None where its host says it is not there (404, 410)."""
        try:
            return self.io.fetch(url).read_bytes()     # io checks the length it was told, so empty is not cut short
        except Exception as e:
            if _status(e) not in GONE:
                raise       # a 5xx, a refused request: a fault of the host, not a gap in the data
            return None

    def _bodies(self, urls: list[str]) -> list[bytes | None]:
        """The tile files, asked for together; None for one its host says is not there (404, 410)."""
        many = getattr(self.io, "read_many", None)      # a harness pinned before read_many has none
        if many is not None:
            try:
                return many(urls)
            except NeedsFetch:      # a host that states no length or takes no Range: each file whole
                pass
        return [self._one(url) for url in urls]

    def _listed(self, z: int, url: str) -> frozenset[str]:
        """The zoom-0 tiles that the index of section z's folder lists, asked for once per section and kept. It is
        asked only for a tile (`url`) the mirror says is not there. An index that is not there itself, or that
        lists no zoom-0 tile, does not say which tiles the section holds, and raises naming the tile."""
        if z not in self.indexes:
            folder = f"{self.base}{z}/"
            gone = f"{url}: the mirror says this tile is not there (404 or 410)"
            try:
                names = self.io.list(folder)
            except Exception as e:
                if _status(e) not in GONE:
                    raise
                raise ValueError(f"{gone}, and its section's folder {folder} answers {_status(e)} too: the mirror "
                                 f"has no section {z}, and the stack info does not list it under broken_slices "
                                 f"({sorted(self.stack.broken)}). Only a section the stack info calls broken, a "
                                 "tile file of no bytes, or a tile that its section's index does not list reads "
                                 "as 0") from None
            tiles = frozenset(n.rstrip("/") for n in names if self.name.fullmatch(n))
            if not tiles:
                raise ValueError(f"{gone}, and the index of its section's folder {folder} lists {len(names)} names "
                                 f"and no zoom-0 tile (<row>_<col>_0.{self.ext}){', e.g. ' if names else ''}"
                                 f"{str(names[:5]) if names else ''}: it does not say which tiles the section "
                                 "holds, so the tile is not read as 0")
            self.indexes[z] = tiles
        return self.indexes[z]

    def _zero(self, key: tuple[int, int, int], url: str, why: str, seen: str) -> None:
        """A tile that holds no image: 0 over its area from here on, and made known."""
        self.zeroed[key] = why
        self.zeroed_tiles.append(url)
        warnings.warn(f"{url}: {seen}; its {self.th} x {self.tw} area reads as 0, which is missing data, not dark "
                      f"tissue (tile {len(self.zeroed_tiles)} read so by this array)", stacklevel=2)

    def _load(self, keys: list[tuple[int, int, int]]) -> None:
        """Ask for these tiles together; each is then kept decoded, or known to hold no image, or the read raises."""
        urls = [self._url(*key) for key in keys]
        for key, url, data in zip(keys, urls, self._bodies(urls)):
            if data is None:        # not there: a gap in the data only where the section's own index says so
                name, folder = url.rsplit("/", 1)[1], f"{self.base}{key[0]}/"
                listed = self._listed(key[0], url)
                if name in listed:
                    raise ValueError(f"{url}: the mirror says this tile is not there (404 or 410), while the index "
                                     f"of its section's folder {folder} lists {name}: the host does not serve a "
                                     "tile it says it holds. That is a fault of the host, not a gap in the data, "
                                     "and is not read as 0")
                self._zero(key, url, "absent", "the mirror says this tile is not there (404 or 410), and the index "
                           f"of its section's folder {folder}, which lists {len(listed)} zoom-0 tiles, does not "
                           "list it")
            elif not data:          # a file with no image in it
                self._zero(key, url, "empty file", "the mirror serves this tile as a file of no bytes")
            else:
                tile = self._decode(url, data)
                if len(self.kept) >= KEPT_TILES:
                    del self.kept[next(iter(self.kept))]
                self.kept[key] = tile

    def _begin(self, sections: list[int], y0: int, y1: int, x0: int, x1: int) -> None:
        rows, cols = range(y0 // self.th, (y1 - 1) // self.th + 1), range(x0 // self.tw, (x1 - 1) // self.tw + 1)
        self.ahead = [(z, row, col) for z in sections if z not in self.stack.broken for row in rows for col in cols]
        self.at = 0

    def _batch(self, key: tuple[int, int, int]) -> list[tuple[int, int, int]]:
        """`key` and the tiles the read under way needs after it that are not held yet, BATCH at most: a box
        several sections deep asks for the tiles of its next sections with those of this one."""
        batch = [key]
        try:
            i = self.ahead.index(key, self.at)
        except ValueError:
            return batch
        while (i := i + 1) < len(self.ahead) and len(batch) < BATCH:
            if self.ahead[i] not in self.kept and self.ahead[i] not in self.zeroed:
                batch.append(self.ahead[i])
        self.at = i
        return batch

    def _tile(self, z: int, row: int, col: int) -> np.ndarray | None:
        """The decoded zoom-0 tile, or None where the tile holds no image (an empty file, or no file and none
        listed): none of its pixels exist (`_fill` leaves them 0)."""
        key = (z, row, col)
        if key not in self.kept and key not in self.zeroed:
            self._load(self._batch(key))
        return self.kept.get(key)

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
                if tile is None:      # no image: missing data, 0 over the whole tile like a broken section
                    out[a - y0:b - y0, c - x0:d - x0] = 0
                    continue
                if tile.shape[0] < b - ty or tile.shape[1] < d - tx:
                    raise ValueError(f"{self._url(z, row, col)}: a {tile.shape[0]}x{tile.shape[1]} "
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
