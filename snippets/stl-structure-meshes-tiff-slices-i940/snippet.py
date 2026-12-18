"""A label only: the anatomical structures of one specimen, kept as closed triangle surfaces in one STL file per
structure, filled as one `zyx` semantic label (uint8) on the grid of the specimen's TIFF slices.

`urls`, told apart by their names, in any order, globs allowed (`<folder>/::*.stl`, `<zip>::<glob>`):

    one or more .stl        binary STL (80 bytes of header, a triangle count, 50 bytes a triangle; a header that
                            starts with text, `COLOR=...` or a file path, is still binary) or ASCII STL
                            (`solid ... vertex x y z ...`). Named <specimen>-<number>-<structure>.stl: the
                            structure's name decides the id (CLASSES), the number does not
    the .tif of the grid    the slice series the label pairs with, one page per file (the files counted are z), or
                            one multi-page stack. Only the first is opened, for its sizes and resolution tags: no
                            pixel is read

Mesh coordinates are millimetres in the frame of the scan the structures were drawn in. The deposited slices are
a crop of that scan, turned or mirrored, and not the same way for every specimen. Two params say how:
`mesh_axes` = [for z, for y, for x], the mesh coordinate that runs along each grid axis, `-` before one that runs
against it (["z", "-x", "y"]: pages along mesh z, rows against mesh x, columns along mesh y), and
`mesh_origin` = [z, y, x], the place on the grid (in voxels, usually outside it) of the mesh frame's point 0, 0, 0:

    page, row, column (continuous) = mesh_origin + or - the mesh coordinate of that grid axis / its voxel size

and voxel (page k, row j, column i) holds the id of the structure whose surface encloses its centre
(i + 0.5, j + 0.5, k + 0.5), 0 where none does. Where several do, the one enclosing the least volume keeps it.

`open_array` lists the urls and reads the first TIFF's page directory. The meshes are fetched whole (an STL has
no index: where a surface lies is known only from all its triangles) at the first `read`, which then fills only
the planes and the window it is asked for.
"""
import re
from pathlib import Path, PurePosixPath

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

# id -> structure. 1..22 are the numbers the adults' files carry, where 21 is `21a-testis` in males and
# `21b-eggs` in females: the eggs get 23. 24 is the whole brain, which only the juveniles' files outline.
CLASSES = {1: "brain-stem", 2: "bulbus", 3: "cerebellum", 4: "diencephalon", 5: "eye-layer-choridea",
           6: "eye-layer-retina", 7: "eye-layer-sclera", 8: "heart", 9: "hypophysis", 10: "intestines", 11: "lens",
           12: "liver", 13: "muscles", 14: "olfactory-bulb", 15: "optic-nerve", 16: "sinus-venosus",
           17: "spinal-cord", 18: "stomach", 19: "swimming-bladder", 20: "telencephalon", 21: "testis",
           22: "optic-tectum", 23: "eggs", 24: "brain"}
SPELLED = {"hypohysis": "hypophysis", "mucles": "muscles"}      # as two of the deposit's files spell them
NAME = re.compile(r"^(?P<specimen>.+?)-(?P<number>\d+[a-z]?)-(?P<structure>[A-Za-z][A-Za-z_-]*)$")
TRIANGLE = np.dtype([("normal", "<f4", 3), ("corners", "<f4", (3, 3)), ("attribute", "<u2")])   # 50 bytes
VERTEX = re.compile(r"vertex\s+(\S+)\s+(\S+)\s+(\S+)")
MESH_UNIT_NM = 1e6              # mesh coordinates are millimetres
AXES = {"x": (0, 1.0), "y": (1, 1.0), "z": (2, 1.0), "+x": (0, 1.0), "+y": (1, 1.0), "+z": (2, 1.0),
        "-x": (0, -1.0), "-y": (1, -1.0), "-z": (2, -1.0)}      # a mesh_axes entry: mesh coordinate, direction
UNIT_NM = {"nm": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3, "micron": 1e3, "mm": 1e6, "cm": 1e7,
           "inch": 25.4e6}
TAG_UNIT_NM = {2: 25.4e6, 3: 1e7}       # the TIFF ResolutionUnit: inch, centimetre
SHOWN = 40                      # entries listed in an error at most
Index = int | slice


def _name(url: str) -> str:
    return PurePosixPath(url.split("::")[-1].split("?")[0]).name


