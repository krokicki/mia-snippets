"""A label only: the structures of one scan (body, bones, skull, brain, guts), kept as closed triangle surfaces in
one STL file per structure, filled as one `zyx` semantic label (uint8) on the grid of the scan's TIFF slices, which
are the members of one tar.gz archive.

`urls`, told apart by their names, in any order. A name is the last part of the url's path that ends in `.stl`,
`.tar.gz` or `.tgz`, so a download link that goes on behind the file's name is read as the file
(`https://zenodo.org/api/records/10951411/files/NF54_bones.stl/content` is `NF54_bones.stl`):

    one or more .stl        binary STL (80 bytes of header, a triangle count, 50 bytes a triangle; a header that
                            starts with text, `[Unit:Millimeter] (Written by VGL 4.2.0`, is still binary) or ASCII
                            STL (`solid ... vertex x y z ...`). Named <scan>_<structure>.stl: the word behind the
                            last `_` decides the id (CLASSES)
    one .tar.gz / .tgz      the slice series the label pairs with: one single-page grey TIFF per z slice, the
                            members `params.members` matches (default: every .tif / .tiff member). The archive is
                            inflated once, as a stream, to count them, and the first is opened for its rows,
                            columns and resolution tags. No pixel is decoded

Mesh coordinates are millimetres in a frame nothing states: the tool that wrote the mesh chose it, and the scan it
was drawn on. Two params say how it lies on the grid: `mesh_axes` = [for z, for y, for x], the mesh coordinate that
runs along each grid axis, `-` before one that runs against it, and `mesh_origin` = [z, y, x], the place on the grid
(in voxels) of the mesh frame's point 0, 0, 0:

    page, row, column (continuous) = mesh_origin + or - the mesh coordinate of that grid axis / its voxel size

and voxel (page k, row j, column i) holds the id of the structure whose surface encloses its centre
(i + 0.5, j + 0.5, k + 0.5), 0 where none does. Where several do, the one enclosing the least volume keeps it.

`open_array` scans the archive. The meshes are fetched whole (an STL has no index: where a surface lies is known
only from all its triangles) at the first `read`, which then fills only the planes and the window it is asked for.
"""
import gzip
import io as stdio
import re
import tarfile
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "stl-structure-meshes-tiff-targz-grid-i1291"
CLASSES = {1: "body", 2: "bones", 3: "skull", 4: "brain", 5: "guts"}        # id -> structure
TRIANGLE = np.dtype([("normal", "<f4", 3), ("corners", "<f4", (3, 3)), ("attribute", "<u2")])   # 50 bytes
MESH_UNIT_NM = 1e6              # mesh coordinates are millimetres
AXES = {"x": (0, 1.0), "y": (1, 1.0), "z": (2, 1.0), "+x": (0, 1.0), "+y": (1, 1.0), "+z": (2, 1.0),
        "-x": (0, -1.0), "-y": (1, -1.0), "-z": (2, -1.0)}      # a mesh_axes entry: mesh coordinate, direction
TAG_UNIT_NM = {2: 25.4e6, 3: 1e7}       # the TIFF ResolutionUnit: inch, centimetre
MESH, GRID = (".stl",), (".tar.gz", ".tgz")
TIFF = (".tif", ".tiff")
SHOWN = 12                      # names listed in an error at most
PIECE = 64 << 20                # bytes of an ASCII STL parsed at a time
BATCH = 1 << 20                 # triangles worked on at a time, where a whole mesh at once would cost memory
Index = int | slice


def _name(url: str) -> str:
    """The file a url names: the last part of its path with one of the endings read here, else its last part."""
    parts = [p for p in url.split("::")[-1].split("?")[0].split("#")[0].split("/") if p]
    for part in reversed(parts):
        if part.lower().endswith(MESH + GRID):
            return part
    return parts[-1] if parts else url


def _natural(name: str) -> list[tuple[int, int | str]]:
    """Sort key: runs of digits by their number, so slice 10 follows slice 9 whatever the padding."""
    return [(0, int(p)) if p.isdigit() else (1, p) for p in re.split(r"(\d+)", name)]


