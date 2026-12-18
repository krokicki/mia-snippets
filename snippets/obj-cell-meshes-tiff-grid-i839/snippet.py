"""A label only: segmented cells kept as closed triangle surfaces, one Wavefront OBJ file per cell, filled as
`zyx` instance ids on the grid of the TIFF stack they were segmented in.

`urls`, told apart by what they hold, in any order, globs allowed:

    exactly one TIFF        the stack the label pairs with; read for its z, y, x sizes (and an ImageJ calibration,
                            where it has one): no pixel of it
    one or more .obj        text, `v x y z` and `f a b c` lines; each file is one cell and one id: the files sorted
                            by name are ids 1, 2, ...
    at most one table       a CSV with the columns `testcase` and `scaling_ZYX` (the deposit's
                            images/resolution.csv): the row named as the TIFF gives its voxel size, z;y;x in
                            micron per pixel

Mesh coordinates are micrometres from the corner of the first voxel, x the column, y the row, z the page:

    column, row, page (continuous) = (x, y, z) * 1000 / voxel size in nm (x, y, z)

and voxel (page k, row j, column i) holds the id of the cell whose surface encloses its centre
(i + 0.5, j + 0.5, k + 0.5), 0 where no cell does.

`open_array` reads the TIFF's first page directory, the table and every OBJ; `read` fills the planes and the
window it is asked for.
"""
import csv
import re
from pathlib import PurePosixPath

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")    # TIFF and BigTIFF, little and big endian
TIFF_AXIS = {"T": "t", "Z": "z", "Q": "z", "I": "z", "C": "c", "Y": "y", "X": "x"}     # tifffile letter -> tczyx
UNIT_NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3, "micron": 1e3,
           "micrometer": 1e3, "mm": 1e6}
MESH_UNIT_NM = 1000.0           # a `v` line is in micrometres
TEXT_MAX = 256 << 20            # a mesh of these deposits is 80 kB of text, the table 30 kB
SHOWN = 40                      # entries listed in an error at most
PASSED = {"vn", "vt", "vp", "g", "o", "s", "usemtl", "mtllib"}    # OBJ statements that are no geometry
NAME = re.compile(r"^(?P<embryo>.+?)_(?P<cell>[^_]+)_(?P<t>\d+)$")      # <embryo>_<cell>_<timestep>
Index = int | slice


def _stem(url: str) -> str:
    """A url's file name without its folder and its extension."""
    return PurePosixPath(url.split("::")[-1].split("?")[0]).stem


def _read(io: IO, url: str) -> tuple[object, bytes]:
    """A file as tifffile can read it (a range-backed file, or the path of the staged file), and its first bytes."""
    try:
        f = io.open(url)
        return f, f.read(4)
    except NeedsFetch:          # a deflated zip member, a server without Range: stage the whole file
        path = io.fetch(url)
        with open(path, "rb") as f:
            return path, f.read(4)


def _text(source: object, url: str) -> str:
    if hasattr(source, "seek"):
        source.seek(0)
        data = source.read(TEXT_MAX + 1)
    else:
        with open(source, "rb") as f:
            data = f.read(TEXT_MAX + 1)
    if len(data) > TEXT_MAX:
        raise ValueError(f"{url}: over {TEXT_MAX} bytes; not a mesh or a table this snippet holds in memory")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: neither a TIFF nor UTF-8 text (first bytes {data[:8]!r}); urls are one TIFF "
                         "stack, the .obj meshes of its cells and at most one resolution table") from None


