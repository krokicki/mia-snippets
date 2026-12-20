"""Many small 3D blocks in a zip, each one multi-page grey TIFF with the SWC trace made in it, presented as one
zyx array: the image blocks (urls that are TIFFs) or, on the same layout, their traces as a binary label (urls
that are SWC files). Written for Zenodo 20501092, whose zips hold `<id>/<n>/3D/image/<k>.tif`,
`<id>/<n>/3D/swc/<k>.swc` and, per `<id>/<n>` folder, a `taskinformation.txt`.

The layout comes from `taskinformation.txt`, never from a TIFF, so opening reads one small text file per folder
and not 12,903 images. Each of its lines is a JSON object that names a block's image (`imagepath`), its trace
(`swcpath`) and its box in the voxels of the whole brain, `Imagerange` = `x0*x1*y0*y1*z0*z1`, both ends included:
the block has z1 - z0 + 1 pages of y1 - y0 + 1 rows x x1 - x0 + 1 columns. A member belongs to the nearest
folder above it that holds a `taskinformation.txt`, and to the lines whose path ends with the member's path below
that folder; the other file of the pair is the one those lines name.

The blocks follow each other along z in the order of their image names, numbers compared as numbers
(`.../image/2.tif` before `.../image/16.tif`, folder `2` before folder `10`), each with its own pages, on a canvas
as high and as wide as the largest block: a block's voxel (page, row, column) is array voxel (start + page, row,
column), and the array is 0 beyond a block's rows and columns. The image array and the label array of the same
blocks therefore have the same layout, whichever of the two files the urls name. A block whose other file is not
in the zip is refused at open.

`read` takes the files of the blocks its region touches: a block's TIFF (whole when the zip deflates it; only
the pages asked for are decoded) and raises if the TIFF is not the pages, rows, columns its line states; or a
block's SWC, drawn as 1 at the voxel of every node and along the straight line from each node to its parent. x is
the column, y the row, z the page of the block, and voxel i spans i to i + 1 (voxel = floor(coordinate), as the
software that cut the blocks counts: README). A trace may go on beyond the image cut out for it: what lies outside
the block is not drawn, nothing is moved onto it, and a file with no node in its block is refused.
"""
import json
import math
import re
from bisect import bisect_right
from operator import index
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TASKS = "taskinformation.txt"           # per folder: one JSON object a line, a block's files and its box
KEYS = ("imagepath", "swcpath", "Imagerange")
TIFF, SWC = (".tif", ".tiff"), (".swc",)
TEXT_MAX = 64 << 20                     # a task file is about 400 bytes a line, an SWC 40: longer is neither
SHOWN = 8                               # entries listed in an error at most
FAR = 10_000_000                        # voxel faces that the edges of one file may cross: more is not a trace
KEPT = 256                              # blocks whose drawn traces are kept in memory (a few kB each)
Index = int | slice


class _Line(NamedTuple):
    """One line of a task file."""
    number: int
    image: str
    swc: str
    box: str


class _Block(NamedTuple):
    zip: str        # the url of the zip
    image: str      # the TIFF member
    swc: str        # the SWC member
    task: str       # where the box is stated: `<task file member> line <n>`
    box: str        # Imagerange as written
    depth: int
    rows: int
    cols: int
    start: int      # the block's first z plane in the array

    def url(self, member: str) -> str:
        return f"{self.zip}::{member}"

    def said(self) -> str:
        return (f"{self.zip}::{self.task} (Imagerange {self.box}: {self.depth} pages x {self.rows} rows x "
                f"{self.cols} columns)")


