"""A label only: the morphology graph NeuroFly keeps in an SQLite file (`<stem>.db`; tables `nodes` and `edges`),
drawn as thin lines on the grid of the multi-page TIFF it was traced in (`<stem>.tif`), as a `zyx` integer label.

`urls` are the database and the TIFF, told apart by their first bytes, in any order. The TIFF is read for its
grid only (tifffile's first series, never a pixel): `(pages, rows, columns)`. The database is fetched whole and
opened read-only.

    nodes(nid INTEGER PRIMARY KEY, coord TEXT, creator, status, type, date, checked)
    edges(src INTEGER, des INTEGER, date, creator)        an edge is stored in both directions

`coord` is the JSON text `[a, b, c]` of three whole numbers that index the TIFF as tifffile reads it:
**a is the page (z), b the row (y), c the column (x)**, counted from 0. No offset, no scale.

Every node marks its voxel, and every edge the voxels of the straight line between its two nodes: one voxel per
step along the axis on which the two nodes lie furthest apart, the other two coordinates rounded, so a line is
one voxel thin and its voxels touch at a face, an edge or a corner (as the points of the file's own `segs` rows
and of the deposit's mask_N.tif blocks do). With `ids: one` (default) a marked voxel is 1; with `ids: component`
it is the number of its tree, the connected components of the graph numbered from 1 in the order of their lowest
`nid`. Every other voxel is 0. A node outside the grid is refused, never moved onto it.
"""
import json
import sqlite3
from pathlib import Path
from typing import BinaryIO, Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SQLITE_MAGIC = b"SQLite format 3\0"
TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")    # TIFF and BigTIFF, little and big endian
STACK = "ZQI"                           # tifffile's letters for the axis that counts the pages of a plain stack
COLUMNS = {"nodes": ("nid", "coord", "status"), "edges": ("src", "des")}    # what is read of each table
SHOWN_STATUS = (None, 1)                # nodes.status of a node that is drawn: every node of the files seen
LIMIT = 1 << 31                         # a coordinate at or beyond this is no voxel index of any TIFF
SHOWN = 20                              # entries listed in an error at most
IDS = {
    "one": "every voxel of the skeleton is 1 (uint8), whichever tree it belongs to",
    "component": "a voxel holds the number of its tree: the connected components of the graph, numbered from 1 "
                 "in the order of their lowest nid (uint16; uint32 above 65535 trees)",
}
Index = int | slice
T = TypeVar("T")


def _from(io: IO, url: str, take: Callable[[BinaryIO], T]) -> T:
    """What `take` reads from the file at url: by range, or from the whole file where ranges won't do."""
    try:
        with io.open(url) as f:
            return take(f)
    except NeedsFetch:          # a deflated zip member, a server without Range: stage the whole file
        with open(io.fetch(url), "rb") as f:
            return take(f)


def _some(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _grid(f: BinaryIO, url: str) -> tuple[int, int, int]:
    """(pages, rows, columns) of a TIFF whose first series is a stack of single-sample pages."""
    with tifffile.TiffFile(f) as tif:
        series = tif.series[0]
        kept = [(a, int(n)) for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX"]
        letters = "".join(a for a, _ in kept)
        if len(kept) != 3 or letters[0] not in STACK or letters[1:] != "YX":
            raise ValueError(f"{url}: tifffile reads its first series as axes {series.axes!r} of shape "
                             f"{tuple(series.shape)}; the skeleton is drawn on a stack of pages with one sample "
                             "each (axes QYX, ZYX or IYX: pages, rows, columns), which this is not")
        tag = series.keyframe.tags.get("Orientation")
        if tag is not None and tag.value != 1:
            raise ValueError(f"{url}: its Orientation tag is {int(tag.value)}, so its rows or columns are not "
                             "stored from the top left; node coordinates index the stored array, and a reader "
                             "of the raw may turn the picture round. Not read")
        return kept[0][1], kept[1][1], kept[2][1]


def _coord(value: object, nid: int, url: str) -> tuple[int, int, int]:
    """The three whole numbers of one `nodes.coord`."""
    try:
        got = json.loads(value) if isinstance(value, (str, bytes)) else None
    except ValueError:
        got = None
    if not (isinstance(got, list) and len(got) == 3
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < LIMIT and v == int(v)
                    for v in got)):
        shown = value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)
        raise ValueError(f"{url}: nodes.coord of nid {nid} is {shown[:80]!r}, not the JSON text of three "
                         "whole numbers `[page, row, column]`; a coordinate between two voxels is not rounded "
                         "onto one")
    return int(got[0]), int(got[1]), int(got[2])