def _folders(names: list[str]) -> str:
    """Names by folder, for an error: each folder with its number of names and its first and last."""
    by: dict[str, list[str]] = {}
    for n in sorted(names, key=_natural):
        by.setdefault(n.rpartition("/")[0], []).append(n.rpartition("/")[2])
    parts = [f"{folder + '/' if folder else ''}{{{files[0]}{' ... ' + files[-1] if len(files) > 1 else ''}}} "
             f"({len(files)})" for folder, files in list(by.items())[:SHOWN]]
    return "; ".join(parts) + (f"; and {len(by) - SHOWN} more folders" if len(by) > SHOWN else "")


# ---------------------------------------------------------------------------------------------------- the meshes

def _ascii(path: Path, url: str) -> np.ndarray:
    """The corners of an ASCII STL, (m, 3, 3) float32: the three numbers behind each `vertex`, three to a facet.
    Read a piece at a time, cut at a line's end; the first line (`solid <any text>`) is not searched."""
    found: list[np.ndarray] = []
    with open(path, "rb") as f:
        f.readline()
        rest = b""
        while True:
            piece = f.read(PIECE)
            data = rest + piece
            cut = len(data) if not piece else data.rfind(b"\n") + 1
            data, rest = data[:cut], data[cut:]
            if data:
                words = np.array(data.split())
                at = np.flatnonzero(words == b"vertex")
                if len(at) and at[-1] + 3 >= len(words):
                    raise ValueError(f"{url}: ASCII STL that ends inside a `vertex` line")
                try:
                    found.append(words[at[:, None] + np.arange(1, 4)].astype(np.float32))
                except ValueError:
                    raise ValueError(f"{url}: ASCII STL with a `vertex` line that is not three numbers") from None
            if not piece:
                break
    points = np.concatenate(found) if found else np.empty((0, 3), np.float32)
    if len(points) % 3:
        raise ValueError(f"{url}: ASCII STL whose {len(points)} `vertex` lines are not three to a facet")
    return points.reshape(-1, 3, 3)


def _stl(path: Path, url: str) -> np.ndarray:
    """The triangles of one STL file as (m, 3 corners, xyz) float32, in the file's units."""
    size = path.stat().st_size
    with open(path, "rb") as f:
        head = f.read(84)
    count = int.from_bytes(head[80:84], "little") if len(head) == 84 else 0
    if count and 84 + 50 * count == size:           # binary, whatever text its header starts with
        tri = np.ascontiguousarray(np.fromfile(path, dtype=TRIANGLE, count=count, offset=84)["corners"])
    elif head.lstrip()[:5].lower() == b"solid":
        tri = _ascii(path, url)
    else:
        raise ValueError(f"{url}: {size} bytes are neither binary STL (84 + 50 x the triangle count at byte 80, "
                         f"here {count}) nor ASCII STL (`solid ...`); first bytes {head[:16]!r}")
    if not len(tri) or not np.isfinite(tri).all():
        raise ValueError(f"{url}: {len(tri)} triangles, or a coordinate that is not a finite number")
    return tri


def _mix(h: np.ndarray) -> np.ndarray:
    """A 64-bit mixer (splitmix64's), in place."""
    h ^= h >> np.uint64(30)
    h *= np.uint64(0xBF58476D1CE4E5B9)
    h ^= h >> np.uint64(27)
    h *= np.uint64(0x94D049BB133111EB)
    h ^= h >> np.uint64(31)
    return h


