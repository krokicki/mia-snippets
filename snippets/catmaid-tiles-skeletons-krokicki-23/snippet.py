"""One CATMAID image stack, read from the stack's own description (`<catmaid>/<project>/stack/<stack>/info`), as
one of three arrays on the same zyx grid:

- `layer: tiles` (the default): the stack's pixels. The stack info names the tile mirrors, and a further url, the
  `image_base` of one of them, says which is read (so the binding names the host the tiles come from); the tiles
  of a mirror of tile source type 1 (`<image_base><section>/<row>_<col>_<zoom>.<ext>`, one grey JPEG per tile) are
  placed at row * tile_height, col * tile_width of their section's plane, the plane is cut to the stack's
  `dimension`, and the sections are stacked along z by number. Only zoom level 0 is read, and only the tiles a
  region overlaps.
  A section for which the mirror has no folder (its directory index is read once) is a black plane, as CATMAID
  shows it; a tile missing from a section that has a folder raises.
- `layer: skeletons`: the treenodes of the skeletons named by the further urls (the project's skeleton list
  `<catmaid>/<project>/skeletons/`, or `.../skeletons/<id>/compact-detail` documents one by one), each marked at
  its voxel with its skeleton's id.
- `layer: connectors`: the synapse connectors linked to those skeletons, each marked at its voxel with its
  connector id.

Project coordinates (nm) become voxels by the stack info alone: (coordinate - translation) / resolution.
`open_array` reads the stack info and, for the two label layers, the skeleton documents; no tile.
"""
import json
import math
import re
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Literal, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

LAYERS = ("tiles", "skeletons", "connectors")
BROKEN = ("keep", "drop")
JPEG = b"\xff\xd8\xff"
SYNAPTIC = (0, 1)        # compact-detail's relation of a connector link: 0 presynaptic_to, 1 postsynaptic_to
PARALLEL = 4             # files asked for at once, the harness's own number
TILES_KEPT = 64          # decoded tiles kept between reads (17 MB of 512 x 512 tiles)
DETAIL = re.compile(r"/skeletons/(\d+)/compact-detail(?:\?|$)")
INFO = re.compile(r"/stack/\d+/info/?(?:\?|$)")
S = TypeVar("S")
T = TypeVar("T")


def _together(work: Callable[[S], T], items: list[S]) -> list[T]:
    """`work` on each item, several at once when there are several; the results in the items' order."""
    if len(items) < 2:
        return [work(item) for item in items]
    with ThreadPoolExecutor(PARALLEL) as pool:
        return list(pool.map(work, items))


def _json(io: IO, url: str) -> object:
    """The JSON document at `url`. A CATMAID API answers no range request, so the document is taken whole."""
    data = io.fetch(url).read_bytes()
    try:
        return json.loads(data)
    except ValueError:
        raise ValueError(f"{url}: not a JSON document, it starts {data[:60]!r}") from None


def _by_position(doc: dict) -> list[dict]:
    return sorted(doc.get("mirrors") or [], key=lambda m: m.get("position", 0))


def _mirrors(doc: dict) -> str:
    """The stack's tile mirrors as an error names them, the default first."""
    return "; ".join(f"{m.get('title')!r} (id {m.get('id')}, {m.get('image_base')}, tile source type "
                     f"{m.get('tile_source_type')}, .{m.get('file_extension')}, {m.get('tile_height')} x "
                     f"{m.get('tile_width')})" for m in _by_position(doc)) or "none"