def _quote(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


def _natural(name: str) -> list[int | str]:
    """A sort key that compares the numbers in a name as numbers: text and digit runs alternate, text first."""
    return [int(part) if n % 2 else part for n, part in enumerate(re.split(r"(\d+)", name))]


def _split(url: str) -> tuple[str, str | None]:
    """(zip url, member), as `io` splits: `::` in the path, not in an IPv6 host."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return (url, None) if at < 0 else (url[:at], url[at + 2:])


def _text(io: IO, url: str) -> str:
    """The text file at url: by range, or whole where ranges won't do (a deflated zip member)."""
    try:
        with io.open(url) as f:
            data = f.read(TEXT_MAX + 1)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as f:
            data = f.read(TEXT_MAX + 1)
    if len(data) > TEXT_MAX:
        raise ValueError(f"{url} is longer than {TEXT_MAX >> 20} MiB: not a task file or an SWC trace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{url} is not text (it starts {data[:16]!r})") from None


class _Tasks:
    """One `taskinformation.txt`: its lines, found by the end of a path."""

    def __init__(self, io: IO, zip_url: str, member: str) -> None:
        self.member = member
        self.url = f"{zip_url}::{member}"
        self.lines: list[_Line] = []
        for n, line in enumerate(_text(io, self.url).splitlines(), 1):
            if not line.strip():
                continue
            try:
                task = json.loads(line)
            except ValueError:
                task = None
            if not isinstance(task, dict) or not all(isinstance(task.get(key), str) for key in KEYS):
                raise ValueError(f"{self.url} line {n}: {line[:120]!r} is not a JSON object with the texts "
                                 f"{', '.join(KEYS)}: a line names one block's TIFF, its SWC and its box "
                                 "x0*x1*y0*y1*z0*z1 in voxels")
            self.lines.append(_Line(n, *(task[key] for key in KEYS)))
        self._found: dict[tuple[int, int], dict[str, list[_Line]]] = {}

    def find(self, below: str, column: int) -> list[_Line]:
        """The lines whose path in `column` (1 the image, 2 the SWC) ends with the path `below`, whole names."""
        n = below.count("/") + 1
        if (column, n) not in self._found:
            ends: dict[str, list[_Line]] = {}
            for line in self.lines:
                ends.setdefault("/".join(line[column].split("/")[-n:]), []).append(line)
            self._found[column, n] = ends
        return self._found[column, n].get(below, [])


def _box(line: _Line, where: str) -> tuple[int, int, int]:
    """(pages, rows, columns) of the box x0*x1*y0*y1*z0*z1, ends included."""
    try:
        x0, x1, y0, y1, z0, z1 = (int(part) for part in line.box.split("*"))
    except ValueError:
        raise ValueError(f"{where}: Imagerange {line.box!r} is not six whole numbers x0*x1*y0*y1*z0*z1") from None
    if x1 < x0 or y1 < y0 or z1 < z0:
        raise ValueError(f"{where}: Imagerange {line.box!r} (x0*x1*y0*y1*z0*z1) ends before it starts")
    return z1 - z0 + 1, y1 - y0 + 1, x1 - x0 + 1


def _blocks(io: IO, urls: list[tuple[str, str]], traces: bool) -> list[_Block]:
    """The blocks that the member urls name by their TIFF (or, with `traces`, by their SWC), in layout order."""
    mine, other, column = ("SWC", "TIFF", 2) if traces else ("TIFF", "SWC", 1)
    names: dict[str, set[str]] = {}
    tasks: dict[tuple[str, str], _Tasks] = {}
    found: dict[tuple[str, str], _Block] = {}
    for zip_url, member in urls:
        if zip_url not in names:
            names[zip_url] = set(io.list(zip_url))
        held = names[zip_url]
        if member not in held:
            raise ValueError(f"{zip_url} has no member {member!r}")
        parts = member.split("/")[:-1]
        folder = next(("/".join(parts[:n]) for n in range(len(parts), -1, -1)
                       if "/".join(parts[:n] + [TASKS]) in held), None)
        if folder is None:
            offered = sorted((n for n in held if n.rsplit("/", 1)[-1] == TASKS), key=_natural)
            raise ValueError(
                f"{zip_url}::{member}: no folder above it holds a {TASKS}, the file that states each block's "
                f"pages, rows and columns and pairs its TIFF with its SWC; this snippet lays blocks out from it. "
                f"The zip holds {len(offered)} such file(s): {_quote(offered) or 'none'}")
        key = zip_url, folder
        if key not in tasks:
            tasks[key] = _Tasks(io, zip_url, f"{folder}/{TASKS}" if folder else TASKS)
        task = tasks[key]
        below = member[len(folder) + 1:] if folder else member
        lines = task.find(below, column)
        if not lines:
            raise ValueError(f"{zip_url}::{member}: no line of {task.url} names it ({len(task.lines)} lines, none "
                             f"whose {KEYS[column - 1]} ends with /{below}), so its box and its {other} are not "
                             "stated; narrow the glob to the blocks the task file lists")
        said = {line[1:] for line in lines}
        if len(said) > 1:
            raise ValueError(f"{zip_url}::{member}: lines {_quote([str(line.number) for line in lines])} of "
                             f"{task.url} name it and disagree: " + "; ".join(
                                 f"imagepath {i!r} swcpath {s!r} Imagerange {b!r}" for i, s, b in sorted(said)[:3]))
        line = lines[0]
        where = f"{task.url} line {line.number}"
        stem = line[column][:len(line[column]) - len(below)]      # what the paths of the file have before the folder
        partner = line[3 - column]
        if not partner.startswith(stem) or len(partner) == len(stem):
            raise ValueError(f"{where}: imagepath {line.image!r} and swcpath {line.swc!r} are not in one folder "
                             f"{stem!r}, where {member!r} is /{below}; the {other} of the block cannot be named")
        partner = (f"{folder}/" if folder else "") + partner[len(stem):]
        if partner not in held:
            raise ValueError(f"{zip_url}::{member}: {where} pairs it with {partner!r}, which is not in the zip. A "
                             f"block is a TIFF and the SWC traced in it; one without the other is not presented")
        image, swc = (partner, member) if traces else (member, partner)
        depth, rows, cols = _box(line, where)
        block = _Block(zip_url, image, swc, f"{task.member} line {line.number}", line.box, depth, rows, cols, 0)
        if found.setdefault((zip_url, image), block) != block:
            raise ValueError(f"{zip_url}::{image}: the urls name it through {found[zip_url, image].swc!r} and "
                             f"through {swc!r}; a TIFF has one SWC")
    ordered = sorted(found.values(), key=lambda b: (_natural(b.zip), _natural(b.image)))
    start, placed = 0, []
    for block in ordered:
        placed.append(block._replace(start=start))
        start += block.depth
    return placed


def _picked(region: dict[str, Index], shape: tuple[int, ...]) -> tuple[list[np.ndarray], list[bool]]:
    """Per axis of zyx: the indices the region asks for, and whether the axis stays (a slice) or goes (an int)."""
    picks, stays = [], []
    for axis, n in zip("zyx", shape):
        pick = region.get(axis, slice(None))
        stays.append(isinstance(pick, slice))
        picks.append(np.arange(n)[pick] if isinstance(pick, slice) else np.array([range(n)[index(pick)]]))
    return picks, stays


class _Canvas:
    """What the two arrays share: the blocks one after another along z on a canvas of the largest rows x columns."""
    axes: str = "zyx"
    access: str = "plane"   # a read costs the block file its plane lies in; the planes beside it come with it
    voxel_size_nm: dict[str, float] | None = None   # no file states the size of a voxel
    dtype: np.dtype

    def __init__(self, io: IO, blocks: list[_Block]) -> None:
        self._io = io
        self._blocks = blocks
        self._ends = [b.start + b.depth for b in blocks]
        self.shape: tuple[int, ...] = (self._ends[-1], max(b.rows for b in blocks), max(b.cols for b in blocks))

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
                self._fill(out, k, np.array(planes), zs[planes] - block.start, (rows, ys[rows]), (cols, xs[cols]))
        return out.reshape([n for n, stay in zip(out.shape, stays) if stay])

    def _fill(self, out: np.ndarray, k: int, planes: np.ndarray, pages: np.ndarray,
              rows: tuple[np.ndarray, np.ndarray], cols: tuple[np.ndarray, np.ndarray]) -> None:
        """Block k into out: `planes` of out are its `pages`; rows and cols are (index in out, index in the block)."""
        raise NotImplementedError


class _Images(_Canvas):
    """The TIFFs of the blocks."""

    def __init__(self, io: IO, blocks: list[_Block]) -> None:
        super().__init__(io, blocks)
        self._open: tuple[int, BinaryIO, tifffile.TiffFile] | None = None
        self.dtype = np.dtype(self._tiff(0).pages[0].dtype)       # the first block says the type; each is checked

    def __del__(self) -> None:      # the harness never closes arrays; the open file's handle goes with the array
        self._close()

    def _close(self) -> None:
        if getattr(self, "_open", None) is not None:
            self._open[2].close()
            self._open[1].close()
            self._open = None

    def _tiff(self, k: int) -> tifffile.TiffFile:
        """Block k's TIFF, open; one is held at a time. Raises unless it has the pages its task line states."""
        if self._open is not None and self._open[0] == k:
            return self._open[2]
        self._close()
        block = self._blocks[k]
        url = block.url(block.image)
        try:
            fh = self._io.open(url)
        except NeedsFetch:              # a deflated member: the zip gives it whole or not at all
            fh = open(self._io.fetch(url), "rb")
        try:
            tif = tifffile.TiffFile(fh)
        except Exception as e:
            fh.close()
            raise ValueError(f"{url} is not a TIFF ({e})") from None
        self._open = (k, fh, tif)
        if len(tif.pages) != block.depth:
            pages = len(tif.pages)
            self._close()
            raise ValueError(f"{url} has {pages} pages and its task line states another box: {block.said()}. The "
                             "layout is that file's, so this block cannot be placed")
        return tif

    def _fill(self, out: np.ndarray, k: int, planes: np.ndarray, pages: np.ndarray,
              rows: tuple[np.ndarray, np.ndarray], cols: tuple[np.ndarray, np.ndarray]) -> None:
        block, tif = self._blocks[k], self._tiff(k)
        for plane, number in zip(planes.tolist(), pages.tolist()):
            page = tif.pages[number]
            if (tuple(page.shape) != (block.rows, block.cols) or page.dtype != self.dtype
                    or not isinstance(page, tifffile.TiffPage)):
                raise ValueError(
                    f"{block.url(block.image)} page {number} is {' x '.join(map(str, page.shape))} {page.dtype}; "
                    f"a block is grey pages of the rows x columns of its task line, {block.said()}, and of the "
                    f"type of the first block, {self.dtype}")
            pixels = page.asarray()         # one LZW strip a page in these files: the page decodes whole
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


def _swc(text: str, url: str) -> tuple[np.ndarray, np.ndarray, list[int]]:
    """(x, y, z of each node (n, 3), the index of each node's parent or -1, line numbers) of one SWC file:
    `id type x y z radius parent` lines, parent -1 at a root, `#` lines comments."""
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
    parent_at = np.full(len(xyz), -1, np.int64)
    for k, parent in enumerate(parents):
        if parent != -1:
            if parent not in ids:
                raise ValueError(f"{url} line {lines[k]}: parent {parent} is not a node id of the file")
            parent_at[k] = ids[parent]
    return np.array(xyz, np.float64).reshape(-1, 3), parent_at, lines


def _crossed(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """The voxels (m, 3) that the straight segments a[k] -> b[k] enter after the voxel of a[k], up to that of
    b[k]; positions in a frame where voxel i spans [i, i + 1). A segment is followed from face to face: each voxel
    face it crosses moves it one voxel along that face's axis, in the order of the crossings, so the voxels of a
    segment are connected face to face. (Through a voxel edge or corner it crosses two or three faces at once;
    they are taken in the order x, y, z.) As swc-traces-tiff-stack-voxels-i889 draws an edge."""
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


class _Traces(_Canvas):
    """The SWCs of the blocks, drawn: 1 on a trace, 0 elsewhere."""
    dtype: np.dtype = np.dtype("uint8")

    def __init__(self, io: IO, blocks: list[_Block]) -> None:
        super().__init__(io, blocks)
        self._drawn: dict[int, np.ndarray] = {}     # block -> its marked voxels (m, 3) as page, row, column

    def _voxels(self, k: int) -> np.ndarray:
        if k in self._drawn:
            self._drawn[k] = self._drawn.pop(k)     # used last, dropped last
            return self._drawn[k]
        block = self._blocks[k]
        url = block.url(block.swc)
        xyz, parent, lines = _swc(_text(self._io, url), url)
        voxel = np.floor(xyz).astype(np.int64)      # voxel i spans [i, i + 1): a whole number is a voxel corner
        size = np.array([block.cols, block.rows, block.depth])
        inside = ((voxel >= 0) & (voxel < size)).all(axis=1)
        child = np.flatnonzero(parent >= 0)
        child = child[(voxel[child] != voxel[parent[child]]).any(axis=1)]
        if len(xyz) and (not inside.any() or np.abs(xyz).max() > FAR
                         or np.abs(voxel[child] - voxel[parent[child]]).sum() > FAR):
            low, high = xyz.min(axis=0), xyz.max(axis=0)
            raise ValueError(
                f"{url}: its {len(xyz)} nodes are not a trace in its block ({int(inside.sum())} of them lie in "
                f"it). x, y, z are read as column, row and page of the block, voxel i spanning i to i + 1, so the "
                f"block holds x from 0 to below {block.cols}, y to below {block.rows} and z to below "
                f"{block.depth}: {block.said()}. The file's nodes span x {low[0]:g} to {high[0]:g}, y {low[1]:g} "
                f"to {high[1]:g}, z {low[2]:g} to {high[2]:g} (the first on line {lines[0]}). A trace that leaves "
                "its block is drawn up to the block's faces; one that is nowhere in it, or far from it, was not "
                "made in this block")
        marked = np.concatenate([voxel, _crossed(xyz[child], xyz[parent[child]])])
        marked = marked[((marked >= 0) & (marked < size)).all(axis=1)]     # beyond the block there is no image
        marked = np.unique(marked, axis=0)[:, ::-1]
        if len(self._drawn) >= KEPT:
            del self._drawn[next(iter(self._drawn))]
        self._drawn[k] = marked
        return marked

    def _fill(self, out: np.ndarray, k: int, planes: np.ndarray, pages: np.ndarray,
              rows: tuple[np.ndarray, np.ndarray], cols: tuple[np.ndarray, np.ndarray]) -> None:
        block, marked = self._blocks[k], self._voxels(k)
        to = []                                     # per axis: index in the block -> index in out, -1 if not read
        for n, (index_out, index_block) in zip((block.depth, block.rows, block.cols), ((planes, pages), rows, cols)):
            place = np.full(n, -1, np.int64)
            place[index_block] = index_out
            to.append(place)
        z, y, x = (place[marked[:, n]] for n, place in enumerate(to))
        hit = (z >= 0) & (y >= 0) & (x >= 0)
        out[z[hit], y[hit], x[hit]] = 1


def open_array(src: Source, io: IO) -> Array:
    members: list[tuple[str, str]] = []
    for given in src.urls:
        for url in io.expand(given):
            zip_url, member = _split(url)
            if member is None:
                raise ValueError(f"{url} is not a zip member: the urls are `<zip url>::<member or glob>`, the TIFFs "
                                 "of the blocks (`<zip>::*/3D/image/*.tif`) for the images or their SWC files "
                                 "(`<zip>::*/3D/swc/*.swc`) for the traces")
            members.append((zip_url, member))
    if not members:
        raise ValueError("no urls: give the TIFFs of the blocks (`<zip>::*/3D/image/*.tif`) for the images or "
                         "their SWC files (`<zip>::*/3D/swc/*.swc`) for the traces")
    tiffs = [m for _, m in members if m.lower().endswith(TIFF)]
    swcs = [m for _, m in members if m.lower().endswith(SWC)]
    if len(tiffs) != len(members) and len(swcs) != len(members):
        rest = sorted({m for _, m in members} - set(tiffs) - set(swcs))
        raise ValueError(
            f"the urls match {len(tiffs)} TIFF(s) ({_quote(tiffs) or 'none'}), {len(swcs)} SWC file(s) "
            f"({_quote(swcs) or 'none'}) and {len(rest)} other file(s) ({_quote(rest) or 'none'}). An array is the "
            "images (every url a .tif) or the traces (every url a .swc) of a set of blocks; the other file of "
            f"each block is found through its folder's {TASKS}, so name one kind only")
    if len(set(members)) != len(members):
        twice = sorted({m for pair in members if members.count(pair) > 1 for m in pair[1:]})
        raise ValueError(f"the urls name {len(twice)} file(s) more than once: {_quote(twice)}")
    blocks = _blocks(io, members, traces=bool(swcs))
    return _Traces(io, blocks) if swcs else _Images(io, blocks)