def _natural(url: str) -> list[tuple[int, int | str]]:
    """Sort key: runs of digits by their number, so slice 10 follows slice 9 whatever the padding."""
    return [(0, int(p)) if p.isdigit() else (1, p) for p in re.split(r"(\d+)", _name(url))]


def _stl(path: Path, url: str) -> np.ndarray:
    """The triangles of one STL file as (m, 3 corners, xyz) float32, in the file's units."""
    size = path.stat().st_size
    with open(path, "rb") as f:
        head = f.read(84)
    count = int.from_bytes(head[80:84], "little") if len(head) == 84 else 0
    if count and 84 + 50 * count == size:           # binary, whatever text its header starts with
        tri = np.ascontiguousarray(np.fromfile(path, dtype=TRIANGLE, count=count, offset=84)["corners"])
    elif head.lstrip()[:5].lower() == b"solid":
        found = VERTEX.findall(path.read_bytes().decode("ascii", "replace"))
        try:
            tri = np.array(found, dtype=np.float32).reshape(-1, 3, 3)
        except ValueError:
            raise ValueError(f"{url}: ASCII STL whose {len(found)} `vertex` lines are not three numbers each, "
                             "three to a facet") from None
    else:
        raise ValueError(f"{url}: {size} bytes are neither binary STL (84 + 50 x the triangle count at byte 80, "
                         f"here {count}) nor ASCII STL (`solid ...`); first bytes {head[:16]!r}")
    if not len(tri) or not np.isfinite(tri).all():
        raise ValueError(f"{url}: {len(tri)} triangles, or a coordinate that is not a finite number")
    return tri


def _open_edges(tri: np.ndarray) -> tuple[int, int]:
    """How many of a surface's edges belong to an odd number of its triangles, and how many edges it has."""
    corners = tri.reshape(-1, 3) + np.float32(0)            # -0.0 and 0.0 are one coordinate
    _, vertex = np.unique(corners.view(np.dtype((np.void, 12))).ravel(), return_inverse=True)
    v = vertex.reshape(-1, 3).astype(np.int64)
    a, b = np.concatenate([v[:, 0], v[:, 1], v[:, 2]]), np.concatenate([v[:, 1], v[:, 2], v[:, 0]])
    keep = a != b                                           # a triangle with two corners at one point has no edge
    _, uses = np.unique(np.minimum(a, b)[keep] * (int(v.max()) + 1) + np.maximum(a, b)[keep], return_counts=True)
    return int((uses % 2).sum()), len(uses)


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