def _obj(text: str, url: str) -> np.ndarray:
    """The triangles of one OBJ file as (m, 3 corners, xyz), in the file's units. Refuses an open surface."""
    verts: list[tuple[float, float, float]] = []
    tri: list[tuple[int, int, int]] = []
    for n, line in enumerate(text.splitlines(), 1):
        words = line.split("#", 1)[0].split()
        if not words:
            continue
        kind = words[0]
        if kind == "v":
            try:
                x, y, z = (float(w) for w in words[1:4])
            except ValueError:
                raise ValueError(f"{url}, line {n}: a vertex needs three numbers, got {line.strip()[:80]!r}") from None
            verts.append((x, y, z))
        elif kind == "f":
            try:
                given = [int(w.split("/")[0]) for w in words[1:]]       # a, a/t, a/t/n and a//n are read for a
            except ValueError:
                raise ValueError(f"{url}, line {n}: a face of vertex numbers, got {line.strip()[:80]!r}") from None
            corner = [c - 1 if c > 0 else len(verts) + c for c in given]        # counted from 1, or back from the end
            if len(corner) < 3 or 0 in given or min(corner) < 0 or max(corner) >= len(verts):
                raise ValueError(f"{url}, line {n}: face {line.strip()[:80]!r} needs three or more of the "
                                 f"{len(verts)} vertices given so far")
            tri.extend((corner[0], corner[k], corner[k + 1]) for k in range(1, len(corner) - 1))
        elif kind not in PASSED:
            raise ValueError(f"{url}, line {n}: statement {kind!r} is not read (v, f; passed over: "
                             f"{', '.join(sorted(PASSED))}); not a triangle surface this snippet fills")
    if not verts or not tri:
        raise ValueError(f"{url}: {len(verts)} `v` lines and {len(tri)} triangles from `f` lines: not a surface. "
                         "A resolution table has the columns testcase and scaling_ZYX in its first line")
    v = np.array(verts, dtype=np.float64)
    if not np.isfinite(v).all():
        raise ValueError(f"{url}: a vertex coordinate is not a finite number")
    t = np.array(tri, dtype=np.int64)
    edges = np.sort(np.concatenate([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]]), axis=1)
    edges = edges[edges[:, 0] != edges[:, 1]]
    _, uses = np.unique(edges, axis=0, return_counts=True)
    if (uses % 2).any():
        raise ValueError(f"{url}: {len(t)} triangles, {int((uses % 2).sum())} of whose {len(uses)} edges belong to "
                         "an odd number of triangles: the surface is not closed and encloses no volume to fill")
    return v[t]


def _table(text: str, url: str, tiff: str) -> dict[str, float] | None:
    """The voxel size in nm that a resolution table gives the TIFF, or None when `text` is not such a table."""
    rows = list(csv.reader(text.splitlines()))
    head = [h.strip() for h in rows[0]] if rows else []
    if "testcase" not in head or "scaling_ZYX" not in head:
        return None
    name, scale = head.index("testcase"), head.index("scaling_ZYX")
    known = {r[name].strip(): r[scale] for r in rows[1:] if len(r) > max(name, scale)}
    want = _stem(tiff)
    if want not in known:
        raise ValueError(f"{url}: no row with testcase {want!r} (the name of the TIFF {tiff}); the table has "
                         f"{len(known)} rows: {', '.join(sorted(known)[:SHOWN])}{', ...' if len(known) > SHOWN else ''}"
                         ". Bind a TIFF the table names, or set params.voxel_size_nm")
    try:
        z, y, x = (float(v) * 1000.0 for v in known[want].split(";"))
        if not (0 < min(z, y, x) and max(z, y, x) < float("inf")):
            raise ValueError
    except ValueError:
        raise ValueError(f"{url}: scaling_ZYX of testcase {want!r} is {known[want]!r}, not three positive numbers "
                         "z;y;x in micron per pixel") from None
    return {"z": z, "y": y, "x": x}


def _grid(source: object, url: str) -> tuple[tuple[int, int, int], dict[str, float], str]:
    """(pages, rows, columns) of a TIFF stack, the voxel size in nm it states (may lack axes), and that in words."""
    if hasattr(source, "seek"):
        source.seek(0)
    with tifffile.TiffFile(source) as tif:
        s = tif.series[0]
        sizes: dict[str, int] = {}
        for letter, n in zip(s.axes, s.shape):
            a = TIFF_AXIS.get(letter)
            if a in sizes or (a is None and n > 1):
                raise ValueError(f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)} are not a grey stack with one "
                                 "z, y and x axis (time and channel axes are passed over)")
            if a is not None:
                sizes[a] = int(n)
        if not {"z", "y", "x"} <= set(sizes):
            raise ValueError(f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)} have no z axis: meshes are filled "
                             "on a zyx stack")
        said: dict[str, float] = {}
        meta = tif.imagej_metadata or {}
        if tif.is_imagej and meta.get("unit") in UNIT_NM:
            scale, tags = UNIT_NM[meta["unit"]], tif.pages[0].tags
            for a, tag in (("y", "YResolution"), ("x", "XResolution")):
                num, den = tags[tag].value if tag in tags else (0, 0)
                if num and den:
                    said[a] = den / num * scale
            if meta.get("spacing"):
                said["z"] = float(meta["spacing"]) * scale
        says = (f"ImageJ unit {meta.get('unit')!r}, spacing {meta.get('spacing')!r}, "
                f"{ {a: round(v, 3) for a, v in said.items()} } nm") if tif.is_imagej else "no ImageJ metadata"
    return (sizes["z"], sizes["y"], sizes["x"]), said, says