class _Stack:
    """What a stack info says: the grid, where project coordinates fall on it, and which sections it calls broken."""

    def __init__(self, url: str, doc: object, broken: str):
        needed = ("dimension", "resolution", "mirrors")
        if not isinstance(doc, dict) or any(k not in doc for k in needed):
            found = sorted(doc)[:20] if isinstance(doc, dict) else type(doc).__name__
            raise ValueError(f"{url}: not a CATMAID stack info (<catmaid>/<project id>/stack/<stack id>/info, a "
                             f"JSON object with {', '.join(needed)}); it holds {found}")
        if doc.get("orientation", 0) != 0:
            raise ValueError(f"{url}: stack orientation {doc['orientation']} (1 is XZ, 2 is ZY); this snippet "
                             "reads XY stacks (orientation 0) only")
        self.url, self.doc = url, doc
        self.size = {k: int(doc["dimension"][k]) for k in "zyx"}
        self.resolution = {k: float(doc["resolution"][k]) for k in "zyx"}
        self.translation = {k: float((doc.get("translation") or {}).get(k, 0.0)) for k in "zyx"}
        self.broken = sorted(int(z) for z in doc.get("broken_slices") or {})
        if broken not in BROKEN:
            raise ValueError(f"broken_sections {broken!r}: one of {', '.join(BROKEN)}; the stack lists these "
                             f"sections as broken: {self.broken or 'none'}")
        # the stack's section number of every plane of the array
        self.sections = [z for z in range(self.size["z"]) if broken == "keep" or z not in set(self.broken)]
        self.plane_of = {z: k for k, z in enumerate(self.sections)}
        self.shape = (len(self.sections), self.size["y"], self.size["x"])
        self.voxel_size_nm = dict(self.resolution)

    def mirror(self, base: str) -> dict:
        """The tile mirror whose image_base is the url `base` (a closing / or none is the same url)."""
        chosen = [m for m in _by_position(self.doc) if str(m.get("image_base")).rstrip("/") == base.rstrip("/")]
        if not chosen:
            raise ValueError(f"{base}: not the image_base of a tile mirror of {self.url}; the stack offers: "
                             f"{_mirrors(self.doc)}")
        m = chosen[0]
        if m.get("tile_source_type") != 1 or str(m.get("file_extension")).lower() not in ("jpg", "jpeg"):
            raise ValueError(f"{self.url}: mirror {m.get('title')!r} has tile source type "
                             f"{m.get('tile_source_type')} and .{m.get('file_extension')} tiles; this snippet "
                             "reads type 1 (<image_base><section>/<row>_<col>_<zoom>.<ext>) with JPEG tiles. The "
                             f"stack offers: {_mirrors(self.doc)}")
        return m

    def voxel(self, x: float, y: float, z: float) -> tuple[int, int, int]:
        """(section, row, column) of a project coordinate in nm. A pixel spans [i, i + 1) stack units in x and y,
        as CATMAID draws it; z is a section's number times the resolution, taken to the nearest section."""
        at = {k: (v - self.translation[k]) / self.resolution[k] for k, v in (("z", z), ("y", y), ("x", x))}
        return math.floor(at["z"] + 0.5), math.floor(at["y"]), math.floor(at["x"])


def _span(sel: int | slice, n: int) -> tuple[range, bool]:
    """A region's selection on an axis of length n as the indices it takes, and whether it keeps the axis."""
    if isinstance(sel, slice):
        return range(n)[sel], True
    k = range(n)[sel]      # IndexError when out of range, like numpy
    return range(k, k + 1), False