def _grid(io: IO, tiffs: list[str]) -> tuple[tuple[int, int, int], dict[str, float], str]:
    """(pages, rows, columns) of the slice series, the voxel size in nm its first file states (may lack axes), and
    what that file says in words."""
    url = tiffs[0]
    try:
        source: object = io.open(url)
    except NeedsFetch:          # a deflated zip member: stage that member
        source = io.fetch(url)
    with tifffile.TiffFile(source) as tif:
        page = tif.pages[0]
        planes = len(tif.pages) if len(tiffs) == 1 else 1
        if page.samplesperpixel != 1 or len(page.shape) != 2 or (len(tiffs) > 1 and len(tif.pages) != 1):
            raise ValueError(f"{url}: {len(tif.pages)} page(s) of shape {page.shape}, "
                             f"{page.samplesperpixel} sample(s) per pixel; the grid is a series of one-page grey "
                             "slices (their number is z) or one multi-page grey stack")
        meta = tif.imagej_metadata or {}
        unit = UNIT_NM.get(str(meta.get("unit", "")))
        tags = page.tags
        if unit is None and "ResolutionUnit" in tags:
            unit = TAG_UNIT_NM.get(int(tags["ResolutionUnit"].value))
        said: dict[str, float] = {}
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = tags[tag].value if tag in tags else (0, 0)
            if unit and num and den:
                said[a] = den / num * unit
        if unit and meta.get("spacing"):
            said["z"] = float(meta["spacing"]) * unit
        elif set(said) == {"y", "x"} and abs(said["y"] - said["x"]) <= 1e-6 * said["x"]:
            said["z"] = said["x"]       # no slice spacing stated: a CT reconstruction's voxels are cubes
        label = (meta.get("Properties") or {}).get("Slice_Label") or meta.get("Labels")
        says = (f"ImageJ unit {meta.get('unit')!r}, spacing {meta.get('spacing')!r}, "
                f"XResolution {tags['XResolution'].value if 'XResolution' in tags else None}, ResolutionUnit "
                f"{int(tags['ResolutionUnit'].value) if 'ResolutionUnit' in tags else None}, first slice labelled "
                f"{str(label)[:80]!r}")
        return (planes * len(tiffs), int(page.shape[0]), int(page.shape[1])), said, says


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
        tris, volume = [], {}
        for i, url in self._meshes:
            tri = _stl(self._io.fetch(url), url)
            odd, edges = _open_edges(tri)
            if odd:
                raise ValueError(f"{url}: {len(tri)} triangles, {odd} of whose {edges} edges belong to an odd "
                                 "number of triangles: the surface is not closed and encloses no volume to fill")
            c = tri.astype(np.float64) - tri.mean(axis=(0, 1), dtype=np.float64)
            volume[i] = abs(float(np.einsum("ij,ij->", c[:, 0], np.cross(c[:, 1], c[:, 2])))) / 6      # mm3
            tris.append(tri)
        mm_lo = np.min([t.min(axis=(0, 1)) for t in tris], axis=0)
        mm_hi = np.max([t.max(axis=(0, 1)) for t in tris], axis=0)
        what = (f"the {len(tris)} meshes ({_name(self._meshes[0][1])}, ...) span x {mm_lo[0]:.2f}..{mm_hi[0]:.2f}, "
                f"y {mm_lo[1]:.2f}..{mm_hi[1]:.2f}, z {mm_lo[2]:.2f}..{mm_hi[2]:.2f} mm and the grid is z, y, x "
                f"{self.shape} voxels of {[round(v[a], 3) for a in 'zyx']} nm, "
                f"{' x '.join(f'{n * v[a] / 1e6:.2f}' for a, n in zip('zyx', self.shape))} mm")
        if self._frame is None:
            raise ValueError('params.mesh_axes is required: the mesh coordinate along the grid\'s z, y and x, with '
                             '- before one that runs against it, e.g. ["z", "-x", "y"] or ["z", "-y", "-x"] '
                             f"(nothing states it, and it differs between specimens). To choose it: {what}. A "
                             "mesh extent longer than a grid axis cannot lie along it; which of the orders that "
                             "fit, and which directions, has to be measured against the image (README)")
        (cz, sz), (cy, sy), (cx, sx) = self._frame
        per = MESH_UNIT_NM / np.array([v["x"], v["y"], v["z"]]) * np.array([sx, sy, sz])
        parts = [t[:, :, [cx, cy, cz]].astype(np.float64) * per for t in tris]      # voxels (column, row, page)
        del tris
        lo = np.min([t.min(axis=(0, 1)) for t in parts], axis=0)
        hi = np.max([t.max(axis=(0, 1)) for t in parts], axis=0)
        size = np.array(self.shape[::-1], dtype=float)
        order = ((2, "z"), (1, "y"), (0, "x"))
        fits = ", ".join(f"{a} {int(np.ceil(-lo[n]))}..{int(np.floor(size[n] - hi[n]))}" for n, a in order)
        about = (f"{what}; along the grid's axes as mesh_axes has them the meshes span "
                 f"{', '.join(f'{a} {lo[n]:.1f}..{hi[n]:.1f}' for n, a in order)} voxels from the mesh frame's "
                 f"origin, and lie wholly on the grid for mesh_origin within {fits} (an empty range: other "
                 f"mesh_axes, another voxel size, or not this specimen's meshes). The first TIFF says: {self._says}")
        if self._origin is None:
            raise ValueError("params.mesh_origin [z, y, x] is required: where on the grid, in voxels, the point "
                             "0, 0, 0 of the mesh frame lies (the slices are a crop of the scan the meshes were "
                             f"drawn in, and nothing states the crop). To choose it: {about}. Within that range it "
                             "has to be measured against the image (README)")
        origin = np.array(self._origin[::-1], dtype=float)
        inside = np.clip(np.minimum(hi + origin, size) - np.maximum(lo + origin, 0), 0, None)
        if (inside < 0.5 * (hi - lo)).any():
            raise ValueError(f"mesh_origin {list(self._origin)} leaves less than half of the meshes on the grid on "
                             f"some axis: {about}")
        self._order = sorted(volume, key=lambda i: (-volume[i], -i))    # painted in turn: the smallest last
        self._ids = np.concatenate([np.full(len(t), i, dtype=np.int64) for (i, _), t in zip(self._meshes, parts)])
        self._tri = (np.concatenate(parts) + origin).astype(np.float32)
        self._zlo, self._zhi = self._tri[:, :, 2].min(axis=1), self._tri[:, :, 2].max(axis=1)

    def _plane(self, k: int, ys: range, xs: range) -> np.ndarray:
        """The ids on plane k, in the window of rows ys and columns xs (both step 1)."""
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