def _open_edges(tri: np.ndarray) -> tuple[int, int]:
    """How many of a surface's edges belong to an odd number of its triangles, and how many edges it has. A
    corner is known by a 64-bit hash of its three float32 (two corners are one point when their bits are the
    same, -0.0 as 0.0), an edge by a hash of its two corners in either order; only the edge hashes are held."""
    edges = np.empty(3 * len(tri), np.uint64)
    used = 0
    keys = (np.uint64(0x9E3779B97F4A7C15), np.uint64(0xC2B2AE3D27D4EB4F), np.uint64(0x165667B19E3779F9))
    with np.errstate(over="ignore"):
        for start in range(0, len(tri), BATCH):
            bits = (tri[start:start + BATCH] + np.float32(0)).view(np.uint32).astype(np.uint64)     # (n, 3, 3)
            corner = _mix(bits[:, :, 0] * keys[0] + _mix(bits[:, :, 1] * keys[1] + _mix(bits[:, :, 2] + keys[2])))
            for a, b in ((0, 1), (1, 2), (2, 0)):
                p, q = corner[:, a], corner[:, b]
                keep = p != q                       # a triangle with two corners at one point has no edge there
                lo, hi = np.minimum(p, q)[keep], np.maximum(p, q)[keep]
                edges[used:used + len(lo)] = _mix(lo * keys[0] + _mix(hi + keys[1]))
                used += len(lo)
    edges = edges[:used]
    edges.sort()
    first = np.flatnonzero(np.concatenate(([True], edges[1:] != edges[:-1])))
    uses = np.diff(np.concatenate((first, [used])))
    return int((uses % 2).sum()), len(uses)