class _Cells:
    axes = "zyx"
    access = "plane"            # everything is read at open: a plane costs no bytes

    def __init__(self, shape: tuple[int, int, int], voxel: dict[str, float], meshes: list[tuple[str, np.ndarray]]):
        self.shape, self.voxel_size_nm = shape, voxel
        self.dtype = np.dtype(np.uint16 if len(meshes) <= 65535 else np.uint32)
        self.cells = [_stem(url) for url, _ in meshes]         # cells[i] is the file of id i + 1
        # continuous voxel coordinates: voxel i covers [i, i + 1) and its centre is i + 0.5
        per = MESH_UNIT_NM / np.array([voxel["x"], voxel["y"], voxel["z"]])
        self._tri = np.concatenate([t for _, t in meshes]) * per                # (m, 3 corners, xyz)
        self._ids = np.concatenate([np.full(len(t), i + 1, dtype=np.int64) for i, (_, t) in enumerate(meshes)])
        lo, hi = self._tri.min(axis=(0, 1)), self._tri.max(axis=(0, 1))
        size = np.array(shape[::-1], dtype=float)
        inside = np.clip(np.minimum(hi, size) - np.maximum(lo, 0), 0, None)
        if (inside < 0.5 * (hi - lo)).any():        # meshes mostly outside are in other units or of another image
            raise ValueError(
                f"the {len(meshes)} meshes ({meshes[0][0]}, ...) span x {lo[0]:.1f}..{hi[0]:.1f}, y {lo[1]:.1f}.."
                f"{hi[1]:.1f}, z {lo[2]:.1f}..{hi[2]:.1f} voxels (coordinates in micrometres x 1000 / voxel size "
                f"{voxel} nm) and the grid is x 0..{shape[2]}, y 0..{shape[1]}, z 0..{shape[0]}: less than half "
                "of them is on the grid on some axis, so this is not the image the cells were segmented in, or the "
                "voxel size is wrong")
        self._zlo, self._zhi = self._tri[:, :, 2].min(axis=1), self._tri[:, :, 2].max(axis=1)

    def _plane(self, k: int, ys: range, xs: range) -> np.ndarray:
        """The ids on plane k, in the window of rows ys and columns xs (both step 1)."""
        out = np.zeros((len(ys), len(xs)), dtype=self.dtype)
        zc = k + 0.5
        cut = np.flatnonzero((self._zlo < zc) & (self._zhi >= zc))
        if not len(cut) or not out.size:
            return out
        t, ids = self._tri[cut], self._ids[cut]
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
        p, q = ends                                                 # the outlines' segments, as (x, y)
        swap = p[:, 1] > q[:, 1]
        lo, hi = np.where(swap[:, None], q, p), np.where(swap[:, None], p, q)
        # a segment crosses the centre line of row j (y = j + 0.5) when lo.y < j + 0.5 <= hi.y
        first = np.maximum(np.floor(lo[:, 1] - 0.5).astype(np.int64) + 1, ys.start)
        last = np.minimum(np.floor(hi[:, 1] - 0.5).astype(np.int64), ys.stop - 1)
        n = np.clip(last - first + 1, 0, None)
        seg = np.repeat(np.arange(len(n)), n)
        if not len(seg):
            return out
        j = first[seg] + (np.arange(len(seg)) - np.repeat(np.cumsum(n) - n, n))
        f = (j + 0.5 - lo[seg, 1]) / (hi[seg, 1] - lo[seg, 1])
        x = lo[seg, 0] + f * (hi[seg, 0] - lo[seg, 0])
        # the first column whose centre is at or right of the crossing, within the window (len(xs): none)
        i = np.clip(np.ceil(x - 0.5), xs.start, xs.stop).astype(np.int64) - xs.start
        owner = ids[seg]
        width = len(xs) + 1
        for value in np.unique(owner)[::-1]:            # falling, so that the lower id keeps a shared voxel
            mine = owner == value
            jj, ii = j[mine] - ys.start, i[mine]
            j0, j1, i0 = jj.min(), jj.max() + 1, ii.min()
            if i0 >= len(xs):
                continue
            w = width - i0
            flips = np.bincount((jj - j0) * w + (ii - i0), minlength=(j1 - j0) * w).reshape(j1 - j0, w)
            inside = (np.cumsum(flips, axis=1)[:, :-1] % 2).astype(bool)        # crossings to the left: odd
            out[j0:j1, i0:][inside] = value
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
            pick = np.ix_([y - y0 for y in ys], [x - x0 for x in xs])
            for n, k in enumerate(zs):
                out[n] = self._plane(k, range(y0, y1), range(x0, x1))[pick]
        return out[tuple(slice(None) if isinstance(r, slice) else 0 for r in idx)]