def _graph(db: Path, url: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(nid of each drawn node, ascending; its coord (n, 3); the edges as pairs of positions in those, each
    once whatever its direction and without those from a node to itself) of one NeuroFly database."""
    con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
    try:
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
        for table, needed in COLUMNS.items():
            has = [r[1] for r in con.execute(f"PRAGMA table_info({table})")] if table in tables else []
            if not set(needed) <= set(has):
                raise ValueError(
                    f"{url}: not a NeuroFly database: " + (f"its table {table} has the columns {_some(has)}"
                                                          if has else f"it has no table {table}")
                    + f", and {table}({', '.join(needed)}) is read. Its tables: {_some(tables) or 'none'}")
        odd = con.execute("SELECT status, count(*) FROM nodes GROUP BY status ORDER BY status").fetchall()
        if any(status not in SHOWN_STATUS for status, _ in odd):
            raise ValueError(
                f"{url}: nodes.status holds " + _some([f"{status!r} ({n} nodes)" for status, n in odd])
                + ". Nodes of status NULL or 1 are drawn, the only values of the files this was written for; what "
                "another value means (a removed or a hidden node) is not known here, so the file is not read")
        nodes = con.execute("SELECT nid, coord FROM nodes ORDER BY nid").fetchall()
        bad = con.execute("SELECT count(*) FROM edges WHERE typeof(src) != 'integer' OR typeof(des) != 'integer'"
                          ).fetchone()[0]
        if bad:
            raise ValueError(f"{url}: {bad} of the rows of edges have a src or des that is not a whole number")
        edges = con.execute("SELECT src, des FROM edges").fetchall()
    finally:
        con.close()
    if not nodes:
        raise ValueError(f"{url}: its table nodes is empty: there is no skeleton to draw")
    nid = np.array([n for n, _ in nodes], np.int64)
    coord = np.array([_coord(c, n, url) for n, c in nodes], np.int64)
    pairs = np.array(edges, np.int64).reshape(-1, 2)
    at = np.minimum(np.searchsorted(nid, pairs), len(nid) - 1)
    unknown = np.flatnonzero((nid[at] != pairs).any(axis=1))
    if unknown.size:
        raise ValueError(f"{url}: {unknown.size} of its {len(pairs)} edges name a node that the table nodes does "
                         "not have, the first " + _some([f"{a} -> {b}" for a, b in pairs[unknown[:5]].tolist()])
                         + ": the graph is not whole, and an edge is not drawn to a node without a coord")
    at = np.unique(np.sort(at[at[:, 0] != at[:, 1]], axis=1), axis=0)
    return nid, coord, at


def _components(n: int, edges: np.ndarray) -> np.ndarray:
    """For each of n nodes the lowest position of a node it is connected to by the edges (itself included)."""
    low = np.arange(n)
    a, b = edges[:, 0], edges[:, 1]
    while True:
        new = low.copy()
        least = np.minimum(low[a], low[b])
        np.minimum.at(new, a, least)
        np.minimum.at(new, b, least)
        new = new[new]                  # a node's lowest is connected to it, and so is that one's lowest
        if np.array_equal(new, low):
            return low
        low = new


def _lines(coord: np.ndarray, edges: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(the voxels (m, 3) between the two nodes of each edge, the row of `edges` each belongs to). A line takes
    one voxel per step along the axis on which its nodes lie furthest apart, from the node of the lower nid to
    the other, the two other coordinates rounded (a half goes up)."""
    start, delta = coord[edges[:, 0]], coord[edges[:, 1]] - coord[edges[:, 0]]
    steps = np.abs(delta).max(axis=1, initial=0)
    inner = np.maximum(steps - 1, 0)                        # voxels strictly between the two nodes
    edge = np.repeat(np.arange(len(edges)), inner)
    t = np.arange(edge.size) - np.repeat(np.cumsum(inner) - inner, inner) + 1
    n = steps[edge]
    return start[edge] + (2 * delta[edge] * t[:, None] + n[:, None]) // (2 * n[:, None]), edge


class _Skeleton:
    """zyx ids: the id of each marked voxel; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the graph is read at open): the harness may search it
    voxel_size_nm: dict[str, float] | None = None   # the database states no unit; a voxel's size is the raw's to say

    def __init__(self, shape: tuple[int, int, int], dtype: np.dtype, ids: np.ndarray, zyx: np.ndarray) -> None:
        self.shape: tuple[int, ...] = shape
        self.dtype: np.dtype = dtype
        # one entry per marked voxel: where two trees meet, the lower id keeps the voxel
        flat = np.ravel_multi_index((zyx[:, 0], zyx[:, 1], zyx[:, 2]), shape)
        order = np.lexsort((ids, flat))
        flat, ids = flat[order], ids[order]
        first = np.ones(flat.size, bool)
        first[1:] = flat[1:] != flat[:-1]
        self._ids = ids[first].astype(dtype)
        self._at = np.unravel_index(flat[first], shape)

    def read(self, region: dict[str, Index]) -> np.ndarray:
        place, sizes, kept = [], [], []
        for axis, n in zip(self.axes, self.shape):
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
        out = np.zeros(sizes, self.dtype)
        z, y, x = (to[at] for to, at in zip(place, self._at))
        hit = (z >= 0) & (y >= 0) & (x >= 0)
        out[z[hit], y[hit], x[hit]] = self._ids[hit]
        return out.reshape([n for n, keep in zip(sizes, kept) if keep])


def open_array(src: Source, io: IO) -> Array:
    ids = src.params.get("ids", "one")
    if not isinstance(ids, str) or ids not in IDS:
        raise ValueError(f"params.ids must be one of {sorted(IDS)}, got {ids!r}: "
                         + "; ".join(f"{name}{' (default)' if name == 'one' else ''}: {what}"
                                     for name, what in IDS.items()))
    tiffs, dbs, said = [], [], []
    for url in src.urls:
        head = _from(io, url, lambda f: f.read(len(SQLITE_MAGIC)))
        if head[:4] in TIFF_MAGIC:
            tiffs.append(url)
            said.append(f"{url}: a TIFF")
        elif head == SQLITE_MAGIC:
            dbs.append(url)
            said.append(f"{url}: an SQLite file")
        else:
            said.append(f"{url}: neither (it starts {head!r})")
    if len(src.urls) != 2 or len(tiffs) != 1 or len(dbs) != 1:
        raise ValueError("the urls must be two, in any order: one NeuroFly database (an SQLite file, <stem>.db) and "
                         "the one TIFF stack it was traced in (<stem>.tif), whose grid the skeleton is drawn on; "
                         f"got {len(src.urls)}: " + _some(said))
    tiff, db = tiffs[0], dbs[0]
    shape = _from(io, tiff, lambda f: _grid(f, tiff))
    nid, coord, edges = _graph(io.fetch(db), db)
    outside = np.flatnonzero(((coord < 0) | (coord >= np.array(shape))).any(axis=1))
    if outside.size:
        k = int(outside[0])
        low, high = coord.min(axis=0).tolist(), coord.max(axis=0).tolist()
        raise ValueError(
            f"{db}: {outside.size} of its {len(nid)} nodes lie outside the {shape[0]} pages x {shape[1]} rows x "
            f"{shape[2]} columns of {tiff}, the first nid {int(nid[k])} at coord {coord[k].tolist()}. coord is "
            f"read as [page, row, column], counted from 0, with no offset and no scale; the nodes span pages "
            f"{low[0]} to {high[0]}, rows {low[1]} to {high[1]} and columns {low[2]} to {high[2]}. A node outside "
            "the grid is refused, never moved onto it: the graph was not traced in this TIFF (another stem, a "
            "cropped or resampled copy), or its coordinates are of a larger volume that this TIFF is a block of")
    tree = np.zeros(len(nid), np.int64)                     # the id of each node
    if ids == "component":
        low = _components(len(nid), edges)
        tree = np.cumsum(low == np.arange(len(nid)))[low]   # trees numbered from 1 in the order of their lowest nid
    else:
        tree += 1
    between, edge = _lines(coord, edges)
    dtype = np.dtype("uint8" if ids == "one" else "uint16" if int(tree.max()) <= 65535 else "uint32")
    return _Skeleton(shape, dtype, np.concatenate([tree, tree[edges[edge, 0]]]), np.concatenate([coord, between]))