class _Grid:
    """An array on the stack's grid whose `_block` gives one plane's rows [y0, y1) and columns [x0, x1)."""

    axes = "zyx"
    access: Literal["chunk", "plane", "file"] = "chunk"   # any region costs only what it overlaps

    def __init__(self, stack: _Stack, dtype: np.dtype):
        self._stack, self.dtype = stack, np.dtype(dtype)
        self.shape, self.voxel_size_nm = stack.shape, stack.voxel_size_nm

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        (zs, keep_z), (ys, keep_y), (xs, keep_x) = (_span(region.get(k, slice(None)), n)
                                                    for k, n in zip(self.axes, self.shape))
        out = np.zeros((len(zs), len(ys), len(xs)), self.dtype)
        if out.size:
            y0, y1, x0, x1 = min(ys), max(ys) + 1, min(xs), max(xs) + 1
            rows, cols = np.array(ys) - y0, np.array(xs) - x0
            plain = ys.step == 1 and xs.step == 1
            for i, k in enumerate(zs):
                block = self._block(k, y0, y1, x0, x1)
                out[i] = block if plain else block[np.ix_(rows, cols)]
        return out[tuple(slice(None) if keep else 0 for keep in (keep_z, keep_y, keep_x))]

    def _block(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        raise NotImplementedError


class _Tiles(_Grid):
    def __init__(self, stack: _Stack, io: IO, mirror: dict):
        super().__init__(stack, np.dtype(np.uint8))
        self._io = io
        self._base = str(mirror["image_base"]).rstrip("/") + "/"
        self._ext = str(mirror["file_extension"])
        self._th, self._tw = int(mirror["tile_height"]), int(mirror["tile_width"])
        self._kept: OrderedDict[tuple[int, int, int], np.ndarray] = OrderedDict()
        self._held: set[int] | None = None      # the sections the mirror has a folder for, listed at the first read

    def _holds(self, section: int) -> bool:
        """Whether the mirror has a folder for the section, by its directory index (one request, at the first
        read). A stack may lack whole sections; CATMAID shows them in its placeholder colour."""
        if self._held is None:
            self._held = {int(n[:-1]) for n in self._io.list(self._base) if n.endswith("/") and n[:-1].isdigit()}
            if not self._held:
                raise ValueError(f"{self._base}: the mirror's index lists no section folder (<section>/); this "
                                 "snippet reads <image_base><section>/<row>_<col>_<zoom>.<ext>")
        return section in self._held

    def _tile(self, at: tuple[int, int, int]) -> np.ndarray:
        """Tile (section, row, column) of zoom level 0, decoded."""
        url = f"{self._base}{at[0]}/{at[1]}_{at[2]}_0.{self._ext}"
        data = self._io.fetch(url).read_bytes()
        if data[:3] != JPEG:
            raise ValueError(f"{url}: not a JPEG file, it starts {data[:16]!r}")
        a = np.asarray(imagecodecs.jpeg_decode(data))
        if a.shape != (self._th, self._tw) or a.dtype != np.uint8:
            raise ValueError(f"{url}: decoded to {a.dtype} {a.shape}; the stack info states grey 8-bit tiles of "
                             f"{self._th} x {self._tw}")
        return a

    def _block(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        section = self._stack.sections[k]
        if not self._holds(section):
            return np.zeros((y1 - y0, x1 - x0), np.uint8)      # a section without tiles is black
        wanted = [(section, r, c) for r in range(y0 // self._th, (y1 - 1) // self._th + 1)
                  for c in range(x0 // self._tw, (x1 - 1) // self._tw + 1)]
        missing = [at for at in wanted if at not in self._kept]
        tiles = dict(zip(missing, _together(self._tile, missing)))
        out = np.empty((y1 - y0, x1 - x0), np.uint8)
        for at in wanted:
            tile = tiles[at] if at in tiles else self._kept[at]
            top, left = at[1] * self._th, at[2] * self._tw
            ya, yb, xa, xb = max(y0, top), min(y1, top + self._th), max(x0, left), min(x1, left + self._tw)
            out[ya - y0:yb - y0, xa - x0:xb - x0] = tile[ya - top:yb - top, xa - left:xb - left]
        for at in wanted[-TILES_KEPT:]:      # the tiles of the last read stay: a neighbouring box shares them
            self._kept[at] = tiles[at] if at in tiles else self._kept[at]
            self._kept.move_to_end(at)
        while len(self._kept) > TILES_KEPT:
            self._kept.popitem(last=False)
        return out


class _Marks(_Grid):
    """Points (plane, row, column, id), each marked with its id: on its one pixel, or with `radius` on every pixel
    whose centre is within that many pixels, a pixel in reach of several points taking the nearest (the lowest id
    when they are equally near, so a region reads the same whatever box asks for it)."""

    def __init__(self, stack: _Stack, points: np.ndarray, radius: int):
        ids = points[:, 3]
        super().__init__(stack, np.dtype(np.uint32 if ids.max(initial=0) < 2 ** 32 else np.uint64))
        points = points[np.lexsort((ids, points[:, 0]))]          # by plane, then by id
        self._points, self._radius = points, radius
        self._from = np.searchsorted(points[:, 0], np.arange(stack.shape[0] + 1))

    def _block(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        r = self._radius
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        p = self._points[self._from[k]:self._from[k + 1]]
        p = p[(p[:, 1] >= y0 - r) & (p[:, 1] < y1 + r) & (p[:, 2] >= x0 - r) & (p[:, 2] < x1 + r)]
        if r == 0:
            out[p[::-1, 1] - y0, p[::-1, 2] - x0] = p[::-1, 3]    # the lowest id is written last
            return out
        nearest = np.full(out.shape, r * r + 1, np.int64)         # squared distance to the point a pixel holds
        for _, y, x, ident in p.tolist():
            ya, yb, xa, xb = max(y - r, y0), min(y + r + 1, y1), max(x - r, x0), min(x + r + 1, x1)
            d2 = (np.arange(ya, yb)[:, None] - y) ** 2 + (np.arange(xa, xb)[None, :] - x) ** 2
            box = (slice(ya - y0, yb - y0), slice(xa - x0, xb - x0))
            closer = d2 < nearest[box]
            out[box][closer] = ident
            nearest[box][closer] = d2[closer]
        return out


def _skeleton_urls(io: IO, urls: list[str], layer: str) -> dict[int, str]:
    """Skeleton id -> its compact-detail url, from skeleton lists (`.../skeletons/`) and compact-detail urls."""
    forms = ("a project's skeleton list <catmaid>/<project id>/skeletons/ (every skeleton in it), or one "
             "<catmaid>/<project id>/skeletons/<skeleton id>/compact-detail?with_connectors=true per skeleton")
    if not urls:
        raise ValueError(f"layer {layer!r} needs skeleton urls beside the stack info url: {forms}")
    found: dict[int, str] = {}
    for url in urls:
        if url.endswith("/skeletons/"):
            ids = _json(io, url)
            if not isinstance(ids, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
                raise ValueError(f"{url}: not a CATMAID skeleton list (a JSON list of skeleton ids)")
            found.update({i: f"{url}{i}/compact-detail?with_connectors=true" for i in ids})
        elif (m := DETAIL.search(url)) is not None:
            if layer == "connectors" and "with_connectors=true" not in url.partition("?")[2].split("&"):
                raise ValueError(f"{url}: layer 'connectors' needs the document with its connectors, "
                                 ".../compact-detail?with_connectors=true")
            found[int(m[1])] = url
        else:
            raise ValueError(f"{url}: not a skeleton url; this snippet takes {forms}")
    if not found:
        raise ValueError(f"no skeleton: the skeleton list is empty ({', '.join(urls)})")
    return dict(sorted(found.items()))


def _points(stack: _Stack, io: IO, skeletons: dict[int, str], layer: str, virtual: bool) -> np.ndarray:
    """(plane, row, column, id) of every mark, as int64 rows. Skeletons: one per treenode, id the skeleton's; with
    `virtual` also one where an edge crosses each section between its two nodes. Connectors: one per connector."""
    def load(url: str) -> list:
        doc = _json(io, url)
        if (not isinstance(doc, list) or len(doc) < 2 or not all(isinstance(part, list) for part in doc[:2])
                or any(not isinstance(n, list) or len(n) < 6 for n in doc[0])
                or any(not isinstance(c, list) or len(c) < 6 for c in doc[1])):
            raise ValueError(f"{url}: not a CATMAID compact-detail document ([nodes, connectors, ...] with nodes "
                             "[id, parent, user, x, y, z, radius, confidence] and connectors [treenode, "
                             "connector, relation, x, y, z])")
        return doc

    def placed(what: str, x: float, y: float, z: float) -> tuple[int, int, int] | None:
        """(plane, row, column), or None in a section the array leaves out; outside the stack raises."""
        section, row, col = stack.voxel(x, y, z)
        size = stack.size
        if not (0 <= section < size["z"] and 0 <= row < size["y"] and 0 <= col < size["x"]):
            raise ValueError(f"{what} at ({x}, {y}, {z}) nm is voxel (z {section}, y {row}, x {col}), outside the "
                             f"stack's {size['z']} x {size['y']} x {size['x']} (z, y, x; {stack.url})")
        plane = stack.plane_of.get(section)
        return None if plane is None else (plane, row, col)

    rows: list[tuple[int, int, int, int]] = []
    seen: dict[int, tuple[float, float, float]] = {}
    other: dict[int, int] = {}
    for (skeleton, url), doc in zip(skeletons.items(), _together(load, list(skeletons.values()))):
        if layer == "connectors":
            for _, connector, relation, x, y, z in (c[:6] for c in doc[1]):
                if relation not in SYNAPTIC:
                    other[relation] = other.get(relation, 0) + 1
                elif connector not in seen:
                    seen[connector] = (x, y, z)
                    if (at := placed(f"{url}: connector {connector}", x, y, z)) is not None:
                        rows.append((*at, connector))
            continue
        nodes = {n[0]: n for n in doc[0]}
        for node, parent, _, x, y, z in (n[:6] for n in doc[0]):
            if (at := placed(f"{url}: treenode {node}", x, y, z)) is not None:
                rows.append((*at, skeleton))
            if virtual and parent is not None:
                if parent not in nodes:
                    raise ValueError(f"{url}: treenode {node} names parent {parent}, which the document lacks")
                px, py, pz = nodes[parent][3:6]
                here, there = stack.voxel(x, y, z)[0], stack.voxel(px, py, pz)[0]
                for section in range(min(here, there) + 1, max(here, there)):
                    t = (section - there) / (here - there)
                    zs = stack.translation["z"] + section * stack.resolution["z"]
                    at = placed(f"{url}: edge {parent}-{node}", px + t * (x - px), py + t * (y - py), zs)
                    if at is not None:
                        rows.append((*at, skeleton))
    if other:
        raise ValueError("connector links that are no synapse (compact-detail relation 2 is a gap junction, -1 "
                         f"any other; this layer marks 0 presynaptic and 1 postsynaptic): {dict(sorted(other.items()))} "
                         "links by relation")
    points = np.array(rows, np.int64).reshape(-1, 4)
    if len(points) and points[:, 3].min() < 1:
        raise ValueError(f"an id below 1 ({int(points[:, 3].min())}) cannot be told from the unmarked 0")
    return points


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    layer = params.get("layer", "tiles")
    if layer not in LAYERS:
        raise ValueError(f"layer {layer!r}: one of {', '.join(LAYERS)}")
    # the urls in any order: skeleton lists, compact-detail documents and the stack info are told by their paths,
    # and any other url is taken as a tile mirror's image_base
    marks = [u for u in src.urls if u.endswith("/skeletons/") or DETAIL.search(u)]
    infos = [u for u in src.urls if u not in marks and INFO.search(u)]
    bases = [u for u in src.urls if u not in marks and u not in infos]
    if len(infos) != 1:
        raise ValueError(f"{len(infos)} stack info urls ({', '.join(infos) or 'none'}) among {list(src.urls)}: "
                         "exactly one is needed, <catmaid>/<project id>/stack/<stack id>/info")
    stack = _Stack(infos[0], _json(io, infos[0]), params.get("broken_sections", "keep"))
    unused = [k for k in ("radius", "virtual_nodes") if layer == "tiles" and k in params]
    if unused:
        raise ValueError(f"params {unused} do not apply to layer 'tiles' (radius: skeletons and connectors; "
                         "virtual_nodes: skeletons)")
    if layer == "tiles":
        if marks:
            raise ValueError(f"layer 'tiles' takes the stack info url and a tile mirror's image_base; got "
                             f"{len(marks)} skeleton urls as well, which go with layer 'skeletons' or 'connectors'")
        if len(bases) != 1:
            raise ValueError(f"layer 'tiles' needs, beside the stack info url, the image_base of the one tile "
                             f"mirror to read, as a url of the binding (the tiles are read from its host); got "
                             f"{bases or 'none'}. The stack offers: {_mirrors(stack.doc)}")
        return _Tiles(stack, io, stack.mirror(bases[0]))
    if bases:
        raise ValueError(f"layer {layer!r} reads no tile and takes the stack info url and skeleton urls only; "
                         f"got {bases} as well (a tile mirror's image_base goes with layer 'tiles')")
    radius, virtual = params.get("radius", 0), params.get("virtual_nodes", False)
    if isinstance(radius, bool) or not isinstance(radius, int) or radius < 0:
        raise ValueError(f"radius {radius!r}: a whole number of pixels, 0 or more")
    if not isinstance(virtual, bool) or (virtual and layer != "skeletons"):
        raise ValueError(f"virtual_nodes {virtual!r}: true or false, and only for layer 'skeletons'")
    skeletons = _skeleton_urls(io, marks, layer)
    return _Marks(stack, _points(stack, io, skeletons, layer, virtual), radius)
