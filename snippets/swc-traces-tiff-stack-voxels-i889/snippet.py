"""A label only: traces in SWC files (text; `id type x y z radius parent` lines, parent -1 at a root) whose
coordinates are voxels of one multi-page TIFF, drawn as `zyx` instance ids on the grid of that TIFF.

`urls`, told apart by what they hold, in any order: exactly one TIFF (read for its grid only: the directory of
each page, never a pixel) and one or more SWC files, each a plain url, a zip member or a glob over a zip's
members. x is the column, y the row and z the page, counted from 0 as the array is indexed, or, on an axis that
the binding's `mirror` names, from the other end of the stack. Which voxel a coordinate names is the binding's
choice, `voxel`:

    floor (default)   column, row, page = floor((x, y, z))          voxel i spans [i, i + 1): whole numbers are
                                                                    voxel corners, the centre is at i + 0.5
    round             column, row, page = floor((x, y, z) + 0.5)    voxel i spans [i - 0.5, i + 0.5): whole numbers
                                                                    are voxel centres

`mirror` (letters of `xyz`, default none) is for traces made in a picture of the stack that was turned over: with
`mirror: y` y counts rows from the bottom row of the TIFF as stored (the traces of Zenodo 2350066 do),
so a coordinate that names row r under `voxel` marks row `rows - 1 - r`; `x` does the same to the columns and `z`
to the pages. The label is the unmirrored one turned over on those axes, voxel for voxel.

A node holds the id of its file: 1 for the first SWC url, 2 for the second, ... With `edges`, every voxel the
straight line from a node to its parent passes through holds the id too, unless the line is longer than
`max_edge` voxels (a parent that the file states wrongly). Every other voxel is 0. `id`, `type` and
`parent` may be written as whole-valued decimals (`1.0`, `-1.0`), as numpy.savetxt writes them; a fractional id
or parent is refused. `open_array` walks the TIFF's page directories, reads every SWC file and refuses a node
outside the grid (nothing is clipped onto it; a mirror does not change which nodes are inside); `read` paints the
region it is asked for.
"""
import math
import struct
from typing import BinaryIO, Callable, TypeVar

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")    # TIFF and BigTIFF, little and big endian
WIDTH, LENGTH = 256, 257                # the TIFF tags ImageWidth (columns) and ImageLength (rows)
WHOLE = {3: "H", 4: "I", 16: "Q"}       # the TIFF field types SHORT, LONG and LONG8 as struct formats
TAGS_MAX = 4096                         # a page directory with more tags than this is not one
TEXT_MAX = 64 << 20                     # an SWC line is about 40 bytes; a file over this is not a trace
SHOWN = 20                              # entries listed in an error at most
TOP = 5                                 # edges of a file that the error of `max_edge: 0` lists
VOXEL = {                               # params.voxel: what is added to x, y, z before floor names the voxel
    "floor": 0.0,                       # voxel i spans [i, i + 1): a whole number is a voxel corner
    "round": 0.5,                       # voxel i spans [i - 0.5, i + 0.5): a whole number is a voxel centre
}
AXES = "xyz"                            # params.mirror: letters of this; the columns, rows and pages of the TIFF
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


def _start(f: BinaryIO) -> bytes:
    """The 4 bytes of a TIFF's magic, or the file up to one byte past TEXT_MAX."""
    head = f.read(4)
    return head if head in TIFF_MAGIC else head + f.read(TEXT_MAX + 1 - len(head))


def _number(text: str) -> float | None:
    """A finite number, or None."""
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _whole(text: str) -> int | None:
    """The whole number that text states, as `7` or as a decimal of that value (`7.0`, `-1.0`, `7e0`), or None."""
    try:
        return int(text)
    except ValueError:
        value = _number(text)
        return int(value) if value is not None and value == int(value) else None