def _three(value: object, name: str, positive: bool) -> tuple[float, float, float] | None:
    if value is None:
        return None
    if not (isinstance(value, (list, tuple)) and len(value) == 3 and all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < float("inf") and
            (v > 0 or not positive) for v in value)):
        raise ValueError(f"params.{name} {value!r} must be three {'positive ' if positive else ''}numbers [z, y, x]")
    return float(value[0]), float(value[1]), float(value[2])


def _structures(urls: list[str]) -> list[tuple[int, str]]:
    """(id, url) of each mesh, by id. The structure is the last part of <specimen>-<number>-<structure>.stl."""
    known = ", ".join(f"{i} {n}" for i, n in CLASSES.items())
    by_name = {n: i for i, n in CLASSES.items()}
    found: dict[int, str] = {}
    specimens = set()
    for url in urls:
        m = NAME.match(PurePosixPath(_name(url)).stem)
        word = m["structure"].lower().replace("_", "-") if m else ""
        word = SPELLED.get(word, word)
        if word not in by_name:
            raise ValueError(f"{url}: a mesh is named <specimen>-<number>-<structure>.stl and the structure "
                             f"decides its id; {_name(url)!r} names none of: {known}")
        i = by_name[word]
        if i in found:
            raise ValueError(f"{found[i]} and {url} are both the structure {word!r} (id {i}): one label holds "
                             "each structure once, the meshes of one specimen")
        found[i] = url
        specimens.add(m["specimen"])
    if len(specimens) > 1:
        raise ValueError(f"the .stl files are of {len(specimens)} specimens ({sorted(specimens)[:SHOWN]}): one "
                         "label is the structures of one specimen, e.g. the glob <its folder>/::*.stl")
    return sorted(found.items())


def open_array(src: Source, io: IO) -> Array:
    unknown = set(src.params) - {"mesh_axes", "mesh_origin", "voxel_size_nm"}
    if unknown:
        raise ValueError(f"unknown params {sorted(unknown)}; this snippet takes mesh_axes, mesh_origin and voxel_size_nm")
    origin = _three(src.params.get("mesh_origin"), "mesh_origin", positive=False)
    axes = src.params.get("mesh_axes")
    frame = None
    if axes is not None:
        if not (isinstance(axes, (list, tuple)) and len(axes) == 3 and all(isinstance(a, str) and a in AXES
                                                                             for a in axes)
                and sorted(AXES[a][0] for a in axes) == [0, 1, 2]):
            raise ValueError(f"params.mesh_axes {axes!r} must name each of the mesh coordinates x, y, z once, as "
                             'the one along the grid\'s z, y and x, with - before one that runs against it, e.g. '
                             '["z", "-x", "y"]')
        frame = [AXES[a] for a in axes]
    given = _three(src.params.get("voxel_size_nm"), "voxel_size_nm", positive=True)
    urls = sorted({u for url in src.urls for u in io.expand(url)}, key=_natural)
    kinds = {u: PurePosixPath(_name(u)).suffix.lower() for u in urls}
    stls = [u for u in urls if kinds[u] == ".stl"]
    tiffs = [u for u in urls if kinds[u] in (".tif", ".tiff")]
    other = [u for u in urls if u not in stls and u not in tiffs]
    if not stls or not tiffs or other:
        raise ValueError("urls must be the .stl meshes of one specimen (one file a structure) and the .tif slices "
                         f"of its grid, in any order, globs expanded; got {len(stls)} .stl, {len(tiffs)} .tif and "
                         f"{len(other)} other file(s) {other[:SHOWN]} from urls {list(src.urls)[:SHOWN]}")
    meshes = _structures(stls)
    shape, said, says = _grid(io, tiffs)
    if given is not None:
        voxel = dict(zip("zyx", given))
    elif set(said) == {"z", "y", "x"}:
        voxel = {a: said[a] for a in "zyx"}
    else:
        raise ValueError(f"{tiffs[0]}: the TIFF does not state a voxel size on y and x ({says}), and mesh "
                         "coordinates are millimetres. Set params.voxel_size_nm to [z, y, x] in nm")
    array = _Structures(io, shape, voxel, meshes, frame, origin, says)
    if frame is None or origin is None:
        array._load()           # raises, saying where the meshes lie and which mesh_axes and mesh_origin fit them
    return array
