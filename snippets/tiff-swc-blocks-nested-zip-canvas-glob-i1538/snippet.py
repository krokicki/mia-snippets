"""Many small 3D blocks in a zip that is itself a member of another zip, each block a multi-page grey TIFF
(pages = z) with the SWC trace made in it, presented as one zyx array: the image blocks (`params.glob` chooses
TIFFs) or, on the same layout, their traces as a label (`params.glob` chooses SWC files). Written for Zenodo
10992710 (HiNeuron), whose specimen zips hold `HiNeuron-Specimen<k>/Neuron<N>.zip`, each with
`Neuron<N>/Level<L>/image/<id>.tif`, `.../image_isotropic/<id>.tif` (the same block resampled along z) and
`.../swc/<id>.swc`.

Each url is one inner zip, `<outer zip url>::<inner zip member>` (or a plain zip url); `io.expand` resolves a glob
over the outer zip's members. A zip that can be read by range is; a deflated inner zip is staged whole with
`io.fetch`. `params.glob` is an fnmatch pattern over the member names of each zip (`*` also crosses `/`).

A block is `<folder>/<kind>/<id>.<ext>`: the files of one `<folder>` and `<id>` in the folders beside each other.
The blocks follow each other along z, zips in the order of their urls and the blocks of a zip in the order of
`<folder>` and `<id>`, numbers compared as numbers (`image/9.tif` before `image/15.tif`, Level2 after Level1),
each with its own pages on a canvas as high and as wide as the largest block: a block's voxel (page, row, column)
is array voxel (start + page, row, column), and the array is 0 beyond a block's rows and columns. So the arrays
of one set of blocks (`*/image/*.tif`, `*/swc/*.swc`) share a layout, block for block. A TIFF beside a `swc`
folder that holds no `<id>.swc` for it, and an SWC without its TIFF, are refused at open.

Opening reads the page directories of every TIFF that gives a block its grid (pages, rows, columns, type; no
pixel) and, for the traces, every SWC. `read` decodes the pages asked for of the blocks its region touches.

The traces (README: measured on 76 blocks of four zips): x, y, z of a node are column, row and page of the
block's TIFF in the folder `image`, counted from 0, whole numbers at voxel centres: voxel = floor(coordinate +
0.5). The files cut a trace at the box of its block, 0 to the number of columns, rows and pages; a node outside
that box is refused at open, and the half voxel of the box past the last voxel centre (a cut end at
coordinate >= n - 0.5) is not drawn and never moved onto the grid. Nodes and the straight lines to their parents
are drawn with the number of their tree in the file (1 for the first root; nearly every file is one tree), 0
elsewhere. With `params.grid: image_isotropic` the label is drawn on the grid of the resampled copy: the rows and
columns are the same and page = floor((z + 0.5) * pages of the copy / pages of the block).
"""
import io as stdio
import math
import re
import threading
import zipfile
import zlib
from bisect import bisect_right
from fnmatch import fnmatchcase
from operator import index
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-swc-blocks-nested-zip-canvas-glob-i1538"
FRAME = "image"                         # the folder whose TIFF a trace's coordinates are voxels of
TRACES = "swc"                          # the folder that holds the traces of the TIFFs beside it
TIFF, SWC = (".tif", ".tiff"), (".swc",)
SHOWN = 12                              # entries listed in an error at most
KEPT = 256                              # blocks whose drawn traces are kept in memory (a few kB each)
TREES = 255                             # the label is uint8: a file's trees are numbered 1 to 255
Index = int | slice


class _Block(NamedTuple):
    zip: int            # which of the zips
    folder: str         # the folder that holds the block's folders, with its `/` ("Neuron1/Level1/"), or ""
    stem: str           # the block's id, a file name without its extension ("124")
    tiff: str           # the TIFF member that gives the block its grid
    depth: int
    rows: int
    cols: int
    start: int          # the block's first z plane in the array


class _Grid(NamedTuple):
    depth: int
    rows: int
    cols: int
    dtype: np.dtype