def _grid(f: BinaryIO, url: str) -> tuple[int, int, int]:
    """(pages, rows, columns) of a TIFF whose pages all have the rows and columns of the first. The chain of page
    directories is walked from the header: of each, the tag count, the tags and the offset of the next are read,
    nothing else of the file."""
    size = f.seek(0, 2)
    f.seek(0)
    head = f.read(16)
    if head[:4] not in TIFF_MAGIC:
        raise ValueError(f"{url}: not a TIFF (it starts {head[:8]!r})")
    order = "<" if head[:2] == b"II" else ">"
    big = head[2:4] in (b"+\0", b"\0+")
    if big and (len(head) < 16 or struct.unpack(order + "HH", head[4:8]) != (8, 0)):
        raise ValueError(f"{url}: a BigTIFF header that does not state 8-byte offsets (it starts {head!r})")
    count, link, entry = ("Q", "Q", 20) if big else ("H", "I", 12)       # tag count, offset of the next, one tag
    n_count, n_link = struct.calcsize(count), struct.calcsize(link)
    offset = struct.unpack(order + link, head[8:16] if big else head[4:8])[0]
    seen: set[int] = set()
    pages: list[tuple[int, int]] = []       # (rows, columns) of each page
    while offset:
        where = f"{url}: the directory of page {len(pages)} at byte {offset}"
        if offset in seen:
            raise ValueError(f"{where} was read before: the chain of page directories is a loop")
        if offset + n_count > size:
            raise ValueError(f"{where} lies outside the file's {size} bytes")
        seen.add(offset)
        f.seek(offset)
        tags = struct.unpack(order + count, f.read(n_count))[0]
        if not 0 < tags <= TAGS_MAX:
            raise ValueError(f"{where} states {tags} tags: not a TIFF page directory")
        body = f.read(tags * entry + n_link)
        if len(body) != tags * entry + n_link:
            raise ValueError(f"{where} has {tags} tags and ends after the file's {size} bytes")
        found: dict[int, int] = {}
        for k in range(tags):
            tag, kind = struct.unpack_from(order + "HH", body, k * entry)
            n = struct.unpack_from(order + link, body, k * entry + 4)[0]
            if tag in (WIDTH, LENGTH):
                if kind not in WHOLE or n != 1:
                    raise ValueError(f"{where}: tag {tag} (ImageWidth 256, ImageLength 257) is {n} value(s) of "
                                     f"field type {kind}, not one SHORT, LONG or LONG8")
                found[tag] = struct.unpack_from(order + WHOLE[kind], body, k * entry + 4 + n_link)[0]
        if len(found) != 2 or min(found.values()) < 1:
            raise ValueError(f"{where} has no ImageWidth and ImageLength above 0 (found {found})")
        pages.append((found[LENGTH], found[WIDTH]))
        if pages[-1] != pages[0]:
            raise ValueError(f"{url}: page {len(pages) - 1} has {pages[-1][0]} rows x {pages[-1][1]} columns and "
                             f"page 0 has {pages[0][0]} x {pages[0][1]}; the grid is taken from a TIFF whose "
                             "pages are the z planes of one stack, all of one size")
        offset = struct.unpack(order + link, body[-n_link:])[0]
    if not pages:
        raise ValueError(f"{url}: a TIFF without a page")
    return len(pages), pages[0][0], pages[0][1]


def _swc(text: str, url: str) -> tuple[np.ndarray, np.ndarray, list[int]]:
    """(x, y, z of each node as the file gives them (n, 3), index of each node's parent or -1, line numbers) of
    one SWC file. `#` lines are comments."""
    ids: dict[int, int] = {}
    xyz: list[tuple[float, float, float]] = []
    parents: list[int] = []
    lines: list[int] = []
    for n, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        if line.startswith("#"):
            words = line.lstrip("#").split()
            if words[:1] == ["OFFSET"] and any(_number(w) != 0 for w in words[1:]):
                raise ValueError(f"{url} line {n}: {line[:80]!r} shifts the nodes of the file by an offset, so "
                                 "they are not voxels of a TIFF as they stand; this snippet adds no offset")
            continue
        fields = line.split()
        node, parent = (_whole(fields[0]), _whole(fields[6])) if len(fields) >= 7 else (None, None)
        if node is None or parent is None:
            raise ValueError(f"{url} line {n}: {line[:80]!r} is not an SWC node `id type x y z radius parent`: "
                             "at least 7 fields, id and parent whole numbers (`7` or `7.0`, not `7.5`)")
        x, y, z = (_number(f) for f in fields[2:5])
        if x is None or y is None or z is None:
            raise ValueError(f"{url} line {n}: x, y, z are not three finite numbers: {fields[2:5]}")
        if node in ids:
            raise ValueError(f"{url} line {n}: node id {node} is also on line {lines[ids[node]]}")
        ids[node] = len(xyz)
        xyz.append((x, y, z))
        parents.append(parent)
        lines.append(n)
    if not xyz:
        raise ValueError(f"{url}: no node line `id type x y z radius parent` in its {len(text)} characters "
                         f"(it starts {text[:60]!r}); leave an empty trace out of the urls")
    index = np.full(len(xyz), -1, np.int64)
    for k, parent in enumerate(parents):
        if parent != -1:
            if parent not in ids:
                raise ValueError(f"{url} line {lines[k]}: parent {parent} is not a node id of the file")
            index[k] = ids[parent]
    return np.array(xyz, np.float64), index, lines