def _same_frame(tiff: str, meshes: list[str]) -> None:
    """Files named <embryo>_<cell>_<timestep>.obj and <embryo>_<timestep>.tif must be of one embryo and timestep."""
    parts = [NAME.match(_stem(u)) for u in meshes]
    if not all(parts):
        return                  # other names say nothing about the frame
    frames = sorted({(m["embryo"], m["t"]) for m in parts})
    if len(frames) > 1:
        raise ValueError(f"the {len(meshes)} .obj files are of {len(frames)} embryos and timesteps "
                         f"({', '.join(f'{e}_*_{t}' for e, t in frames[:SHOWN])}): one label is the cells of one "
                         "embryo at one timestep, e.g. the glob <folder>/<embryo>_*_<timestep>.obj")
    (embryo, t), stem = frames[0], _stem(tiff)
    if stem.startswith(embryo + "_") and stem != f"{embryo}_{t}":
        raise ValueError(f"the meshes are {embryo}_*_{t}.obj and the TIFF is {stem}: another timestep of the same "
                         f"embryo. The cells of timestep {t} were segmented in {embryo}_{t}.tif")
    names = [m["cell"] for m in parts]
    if len(set(names)) < len(names):
        raise ValueError(f"cell names occur twice among the .obj files: {sorted(names)[:SHOWN]}")


def open_array(src: Source, io: IO) -> Array:
    unknown = set(src.params) - {"voxel_size_nm"}
    if unknown:
        raise ValueError(f"unknown params {sorted(unknown)}; this snippet takes voxel_size_nm")
    given = src.params.get("voxel_size_nm")
    if given is not None and not (isinstance(given, (list, tuple)) and len(given) == 3 and all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < float("inf") for v in given)):
        raise ValueError(f"params.voxel_size_nm {given!r} must be three positive numbers [z, y, x] in nm")
    urls = sorted({u for url in src.urls for u in io.expand(url)})
    tiffs, texts = [], []
    for url in urls:
        source, head = _read(io, url)
        if head in TIFF_MAGIC:
            tiffs.append((url, source))
        else:
            texts.append((url, source))
    if len(tiffs) != 1 or not texts:
        raise ValueError("urls must be exactly one TIFF stack (the grid), the .obj meshes of its cells (one file a "
                         "cell; globs are expanded) and at most one resolution table, in any order; got "
                         f"{len(tiffs)} TIFF(s) {[u for u, _ in tiffs][:SHOWN]} and {len(texts)} other file(s) "
                         f"{[u for u, _ in texts][:SHOWN]} from urls {list(src.urls)[:SHOWN]}")
    tiff = tiffs[0][0]
    shape, said, says = _grid(tiffs[0][1], tiff)
    meshes, tables = [], []
    for url, source in texts:
        text = _text(source, url)
        table = _table(text, url, tiff)
        if table is not None:
            tables.append((url, table))
        else:
            meshes.append((url, _obj(text, url)))
    if not meshes or len(tables) > 1:
        raise ValueError(f"urls hold {len(meshes)} .obj mesh(es) and {len(tables)} resolution table(s) "
                         f"({[u for u, _ in tables][:SHOWN]}); one or more meshes and at most one table are read")
    _same_frame(tiff, [u for u, _ in meshes])
    if given is not None:
        voxel = dict(zip("zyx", (float(v) for v in given)))
    elif tables:
        voxel = tables[0][1]
    elif set(said) == {"z", "y", "x"}:
        voxel = said
    else:
        raise ValueError(f"{tiff}: the TIFF does not state its voxel size on z, y and x ({says}), and mesh "
                         "coordinates are micrometres. Add the deposit's resolution table to urls (a CSV with the "
                         "columns testcase and scaling_ZYX, e.g. <zip>::images/resolution.csv: its row named "
                         f"{_stem(tiff)!r} is used), or set params.voxel_size_nm to [z, y, x] in nm")
    return _Cells(shape, voxel, meshes)