def _volume(tri: np.ndarray) -> float:
    """The volume a closed surface encloses, in its units cubed."""
    centre = tri[::max(1, len(tri) // 100000)].mean(axis=(0, 1), dtype=np.float64)
    total = 0.0
    for start in range(0, len(tri), BATCH):
        c = tri[start:start + BATCH].astype(np.float64) - centre
        total += float(np.einsum("ij,ij->", c[:, 0], np.cross(c[:, 1], c[:, 2])))
    return abs(total) / 6


def _fill(t: np.ndarray, ids: np.ndarray, order: list[int], zc: float, ys: range, xs: range,
          out: np.ndarray) -> None:
    """Paint into `out` (rows ys, columns xs, both step 1) the ids of the surfaces that enclose pixel centres on the
    plane z = zc. `t` is (m, 3 corners, (column, row, page)) float64, every triangle with a corner below zc and one
    at or above it; `ids` names each triangle's surface; `order` is painted in turn, the last keeping a shared pixel.
    """
    above = t[:, :, 2] >= zc                                    # a corner on the plane counts as above it
    # each cut triangle has one corner alone on its side: the two edges from it cross the plane
    alone = np.where(above.sum(axis=1) == 1, np.argmax(above, axis=1), np.argmin(above, axis=1))
    every = np.arange(len(t))
    ends = []
    for step in (1, 2):
        a, b = t[every, alone], t[every, (alone + step) % 3]
        swap = a[:, 2] > b[:, 2]                                # always from the lower corner to the upper, so
        lo = np.where(swap[:, None], b, a)                      # that the two triangles of an edge get the
        hi = np.where(swap[:, None], a, b)                      # same point
        f = (zc - lo[:, 2]) / (hi[:, 2] - lo[:, 2])
        ends.append(lo[:, :2] + f[:, None] * (hi[:, :2] - lo[:, :2]))
    p, q = ends                                                 # the outlines' segments, as (column, row)
    swap = p[:, 1] > q[:, 1]
    lo, hi = np.where(swap[:, None], q, p), np.where(swap[:, None], p, q)
    # a segment crosses the centre line of row j (y = j + 0.5) when lo.y < j + 0.5 <= hi.y
    first = np.maximum(np.floor(lo[:, 1] - 0.5).astype(np.int64) + 1, ys.start)
    last = np.minimum(np.floor(hi[:, 1] - 0.5).astype(np.int64), ys.stop - 1)
    n = np.clip(last - first + 1, 0, None)
    seg = np.repeat(np.arange(len(n)), n)
    if not len(seg):
        return
    j = first[seg] + (np.arange(len(seg)) - np.repeat(np.cumsum(n) - n, n))
    f = (j + 0.5 - lo[seg, 1]) / (hi[seg, 1] - lo[seg, 1])
    x = lo[seg, 0] + f * (hi[seg, 0] - lo[seg, 0])
    # the first column whose centre is at or right of the crossing, within the window (len(xs): none)
    i = np.clip(np.ceil(x - 0.5), xs.start, xs.stop).astype(np.int64) - xs.start
    owner = ids[seg]
    width = len(xs) + 1
    for value in order:
        mine = owner == value
        if not mine.any():
            continue
        jj, ii = j[mine] - ys.start, i[mine]
        j0, j1, i0 = jj.min(), jj.max() + 1, ii.min()
        if i0 >= len(xs):
            continue
        w = width - i0
        flips = np.bincount((jj - j0) * w + (ii - i0), minlength=(j1 - j0) * w).reshape(j1 - j0, w)
        inside = (np.cumsum(flips, axis=1)[:, :-1] % 2).astype(bool)        # crossings to the left: odd
        out[j0:j1, i0:][inside] = value


# ------------------------------------------------------------------------------------------------------ the grid

class _Grid:
    """What the archive says of the slice series: its size, and the voxel size the first slice's tags give."""

    def __init__(self, shape: tuple[int, int, int], said: dict[str, float], says: str):
        self.shape, self.said, self.says = shape, said, says


def _slice(data: bytes, where: str) -> tuple[int, int, dict[str, float], str]:
    """Rows and columns of a slice, the voxel size its resolution tags give in nm (y, x, and z as their mean where
    they agree to 0.1%: a CT reconstruction's voxels are cubes; empty where the tags give none), and the tags in
    words."""
    try:
        tif = tifffile.TiffFile(stdio.BytesIO(data))
    except tifffile.TiffFileError as e:
        raise ValueError(f"{where} is not a TIFF file ({e}); narrow params.members to the slices") from None
    with tif:
        page = tif.pages[0]
        if len(tif.pages) != 1 or page.samplesperpixel != 1 or len(page.shape) != 2:
            raise ValueError(f"{where}: {len(tif.pages)} page(s) of shape {page.shape}, {page.samplesperpixel} "
                             "sample(s) per pixel; the grid is a series of one-page grey slices, one a member, "
                             "their number being z")
        tags = page.tags
        unit = int(tags["ResolutionUnit"].value) if "ResolutionUnit" in tags else None
        said: dict[str, float] = {}
        shown = {}
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = tags[tag].value if tag in tags else (0, 0)
            shown[tag] = f"{num}/{den}" if tag in tags else None
            if unit in TAG_UNIT_NM and num and den:
                said[a] = den / num * TAG_UNIT_NM[unit]
        if set(said) == {"y", "x"} and abs(said["y"] - said["x"]) <= 1e-3 * said["x"]:
            said["z"] = (said["y"] + said["x"]) / 2
        says = (f"XResolution {shown['XResolution']}, YResolution {shown['YResolution']}, ResolutionUnit {unit} "
                "(2 inch, 3 centimetre)" + (f", that is {said['y']:.3f} nm a pixel on y and {said['x']:.3f} on x" if len(said) > 1 else ""))
        return int(page.shape[0]), int(page.shape[1]), said, says


def _scan(raw: BinaryIO, url: str, members: str | None) -> _Grid:
    """Inflate the archive once, as a stream, counting the members that are slices; the first is read."""
    asked = f"params.members {members!r}" if members is not None else "the default, every .tif or .tiff member,"
    names: list[str] = []
    found: set[str] = set()
    first: tuple[int, int, dict[str, float], str] | None = None
    try:
        with gzip.GzipFile(fileobj=raw) as gz, tarfile.open(fileobj=gz, mode="r|") as tar:
            for info in tar:
                if not info.isfile():
                    continue
                names.append(info.name)
                if not (fnmatchcase(info.name, members) if members is not None
                        else info.name.lower().endswith(TIFF)):
                    continue
                if info.name in found:
                    raise ValueError(f"{url} holds the member {info.name!r} twice; which one is the plane is not "
                                     "said")
                found.add(info.name)
                if first is None:
                    member = tar.extractfile(info)
                    first = _slice(member.read() if member else b"", f"{url} member {info.name!r}")
    except (tarfile.TarError, gzip.BadGzipFile, EOFError) as e:
        raise ValueError(f"{url} is not a gzip-compressed tar archive, or a broken one: {e}") from None
    if first is None:
        tiffs = [n for n in names if n.lower().endswith(TIFF)]
        other = [n for n in names if not n.lower().endswith(TIFF)]
        raise ValueError(f"no member of {url} matches {asked}; the archive holds {len(names)} files, {len(tiffs)} "
                         f"of them named .tif or .tiff: {_folders(tiffs) if tiffs else 'none'}"
                         + (f"; the others: {_folders(other)}" if other else ""))
    rows, columns, said, says = first
    return _Grid((len(found), rows, columns), said, says)


_GRIDS: dict[tuple[int, str, str | None], tuple[IO, _Grid]] = {}   # the io is held so that its id stays its own


def _grid(io: IO, url: str, members: str | None) -> _Grid:
    key = (id(io), url, members)
    if key not in _GRIDS:
        try:
            with io.open(url) as raw:
                grid = _scan(raw, url, members)
        except NeedsFetch:      # a server that does not serve ranges: the archive is staged whole
            with open(io.fetch(url), "rb") as raw:
                grid = _scan(raw, url, members)
        _GRIDS[key] = io, grid
    return _GRIDS[key][1]


# ----------------------------------------------------------------------------------------------------- the label

class _Structures:
    axes = "zyx"
    access = "plane"            # the meshes are fetched whole at the first read; a plane then costs no bytes
    dtype = np.dtype(np.uint8)

    def __init__(self, io: IO, shape: tuple[int, int, int], voxel: dict[str, float],
                 meshes: list[tuple[int, str]], frame: list[tuple[int, float]] | None,
                 origin: tuple[float, float, float] | None, says: str):
        self.shape, self.voxel_size_nm = shape, voxel
        self.structures = {i: CLASSES[i] for i, _ in meshes}        # the ids this label holds
        self._io, self._meshes, self._frame, self._origin, self._says = io, meshes, frame, origin, says
        self._tri: np.ndarray | None = None

    def _load(self) -> None:
        """Fetch every mesh and bring it to continuous voxel coordinates (column, row, page) of the grid."""
        if self._tri is not None:
            return
        v = self.voxel_size_nm
        tris: list[np.ndarray] = []
        volume: dict[int, float] = {}
        spans = []
        for i, url in self._meshes:
            tri = _stl(self._io.fetch(url), url)
            odd, edges = _open_edges(tri)
            if odd:
                raise ValueError(f"{url}: {len(tri)} triangles, {odd} of whose {edges} edges belong to an odd "
                                 "number of triangles: the surface is not closed and encloses no volume to fill")
            volume[i] = _volume(tri)        # mm3
            lo, hi = tri.min(axis=(0, 1)), tri.max(axis=(0, 1))
            spans.append(f"{CLASSES[i]} x {lo[0]:.2f}..{hi[0]:.2f}, y {lo[1]:.2f}..{hi[1]:.2f}, "
                         f"z {lo[2]:.2f}..{hi[2]:.2f}")
            tris.append(tri)
        mm_lo = np.min([t.min(axis=(0, 1)) for t in tris], axis=0).astype(np.float64)
        mm_hi = np.max([t.max(axis=(0, 1)) for t in tris], axis=0).astype(np.float64)
        centre = [n / 2 for n in self.shape]
        what = (f"in mm on the mesh axes the surfaces span: {'; '.join(spans)}. The grid is z, y, x {self.shape} "
                f"voxels of {[round(v[a], 3) for a in 'zyx']} nm, "
                f"{' x '.join(f'{n * v[a] / 1e6:.2f}' for a, n in zip('zyx', self.shape))} mm, its centre at "
                f"voxel {centre}")
        if self._frame is None:
            raise ValueError('params.mesh_axes is required: the mesh coordinate along the grid\'s z, y and x, with '
                             '- before one that runs against it, e.g. ["z", "y", "x"] or ["z", "-y", "x"] '
                             f"(nothing states it). To choose it: {what}. A mesh extent longer than a grid axis "
                             "cannot lie along it; which of the orders that fit, and which directions, has to be "
                             "measured against the image (README)")
        (cz, sz), (cy, sy), (cx, sx) = self._frame
        pick = [cx, cy, cz]
        per = MESH_UNIT_NM / np.array([v["x"], v["y"], v["z"]]) * np.array([sx, sy, sz])
        ends = np.stack([mm_lo[pick] * per, mm_hi[pick] * per])      # voxels (column, row, page) from the mesh zero
        lo, hi = ends.min(axis=0), ends.max(axis=0)
        size = np.array(self.shape[::-1], dtype=float)
        order = ((2, "z"), (1, "y"), (0, "x"))
        fits = ", ".join(f"{a} {int(np.ceil(-lo[n]))}..{int(np.floor(size[n] - hi[n]))}" for n, a in order)
        about = (f"{what}; along the grid's axes as mesh_axes has them the meshes span "
                 f"{', '.join(f'{a} {lo[n]:.1f}..{hi[n]:.1f}' for n, a in order)} voxels from the mesh frame's "
                 f"origin, and lie wholly on the grid for mesh_origin within {fits} (an empty range: other "
                 f"mesh_axes, another voxel size, or not this scan's meshes). The first slice says: {self._says}")
        if self._origin is None:
            raise ValueError("params.mesh_origin [z, y, x] is required: where on the grid, in voxels, the point "
                             f"0, 0, 0 of the mesh frame lies (nothing states it). To choose it: {about}. A mesh "
                             "whose extent straddles 0 on every axis was written about its volume's centre, "
                             f"here {centre}; one with positive coordinates from its volume's corner, [0, 0, 0]. "
                             "Either is a candidate to measure against the image (README), not a fact")
        origin = np.array(self._origin[::-1], dtype=float)
        inside = np.clip(np.minimum(hi + origin, size) - np.maximum(lo + origin, 0), 0, None)
        if (inside < 0.5 * (hi - lo)).any():
            raise ValueError(f"mesh_origin {list(self._origin)} leaves less than half of the meshes on the grid on "
                             f"some axis: {about}")
        self._order = sorted(volume, key=lambda i: (-volume[i], -i))    # painted in turn: the smallest last
        self._ids = np.concatenate([np.full(len(t), i, dtype=np.uint8) for (i, _), t in zip(self._meshes, tris)])
        placed = np.empty((len(self._ids), 3, 3), np.float32)
        at = 0
        while tris:
            tri = tris.pop(0)
            for start in range(0, len(tri), BATCH):
                part = tri[start:start + BATCH][:, :, pick].astype(np.float64) * per + origin
                placed[at:at + len(part)] = part
                at += len(part)
        self._zlo, self._zhi = placed[:, :, 2].min(axis=1), placed[:, :, 2].max(axis=1)
        self._tri = placed

    def _plane(self, k: int, ys: range, xs: range) -> np.ndarray:
        """The ids on plane k, in the window of rows ys and columns xs (both step 1)."""
        assert self._tri is not None
        out = np.zeros((len(ys), len(xs)), dtype=self.dtype)
        zc = np.float32(k + 0.5)
        cut = np.flatnonzero((self._zlo < zc) & (self._zhi >= zc))
        if len(cut) and out.size:
            _fill(self._tri[cut].astype(np.float64), self._ids[cut], self._order, float(zc), ys, xs, out)
        return out

    def read(self, region: dict[str, Index]) -> np.ndarray:
        idx = [region.get(a, slice(None)) for a in "zyx"]
        spans = []
        for a, n, r in zip("zyx", self.shape, idx):
            if isinstance(r, slice):
                spans.append(range(n)[r])
            else:
                if not -n <= r < n:
                    raise IndexError(f"{a} index {r} out of range for {n}")
                spans.append(range(n)[r:r + 1] if r >= 0 else range(n)[n + r:n + r + 1])
        zs, ys, xs = spans
        y0, y1 = (min(ys), max(ys) + 1) if len(ys) else (0, 0)
        x0, x1 = (min(xs), max(xs) + 1) if len(xs) else (0, 0)
        out = np.zeros((len(zs), len(ys), len(xs)), dtype=self.dtype)
        if out.size:
            self._load()
            pick = np.ix_([y - y0 for y in ys], [x - x0 for x in xs])
            for n, k in enumerate(zs):
                out[n] = self._plane(k, range(y0, y1), range(x0, x1))[pick]
        return out[tuple(slice(None) if isinstance(r, slice) else 0 for r in idx)]


def _three(value: Any, name: str, positive: bool) -> tuple[float, float, float] | None:
    if value is None:
        return None
    if not (isinstance(value, (list, tuple)) and len(value) == 3 and all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < float("inf") and
            (v > 0 or not positive) for v in value)):
        raise ValueError(f"params.{name} {value!r} must be three {'positive ' if positive else ''}numbers [z, y, x]")
    return float(value[0]), float(value[1]), float(value[2])


def _structures(urls: list[str]) -> list[tuple[int, str]]:
    """(id, url) of each mesh, by id. The structure is the word behind the last `_` of <scan>_<structure>.stl."""
    known = ", ".join(f"{i} {n}" for i, n in CLASSES.items())
    by_name = {n: i for i, n in CLASSES.items()}
    found: dict[int, str] = {}
    scans = set()
    for url in urls:
        scan, _, word = PurePosixPath(_name(url)).stem.rpartition("_")
        word = word.lower()
        if not scan or word not in by_name:
            raise ValueError(f"{url}: a mesh is named <scan>_<structure>.stl and the structure decides its id; "
                             f"{_name(url)!r} names none of: {known}")
        i = by_name[word]
        if i in found:
            raise ValueError(f"{found[i]} and {url} are both the structure {word!r} (id {i}): one label holds "
                             "each structure once, the meshes of one scan")
        found[i] = url
        scans.add(scan)
    if len(scans) > 1:
        raise ValueError(f"the .stl files are of {len(scans)} scans ({sorted(scans)[:SHOWN]}): one label is the "
                         "structures of one scan, <scan>_<structure>.stl with one <scan>")
    return sorted(found.items())


def open_array(src: Source, io: IO) -> Array:
    unknown = set(src.params) - {"mesh_axes", "mesh_origin", "voxel_size_nm", "members"}
    if unknown:
        raise ValueError(f"unknown params {sorted(unknown)}; {NAME} takes mesh_axes, mesh_origin, voxel_size_nm "
                         "and members")
    origin = _three(src.params.get("mesh_origin"), "mesh_origin", positive=False)
    axes = src.params.get("mesh_axes")
    frame = None
    if axes is not None:
        if not (isinstance(axes, (list, tuple)) and len(axes) == 3 and all(isinstance(a, str) and a in AXES
                                                                             for a in axes)
                and sorted(AXES[a][0] for a in axes) == [0, 1, 2]):
            raise ValueError(f"params.mesh_axes {axes!r} must name each of the mesh coordinates x, y, z once, as "
                             'the one along the grid\'s z, y and x, with - before one that runs against it, e.g. '
                             '["z", "y", "x"]')
        frame = [AXES[a] for a in axes]
    given = _three(src.params.get("voxel_size_nm"), "voxel_size_nm", positive=True)
    members = src.params.get("members")
    if members is not None and not (isinstance(members, str) and members):
        raise ValueError(f"params.members must be a glob over the archive's member names, got {members!r}")
    urls = sorted(set(src.urls))
    stls = [u for u in urls if _name(u).lower().endswith(MESH)]
    grids = [u for u in urls if _name(u).lower().endswith(GRID)]
    other = [u for u in urls if u not in stls and u not in grids]
    if not stls or len(grids) != 1 or other:
        raise ValueError("urls must be the .stl meshes of one scan (one file a structure) and the one .tar.gz of "
                         f"its slices, in any order; got {len(stls)} .stl, {len(grids)} .tar.gz / .tgz and "
                         f"{len(other)} other file(s) {other[:SHOWN]} from urls {list(src.urls)[:SHOWN]}")
    meshes = _structures(stls)
    grid = _grid(io, grids[0], members)
    if given is not None:
        voxel = dict(zip("zyx", given))
    elif set(grid.said) == {"z", "y", "x"}:
        voxel = {a: grid.said[a] for a in "zyx"}
    else:
        raise ValueError(f"{grids[0]}: the first slice states no voxel size on y and x ({grid.says}), and mesh "
                         "coordinates are millimetres. Set params.voxel_size_nm to [z, y, x] in nm")
    array = _Structures(io, grid.shape, voxel, meshes, frame, origin, grid.says)
    if frame is None or origin is None:
        array._load()           # raises, saying where the meshes lie and which mesh_axes and mesh_origin fit them
    return array