def _quote(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


def _natural(name: str) -> list[int | str]:
    """A sort key that compares the numbers in a name as numbers: text and digit runs alternate, text first."""
    return [int(part) if n % 2 else part for n, part in enumerate(re.split(r"(\d+)", name))]


def _split(url: str) -> tuple[str, str | None]:
    """(file url, zip member), as `io` splits: `::` in the path, not in an IPv6 host."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return (url, None) if at < 0 else (url[:at], url[at + 2:])


def _parts(member: str) -> tuple[str, str, str]:
    """(`<folder>/` or "", the kind folder, the id) of `<folder>/<kind>/<id>.<ext>`."""
    parts = member.split("/")
    kind = parts[-2] if len(parts) > 1 else ""
    return "".join(f"{p}/" for p in parts[:-2]), kind, parts[-1].rpartition(".")[0]


class _Zip:
    """One zip the urls name: its directory, and its members whole (inflated and checked against their CRC)."""

    def __init__(self, io: IO, url: str) -> None:
        self.url = url
        outer, inner = _split(url)
        if inner is not None and "::" in inner:
            inner, _, rest = inner.partition("::")
            raise ValueError(f"{url}: a url names the zip that holds the blocks, `<outer zip url>::<inner zip "
                             f"member>`, and params.glob chooses its members: write the url as {outer}::{inner} "
                             f"and set params.glob (here {rest!r}, or a pattern such as '*/image/*.tif')")
        try:
            try:
                base, self.ranged = io.open(url), True
            except NeedsFetch:              # a deflated inner zip: the outer zip gives it whole or not at all
                base, self.ranged = open(io.fetch(url), "rb"), False
        except KeyError:
            if inner is None:
                raise
            held = [n for n in io.list(outer) if not n.endswith("/")]
            raise ValueError(f"{outer} has no member {inner!r}; it holds: {_quote(held)}") from None
        if isinstance(base, stdio.RawIOBase):   # range reads: one buffer of a block serves zipfile's small reads
            base = stdio.BufferedReader(base, 1 << 20)
        else:
            self.ranged = False                 # a file the cache holds whole
        self._base: BinaryIO = base
        try:
            self._zip = zipfile.ZipFile(base)
        except zipfile.BadZipFile as e:
            base.close()
            raise ValueError(f"{url} is not a zip ({e}): a url names the zip that holds the blocks, and "
                             "params.glob chooses the TIFFs or the SWC files in it") from None
        self.files = sorted((n for n in self._zip.namelist() if not n.endswith("/") and "__MACOSX/" not in n
                             and not n.rpartition("/")[2].startswith("._")), key=_natural)
        self.names = set(self.files)
        self.folders = {n.rpartition("/")[0] + "/" for n in self.files if "/" in n}
        self._lock = threading.Lock()

    def close(self) -> None:
        self._zip.close()
        self._base.close()

    def read(self, member: str) -> bytes:
        with self._lock:                        # the zip's file has one place
            try:
                return self._zip.read(member)
            except (zipfile.BadZipFile, NotImplementedError, RuntimeError, zlib.error) as e:
                raise ValueError(f"{self.url}::{member} cannot be read from its zip ({e})") from None

    def offers(self) -> str:
        """What the zip holds, for an error: its folders as patterns, each with its number of files."""
        count: dict[str, int] = {}
        for n in self.files:
            folder, _, base = n.rpartition("/")
            ext = base.rpartition(".")[2] if "." in base else ""
            pattern = (f"{folder}/" if folder else "") + (f"*.{ext}" if ext else "*")
            count[pattern] = count.get(pattern, 0) + 1
        return f"{self.url} holds " + (_quote([f"{p!r} ({n} files)" for p, n in count.items()]) or "no file")


def _grid(z: _Zip, member: str) -> _Grid:
    """(pages, rows, columns, type) of a block's TIFF from its page directories; no pixel is decoded."""
    where = f"{z.url}::{member}"
    try:
        with tifffile.TiffFile(stdio.BytesIO(z.read(member))) as tif:
            page, depth = tif.pages[0], len(tif.pages)
            shape, dtype, grey = tuple(page.shape), np.dtype(page.dtype), page.samplesperpixel == 1
    except (tifffile.TiffFileError, IndexError, TypeError, AttributeError) as e:
        raise ValueError(f"{where} is not a TIFF with pages ({e})") from None
    if len(shape) != 2 or not grey or dtype.kind not in "ui":
        raise ValueError(f"{where}: its first page is {' x '.join(map(str, shape))} {dtype}; a block is a stack of "
                         "grey pages of whole numbers (rows x columns), one page per z plane")
    return _Grid(depth, shape[0], shape[1], dtype)


def _picked(region: dict[str, Index], shape: tuple[int, ...]) -> tuple[list[np.ndarray], list[bool]]:
    """Per axis of zyx: the indices the region asks for, and whether the axis stays (a slice) or goes (an int)."""
    picks, stays = [], []
    for axis, n in zip("zyx", shape):
        pick = region.get(axis, slice(None))
        stays.append(isinstance(pick, slice))
        picks.append(np.arange(n)[pick] if isinstance(pick, slice) else np.array([range(n)[index(pick)]]))
    return picks, stays


class _Canvas:
    """What the arrays share: the blocks one after another along z on a canvas of the largest rows x columns."""
    axes: str = "zyx"
    voxel_size_nm: dict[str, float] | None = None   # no file states the size of a voxel
    dtype: np.dtype

    def __init__(self, zips: list[_Zip], blocks: list[_Block]) -> None:
        self._zips = zips
        self._blocks = blocks
        self._ends = [b.start + b.depth for b in blocks]
        self._reading = threading.Lock()
        self.shape: tuple[int, ...] = (self._ends[-1], max(b.rows for b in blocks), max(b.cols for b in blocks))
        # a read costs the block its plane lies in, taken whole from its zip (LZW pages in a deflated member);
        # where a zip had to be staged whole, the cost of any read was that zip
        self.access: str = "plane" if all(z.ranged for z in zips) else "file"

    def __del__(self) -> None:      # the harness never closes arrays; the zips' handles go with the array
        for z in getattr(self, "_zips", []):
            z.close()

    def _where(self, k: int, member: str | None = None) -> str:
        block = self._blocks[k]
        return f"{self._zips[block.zip].url}::{member or block.tiff}"

    def read(self, region: dict[str, Index]) -> np.ndarray:
        (zs, ys, xs), stays = _picked(region, self.shape)
        out = np.zeros((zs.size, ys.size, xs.size), self.dtype)
        at_block: dict[int, list[int]] = {}
        for n, z in enumerate(zs.tolist()):
            at_block.setdefault(bisect_right(self._ends, z), []).append(n)
        for k, planes in at_block.items():
            block = self._blocks[k]
            rows, cols = np.flatnonzero(ys < block.rows), np.flatnonzero(xs < block.cols)
            if rows.size and cols.size:     # else the region lies beyond this block: 0, and no file is read
                with self._reading:
                    self._fill(out, k, np.array(planes), zs[planes] - block.start, (rows, ys[rows]),
                               (cols, xs[cols]))
        return out.reshape([n for n, stay in zip(out.shape, stays) if stay])

    def _fill(self, out: np.ndarray, k: int, planes: np.ndarray, pages: np.ndarray,
              rows: tuple[np.ndarray, np.ndarray], cols: tuple[np.ndarray, np.ndarray]) -> None:
        """Block k into out: `planes` of out are its `pages`; rows and cols are (index in out, index in the block)."""
        raise NotImplementedError


class _Images(_Canvas):
    """The TIFFs of the blocks."""

    def __init__(self, zips: list[_Zip], blocks: list[_Block], dtype: np.dtype) -> None:
        super().__init__(zips, blocks)
        self.dtype = dtype
        self._open: tuple[int, tifffile.TiffFile] | None = None    # one block's TIFF is held at a time

    def _tiff(self, k: int) -> tifffile.TiffFile:
        if self._open is not None and self._open[0] == k:
            return self._open[1]
        if self._open is not None:
            self._open[1].close()
            self._open = None
        block = self._blocks[k]
        try:
            tif = tifffile.TiffFile(stdio.BytesIO(self._zips[block.zip].read(block.tiff)))
        except tifffile.TiffFileError as e:
            raise ValueError(f"{self._where(k)} is not a TIFF ({e})") from None
        self._open = (k, tif)
        return tif

    def _fill(self, out: np.ndarray, k: int, planes: np.ndarray, pages: np.ndarray,
              rows: tuple[np.ndarray, np.ndarray], cols: tuple[np.ndarray, np.ndarray]) -> None:
        block, tif = self._blocks[k], self._tiff(k)
        for plane, number in zip(planes.tolist(), pages.tolist()):
            page = tif.pages[number]
            if (not isinstance(page, tifffile.TiffPage) or tuple(page.shape) != (block.rows, block.cols)
                    or page.dtype != self.dtype):
                raise ValueError(
                    f"{self._where(k)} page {number} is {' x '.join(map(str, page.shape))} {page.dtype}; its first "
                    f"page is {block.rows} x {block.cols} {self.dtype}, and a block is pages of one size and type")
            pixels = page.asarray()         # one or a few LZW strips a page in these files: the page decodes whole
            out[plane, rows[0][:, None], cols[0][None, :]] = pixels[rows[1][:, None], cols[1][None, :]]


def _number(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _whole(text: str) -> int | None:
    """The whole number that text states, as `7` or as a decimal of that value (`7.0`), or None."""
    try:
        return int(text)
    except ValueError:
        value = _number(text)
        return int(value) if value is not None and value == int(value) else None


def _swc(data: bytes, url: str) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[int]]:
    """(x, y, z of each node (n, 3), the index of each node's parent or -1, the number of each node's tree from
    1 in the order of the roots, line numbers) of one SWC file: `id type x y z radius parent` lines, parent -1
    at a root, `#` lines comments. The type column is not read (these files hold arbitrary numbers there)."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{url} is not text (it starts {data[:16]!r})") from None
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
                                 "they are not voxels of the block as they stand; this snippet adds no offset")
            continue
        fields = line.split()
        node, parent = (_whole(fields[0]), _whole(fields[6])) if len(fields) >= 7 else (None, None)
        if node is None or parent is None:
            raise ValueError(f"{url} line {n}: {line[:80]!r} is not an SWC node `id type x y z radius parent`: "
                             "at least 7 fields, id and parent whole numbers")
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
        raise ValueError(f"{url} holds no node: an SWC file is `id type x y z radius parent` lines")
    parent_at = np.full(len(xyz), -1, np.int64)
    for k, parent in enumerate(parents):
        if parent != -1:
            if parent not in ids:
                raise ValueError(f"{url} line {lines[k]}: parent {parent} is not a node id of the file")
            parent_at[k] = ids[parent]
    root = np.where(parent_at < 0, np.arange(len(xyz)), parent_at)      # each node's ancestor, doubled until a root
    for _ in range(len(xyz).bit_length() + 1):
        root = root[root]
    if (parent_at[root] >= 0).any():
        k = int(np.flatnonzero(parent_at[root] >= 0)[0])
        raise ValueError(f"{url} line {lines[k]}: the parents from this node never reach a root (parent -1)")
    roots = np.flatnonzero(parent_at < 0)
    if roots.size > TREES:
        raise ValueError(f"{url} holds {roots.size} trees (roots, parent -1); the label numbers a file's trees in "
                         f"uint8, 1 to {TREES}")
    tree = np.searchsorted(roots, root) + 1
    return np.array(xyz, np.float64), parent_at, tree, lines


def _crossed(a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(the voxels (m, 3) that the straight segments a[k] -> b[k] enter after the voxel of a[k], up to that of
    b[k]; the segment k of each), positions in a frame where voxel i spans [i, i + 1). A segment is followed from
    face to face: each voxel face it crosses moves it one voxel along that face's axis, in the order of the
    crossings, so the voxels of a segment are connected face to face. (Through a voxel edge or corner it crosses
    two or three faces at once; they are taken in the order x, y, z.) As tiff-swc-task-blocks-zip-canvas-i1228
    draws an edge."""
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
    return start[seg] + moved - before[np.cumsum(new) - 1], seg


class _Trace(NamedTuple):
    """One block's SWC, in the frame of the label's grid where voxel i spans [i, i + 1)."""
    at: np.ndarray          # (n, 3) x, y, z
    parent: np.ndarray      # (n,) index of the parent, -1 at a root
    tree: np.ndarray        # (n,) the number of the node's tree, from 1


class _Traces(_Canvas):
    """The SWCs of the blocks, drawn: the number of its tree on a trace, 0 elsewhere."""
    dtype: np.dtype = np.dtype("uint8")

    def __init__(self, zips: list[_Zip], blocks: list[_Block], traces: list[_Trace]) -> None:
        super().__init__(zips, blocks)
        self._traces = traces
        self._drawn: dict[int, tuple[np.ndarray, np.ndarray]] = {}  # block -> its voxels (m, 3) zyx, their numbers

    def _voxels(self, k: int) -> tuple[np.ndarray, np.ndarray]:
        if k in self._drawn:
            self._drawn[k] = self._drawn.pop(k)     # used last, dropped last
            return self._drawn[k]
        block, (at, parent, tree) = self._blocks[k], self._traces[k]
        voxel = np.floor(at).astype(np.int64)
        child = np.flatnonzero(parent >= 0)
        child = child[(voxel[child] != voxel[parent[child]]).any(axis=1)]
        between, segment = _crossed(at[child], at[parent[child]])
        marked = np.concatenate([voxel, between])
        number = np.concatenate([tree, tree[child][segment]])
        keep = ((marked >= 0) & (marked < [block.cols, block.rows, block.depth])).all(axis=1)   # README: cut ends
        marked, number = marked[keep], number[keep]
        order = np.argsort(number, kind="stable")           # a voxel on two trees keeps the lower number
        marked, first = np.unique(marked[order], axis=0, return_index=True)
        drawn = marked[:, ::-1], number[order][first].astype(np.uint8)
        if len(self._drawn) >= KEPT:
            del self._drawn[next(iter(self._drawn))]
        self._drawn[k] = drawn
        return drawn

    def _fill(self, out: np.ndarray, k: int, planes: np.ndarray, pages: np.ndarray,
              rows: tuple[np.ndarray, np.ndarray], cols: tuple[np.ndarray, np.ndarray]) -> None:
        block, (marked, number) = self._blocks[k], self._voxels(k)
        to = []                                     # per axis: index in the block -> index in out, -1 if not read
        for n, (index_out, index_block) in zip((block.depth, block.rows, block.cols), ((planes, pages), rows, cols)):
            place = np.full(n, -1, np.int64)
            place[index_block] = index_out
            to.append(place)
        z, y, x = (place[marked[:, n]] for n, place in enumerate(to))
        hit = (z >= 0) & (y >= 0) & (x >= 0)
        out[z[hit], y[hit], x[hit]] = number[hit]


def _trace(z: _Zip, member: str, frame: _Grid, grid: _Grid, frame_tiff: str, grid_tiff: str) -> _Trace:
    """The SWC `member`, checked against the box of its block and moved to the frame of the label's grid."""
    url = f"{z.url}::{member}"
    xyz, parent, tree, lines = _swc(z.read(member), url)
    size = np.array([frame.cols, frame.rows, frame.depth])
    outside = ((xyz < 0) | (xyz > size)).any(axis=1)
    if outside.any():
        k = int(np.flatnonzero(outside)[0])
        low, high = xyz.min(axis=0), xyz.max(axis=0)
        raise ValueError(
            f"{url}: {int(outside.sum())} of its {len(xyz)} nodes lie outside its block, the first on line "
            f"{lines[k]} at x {xyz[k, 0]:g}, y {xyz[k, 1]:g}, z {xyz[k, 2]:g}. x, y, z are read as column, row and "
            f"page of {z.url}::{frame_tiff} ({frame.depth} pages x {frame.rows} rows x {frame.cols} columns), "
            f"counted from 0 with whole numbers at voxel centres; a trace of these files is cut at the box of its "
            f"block, x 0 to {frame.cols}, y 0 to {frame.rows}, z 0 to {frame.depth}. The file's nodes span x "
            f"{low[0]:g} to {high[0]:g}, y {low[1]:g} to {high[1]:g}, z {low[2]:g} to {high[2]:g}. A node is never "
            "moved onto the grid: leave the block out of params.glob, or the traces are in another frame than "
            "this snippet reads")
    if (grid.rows, grid.cols) != (frame.rows, frame.cols):
        raise ValueError(
            f"{z.url}::{grid_tiff} is {grid.depth} pages x {grid.rows} rows x {grid.cols} columns and "
            f"{z.url}::{frame_tiff}, the TIFF the trace {member!r} was made in, {frame.depth} x {frame.rows} x "
            f"{frame.cols}: a grid other than the folder {FRAME!r} is that block resampled along z, with the same "
            "rows and columns")
    at = xyz + 0.5                                  # whole numbers are voxel centres: voxel i spans i - 0.5 to i + 0.5
    at[:, 2] *= grid.depth / frame.depth            # the copy's pages cover the block's extent along z (README)
    return _Trace(at, parent, tree)


def _beside(z: _Zip, block: tuple[str, str], folder: str) -> str | None:
    """The TIFF of the block (`<folder>/`, id) in the kind folder `folder`, or None."""
    return next((name for ext in TIFF + tuple(e.upper() for e in TIFF)
                 if (name := f"{block[0]}{folder}/{block[1]}{ext}") in z.names), None)


def _kinds(z: _Zip, folder: str) -> str:
    """The folders beside each other in `<folder>/`, for an error."""
    kinds = sorted({n[len(folder):].split("/")[0] for n in z.files if n.startswith(folder) and
                    "/" in n[len(folder):]})
    return ", ".join(map(repr, kinds)) or "none"


def _open(zips: list[_Zip], params: dict) -> Array:
    glob, grid = params.get("glob"), params.get("grid")
    hint = ("an fnmatch pattern over the member names of each zip (`*` also crosses `/`) that chooses the TIFFs of "
            "the blocks ('*/image/*.tif') for the images, or their SWC files ('*/swc/*.swc') for the traces")
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob is not set: it is {hint}. " + "; ".join(z.offers() for z in zips[:3]))
    chosen: list[tuple[int, str]] = []
    for k, z in enumerate(zips):
        mine = [n for n in z.files if fnmatchcase(n, glob)]
        if not mine:
            raise ValueError(f"params.glob {glob!r} matches no member of {z.url}; it is {hint}. {z.offers()}")
        chosen += [(k, n) for n in mine]
    tiffs = [n for _, n in chosen if n.lower().endswith(TIFF)]
    swcs = [n for _, n in chosen if n.lower().endswith(SWC)]
    if len(tiffs) != len(chosen) and len(swcs) != len(chosen):
        rest = sorted({n for _, n in chosen} - set(tiffs) - set(swcs))
        raise ValueError(
            f"params.glob {glob!r} matches {len(tiffs)} TIFF(s) ({_quote(tiffs) or 'none'}), {len(swcs)} SWC "
            f"file(s) ({_quote(swcs) or 'none'}) and {len(rest)} other file(s) ({_quote(rest) or 'none'}). An "
            "array is the images (every match a .tif) or the traces (every match a .swc) of a set of blocks")
    traces = bool(swcs)
    if grid is not None and (not traces or not isinstance(grid, str) or not grid or "/" in grid):
        raise ValueError(f"params.grid {grid!r}: it is for an array of traces (a glob of .swc files) and names the "
                         f"folder beside the SWC folder whose TIFFs give the label its grid, {FRAME!r} (default) "
                         "or the folder of their copy resampled along z ('image_isotropic')")
    grid = grid or FRAME
    found: dict[tuple[int, str, str], str] = {}
    for k, member in chosen:
        z, (folder, kind, stem) = zips[k], _parts(member)
        if not kind:
            raise ValueError(f"{z.url}::{member} is in no folder: a block is `<folder>/<kind>/<id>.<ext>`, its "
                             f"TIFF in one folder ('{FRAME}') and its trace in the folder '{TRACES}' beside it")
        if found.setdefault((k, folder, stem), member) != member:
            raise ValueError(f"params.glob {glob!r} takes two files for one block of {z.url}: "
                             f"{found[k, folder, stem]!r} and {member!r}. An array holds one folder of each "
                             f"block; the folders beside these are {_kinds(z, folder)}")
    order = sorted(found, key=lambda key: (key[0], _natural(key[1]), _natural(key[2])))
    lone: list[str] = []
    beside = "none"
    tiff_of: dict[tuple[int, str, str], str] = {}
    for key in order:
        z, member = zips[key[0]], found[key]
        if traces:
            tiff = _beside(z, key[1:], grid)
            if tiff is None or _beside(z, key[1:], FRAME) is None:
                lone.append(repr(member))
                beside = _kinds(z, key[1])
            tiff_of[key] = tiff or ""
        else:
            if f"{key[1]}{TRACES}/" in z.folders and f"{key[1]}{TRACES}/{key[2]}.swc" not in z.names:
                lone.append(repr(member))
            tiff_of[key] = member
    if lone and traces:
        need = f"{grid!r}" + ("" if grid == FRAME else f" (params.grid) or none in {FRAME!r}, where the TIFF is "
                                                       "that the trace was made in")
        raise ValueError(f"{len(lone)} of the {len(order)} SWC files that params.glob {glob!r} chooses have no TIFF "
                         f"of their name in the folder {need}: {_quote(lone)}. A trace is drawn on the grid of "
                         f"its block's TIFF in a folder beside its own; the folders beside the last of these are "
                         f"{beside}. Set params.grid to the one that holds the TIFFs, or narrow the glob")
    if lone:
        raise ValueError(f"{len(lone)} of the {len(order)} TIFFs that params.glob {glob!r} chooses have no trace "
                         f"`{TRACES}/<id>.swc` beside their folder, though that folder is there: {_quote(lone)}. "
                         "A block without its trace is not presented, so that the images and the traces of one "
                         "set of blocks are the same blocks; narrow the glob to the traced ones")
    blocks: list[_Block] = []
    drawn: list[_Trace] = []
    kinds: dict[np.dtype, str] = {}
    start = 0
    for key in order:
        z, tiff = zips[key[0]], tiff_of[key]
        g = _grid(z, tiff)
        if traces:
            frame_tiff = _beside(z, key[1:], FRAME) or tiff
            frame = g if frame_tiff == tiff else _grid(z, frame_tiff)
            drawn.append(_trace(z, found[key], frame, g, frame_tiff, tiff))
        kinds.setdefault(g.dtype, f"{z.url}::{tiff}")
        blocks.append(_Block(key[0], key[1], key[2], tiff, g.depth, g.rows, g.cols, start))
        start += g.depth
    if traces:
        return _Traces(zips, blocks, drawn)
    if len(kinds) > 1:
        raise ValueError(f"params.glob {glob!r} chooses TIFFs of {len(kinds)} types: " + ", ".join(
            f"{dtype} (e.g. {where})" for dtype, where in kinds.items()) + ". An array has one type; give each "
            "its own glob")
    return _Images(zips, blocks, next(iter(kinds)))


def open_array(src: Source, io: IO) -> Array:
    urls = [url for given in src.urls for url in io.expand(given)]
    if not urls:
        raise ValueError(f"{NAME} reads the blocks of one or more zips: each url is a zip, `<outer zip url>::<inner "
                         "zip member>` or a plain zip url, and params.glob chooses its TIFFs or its SWC files")
    if len(set(urls)) != len(urls):
        raise ValueError(f"the urls name a zip more than once: {_quote(sorted({u for u in urls if urls.count(u) > 1}))}")
    zips: list[_Zip] = []
    try:
        for url in sorted(urls, key=_natural):      # Neuron2.zip before Neuron10.zip, whatever order the urls have
            zips.append(_Zip(io, url))
        return _open(zips, src.params)
    except BaseException:
        for z in zips:
            z.close()
        raise