def _crossed(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """The voxels (m, 3) that the straight segments a[k] -> b[k] enter after the voxel of a[k], up to that of
    b[k]; positions in voxel units, voxel i spanning [i, i + 1) (the caller has added VOXEL to them). A segment is followed from face to face: each
    voxel face it crosses moves it one voxel along that face's axis, in the order of the crossings, so the voxels
    of a segment are connected face to face. (Through a voxel edge or corner it crosses two or three faces at
    once; they are taken in the order x, y, z, through a voxel that the line touches there.)"""
    start, end = np.floor(a).astype(np.int64), np.floor(b).astype(np.int64)
    step, faces = np.sign(end - start), np.abs(end - start)     # per axis: the direction, the faces crossed
    every = np.arange(len(a))
    segment, cut, axis = [], [], []
    for k in range(3):
        e = np.repeat(every, faces[:, k])
        nth = np.arange(e.size) - np.repeat(np.cumsum(faces[:, k]) - faces[:, k], faces[:, k])
        face = np.where(step[e, k] > 0, start[e, k] + 1 + nth, start[e, k] - nth)
        segment.append(e)
        cut.append((face - a[e, k]) / (b[e, k] - a[e, k]))  # faces > 0: the ends differ on this axis
        axis.append(np.full(e.size, k))
    seg, t, ax = np.concatenate(segment), np.concatenate(cut), np.concatenate(axis)
    order = np.lexsort((ax, t, seg))
    seg, ax = seg[order], ax[order]
    move = np.zeros((seg.size, 3), np.int64)
    move[np.arange(seg.size), ax] = step[seg, ax]
    moved = np.cumsum(move, axis=0)                         # over all segments in a row ...
    new = np.ones(seg.size, bool)
    new[1:] = seg[1:] != seg[:-1]
    before = (moved - move)[new]                            # ... less what the segments before this one moved
    return start[seg] + moved - before[np.cumsum(new) - 1]


class _Traces:
    """zyx instance ids: each trace's id at the voxels of its nodes (and edges); every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the traces are read at open): the harness may search it
    voxel_size_nm: dict[str, float] | None = None   # an SWC states no unit; the size of a voxel is the raw's to say

    def __init__(self, shape: tuple[int, int, int], ids: np.ndarray, zyx: np.ndarray) -> None:
        self.shape: tuple[int, ...] = shape
        self.dtype: np.dtype = np.dtype("uint16" if int(ids.max(initial=0)) <= 65535 else "uint32")
        # one entry per marked voxel: where two traces meet, the lower id keeps the voxel
        flat = np.ravel_multi_index((zyx[:, 0], zyx[:, 1], zyx[:, 2]), shape)
        order = np.lexsort((ids, flat))
        flat, ids = flat[order], ids[order]
        first = np.ones(flat.size, bool)
        first[1:] = flat[1:] != flat[:-1]
        self._ids = ids[first].astype(self.dtype)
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
    edges = src.params.get("edges", False)
    if not isinstance(edges, bool):
        raise ValueError(f"params.edges must be true or false, got {edges!r}: false (default) marks the voxels of "
                         "the nodes, true also those of the straight lines from each node to its parent")
    voxel = src.params.get("voxel", "floor")
    if not isinstance(voxel, str) or voxel not in VOXEL:
        raise ValueError(f"params.voxel must be one of {sorted(VOXEL)}, got {voxel!r}: floor (default) reads a "
                         "whole number as a voxel corner (voxel i spans i to i + 1, a node marks floor(x, y, z)), "
                         "round as a voxel centre (voxel i spans i - 0.5 to i + 0.5, a node marks "
                         "floor((x, y, z) + 0.5))")
    shift = VOXEL[voxel]
    longest = src.params.get("max_edge")
    if longest is not None and (isinstance(longest, bool) or not isinstance(longest, (int, float))
                                or not math.isfinite(longest)):
        raise ValueError(f"params.max_edge must be a number of voxels, got {longest!r}: an edge (the straight line "
                         "from a node to its parent) longer than this is not drawn; set 0 to be told the longest "
                         "edges of each file")
    if longest is not None and not edges:
        raise ValueError(f"params.max_edge {longest!r} is set without params.edges true: no edge is drawn, so "
                         "there is none to leave out")
    mirror = src.params.get("mirror", "")
    if not isinstance(mirror, str) or len(set(mirror)) != len(mirror) or not set(mirror) <= set(AXES):
        raise ValueError(f"params.mirror must be letters of {AXES!r}, each at most once ('y', 'xy', ...; '' or left "
                         f"out: no axis), got {mirror!r}: the axes that the traces count from the other end of the "
                         "TIFF as stored. x: column = columns - 1 - the column that x names; y: row = rows - 1 - "
                         "the row that y names (y counted from the bottom row); z: page = pages - 1 - the page that "
                         "z names")
    tiffs, traces, said = [], [], []
    for url in (u for given in src.urls for u in io.expand(given)):
        data = _from(io, url, _start)
        if data in TIFF_MAGIC:
            tiffs.append(url)
            said.append(f"{url}: a TIFF")
            continue
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = None
        if text is None or "\0" in text or len(data) > TEXT_MAX:
            raise ValueError(f"{url} is neither a TIFF nor a text file of at most {TEXT_MAX >> 20} MiB (it starts "
                             f"{data[:16]!r}): the urls are one TIFF stack and the SWC files traced in it")
        traces.append((url, text))
        said.append(f"{url}: text starting {text[:30]!r}, read as SWC")
    if len(tiffs) != 1 or not traces:
        raise ValueError(f"the urls must be exactly one TIFF, the stack the traces were made in (found {len(tiffs)}"
                         f"), and at least one SWC file (found {len(traces)}), in any order; got "
                         + "; ".join(said[:SHOWN]) + (f"; ... ({len(said)} urls)" if len(said) > SHOWN else ""))
    nz, ny, nx = _from(io, tiffs[0], lambda f: _grid(f, tiffs[0]))
    size = np.array([nx, ny, nz])
    ids, voxels, lengths = [], [], []
    for number, (url, text) in enumerate(traces, 1):
        xyz, parent, lines = _swc(text, url)
        at = xyz + shift                            # positions in a frame where voxel i spans [i, i + 1)
        at_voxel = np.floor(at).astype(np.int64)
        outside = np.flatnonzero(((at_voxel < 0) | (at_voxel >= size)).any(axis=1))
        if outside.size:
            k = int(outside[0])
            low, high = xyz.min(axis=0), xyz.max(axis=0)
            other = next(name for name in VOXEL if name != voxel)
            fits = not ((np.floor(xyz + VOXEL[other]) < 0) | (np.floor(xyz + VOXEL[other]) >= size)).any()
            raise ValueError(
                f"{url}: {outside.size} of its {len(xyz)} nodes lie outside the {nx} columns x {ny} rows x {nz} "
                f"pages of {tiffs[0]}, the first on line {lines[k]} at x {xyz[k][0]:g}, y {xyz[k][1]:g}, z "
                f"{xyz[k][2]:g}. x, y, z are read as column, row and page in voxels, with params.voxel {voxel}: "
                f"voxel i spans {'i to i + 1' if voxel == 'floor' else 'i - 0.5 to i + 0.5'}, so the grid holds "
                f"x from {0 - shift:g} to below {nx - shift:g}, y from {0 - shift:g} to below {ny - shift:g} and z "
                f"from {0 - shift:g} to below {nz - shift:g}; the file's nodes span x {low[0]:g} to {high[0]:g}, y "
                f"{low[1]:g} to {high[1]:g}, z {low[2]:g} to {high[2]:g}. A node outside the grid is refused, "
                f"never moved onto it. With params.voxel {other} "
                + ("every node of this file is inside the grid" if fits else "nodes of this file are outside too")
                + f". params.mirror ({mirror!r}) changes none of this: a mirrored axis holds the same range, "
                "counted from its other end"
                + ". The trace was not made in this stack, its coordinates are not voxels (um, a scaled or "
                "cropped copy of the stack), or it is cut at a border that this voxel convention puts outside")
        marked = [at_voxel]
        if edges:
            child = np.flatnonzero(parent >= 0)
            length = np.sqrt(((xyz[child] - xyz[parent[child]]) ** 2).sum(axis=1))
            top = np.argsort(-length, kind="stable")[:TOP]
            lengths.append(f"{url}: " + (", ".join(f"{length[k]:.1f} (line {lines[child[k]]})" for k in top)
                                         or "no edge"))
            if longest is not None:
                child = child[length <= longest]
            child = child[(at_voxel[child] != at_voxel[parent[child]]).any(axis=1)]
            marked.append(_crossed(at[child], at[parent[child]]))
        marked = np.concatenate(marked)
        for axis in mirror:                         # the same voxels, counted from the other end of the axis
            k = AXES.index(axis)
            marked[:, k] = size[k] - 1 - marked[:, k]
        voxels.append(marked[:, ::-1])              # x, y, z -> z, y, x
        ids.append(np.full(len(marked), number, np.int64))
    if longest is not None and longest <= 0:
        raise ValueError(
            f"params.max_edge must be above 0, got {longest!r}: an edge (the straight line from a node to its "
            "parent) longer than this many voxels is not drawn, its two nodes still are; leave the param out to "
            f"draw every edge. The {TOP} longest edges of each file, in voxels, with the line of the child node: "
            + "; ".join(lengths[:SHOWN]) + (f"; ... ({len(lengths)} files)" if len(lengths) > SHOWN else ""))
    return _Traces((nz, ny, nx), np.concatenate(ids), np.concatenate(voxels))
