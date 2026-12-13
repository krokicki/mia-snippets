"""Objects of an IMOD binary model (.mod) as a mask on the model's own image grid: planar contours filled or
outlined, the sections between drawn ones taken from the model's meshes, and contours that run through z drawn as
3D lines."""
import struct

import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

HEADER = 240                      # "IMODV1.2" + the 232-byte model structure; everything is big-endian
OBJ_OPEN, OBJ_SCATTERED = 1 << 3, 1 << 9          # OBJT flags
CONT_OPEN = 1 << 3                                # CONT flag: an open contour inside a closed object
MODEL_FLIPYZ = 1 << 16                            # model flag: y and z were swapped when the model was made
MESH_RES_SHIFT, MESH_RES_MASK = 20, 0xF           # MESH flag bits 20..23: 0 is the full-resolution mesh
# the index list of a MESH: a run of vertex indices after each command. -25: triangles of vertex indices (each
# vertex's normal is the next entry of the vertex list); -23: triangles of (normal, vertex) index pairs
MESH_END, MESH_ENDPOLY, MESH_POLYNORM, MESH_POLYNORM2 = -1, -22, -23, -25
DRAW = ("fill", "outline")
BETWEEN = ("mesh", "none")
Y_ORIGIN = ("top", "bottom")


def _model(b: bytes, url: str) -> tuple[tuple[int, int, int], list[dict]]:
    """(nx, ny, nz) of the model's image and its objects: name, flags, contours (points n x 3), meshes."""
    if len(b) < HEADER or b[:8] != b"IMODV1.2":
        raise ValueError(f"{url} is not an IMOD V1.2 binary model: it starts {b[:8]!r}")
    nx, ny, nz, _, flags = struct.unpack_from(">4iI", b, 136)
    if min(nx, ny, nz) < 1:
        raise ValueError(f"{url}: bad IMOD model header, image dims x, y, z = {nx, ny, nz}")
    if flags & MODEL_FLIPYZ:
        raise ValueError(f"{url}: the model has the flipped-y/z flag set; its contours are not on xy planes")
    objects: list[dict] = []
    p = HEADER
    while p + 4 <= len(b):
        cid = b[p:p + 4]
        p += 4
        if cid == b"IEOF":
            break
        if cid == b"OBJT":                                    # name[64] extra[64] contsize flags ... (176 bytes)
            (oflags,) = struct.unpack_from(">I", b, p + 132)
            objects.append({"name": b[p:p + 64].split(b"\0")[0].decode("latin-1"), "flags": oflags,
                            "contours": [], "meshes": []})
            p += 176
        elif cid == b"CONT":                                  # psize flags time surf, then psize * (x, y, z)
            psize, cflags = struct.unpack_from(">iI", b, p)
            p += 16
            if psize < 0 or p + 12 * psize > len(b) or not objects:
                raise ValueError(f"{url}: truncated IMOD model, a contour of {psize} points at byte {p - 20}")
            if psize:
                pts = np.frombuffer(b, ">f4", 3 * psize, p).reshape(psize, 3).astype(np.float64)
                objects[-1]["contours"].append((pts, cflags))
            p += 12 * psize
        elif cid == b"MESH":                                  # vsize lsize flag time surf, vertices, index list
            vsize, lsize, mflags = struct.unpack_from(">2iI", b, p)
            p += 16
            if min(vsize, lsize) < 0 or p + 12 * vsize + 4 * lsize > len(b) or not objects:
                raise ValueError(f"{url}: truncated IMOD model, a mesh of {vsize} vertices at byte {p - 20}")
            objects[-1]["meshes"].append((mflags >> MESH_RES_SHIFT & MESH_RES_MASK, p, vsize, lsize))
            p += 12 * vsize + 4 * lsize
        else:                                                 # every other chunk: id, byte count, data
            (size,) = struct.unpack_from(">i", b, p)
            if size < 0:
                raise ValueError(f"{url}: bad IMOD chunk {cid!r} at byte {p - 4}")
            p += 4 + size
    for o in objects:
        z = [np.floor(c[:, 2] + 0.5).astype(np.int64) for c, _ in o["contours"]]   # IMOD's rounding to a section
        o["kind"] = "scattered points" if o["flags"] & OBJ_SCATTERED else "open" if o["flags"] & OBJ_OPEN else "closed"
        o["planar"] = all(s.min() == s.max() for s in z)
        o["sections"] = sorted({int(v) for s in z for v in np.unique(s)})
    return (nx, ny, nz), objects


def _offered(objects: list[dict]) -> str:
    rows = []
    for k, o in enumerate(objects, 1):
        s = o["sections"]
        where = ("no points" if not s else f"on {len(s)} sections of z {s[0]}..{s[-1]}" if o["planar"] else
                 f"running through z {s[0]}..{s[-1]} (3D lines)")
        rows.append(f"{k}: {o['name']!r} {o['kind']}, {len(o['contours'])} contours {where}, "
                    f"{'with' if o['meshes'] else 'no'} mesh")
    return "; ".join(rows[:100])


def _triangles(b: bytes, mesh: tuple[int, int, int, int], what: str) -> np.ndarray:
    """One MESH chunk as triangles (n, 3, 3): the x, y, z of each corner."""
    _, p, vsize, lsize = mesh
    verts = np.frombuffer(b, ">f4", 3 * vsize, p).reshape(vsize, 3).astype(np.float64)
    index = np.frombuffer(b, ">i4", lsize, p + 12 * vsize).astype(np.int64)
    cuts = np.flatnonzero(index < 0)
    if len(index) and (not len(cuts) or cuts[0] != 0):
        raise ValueError(f"{what}: its mesh's index list starts with no command")
    found = []
    for s, e in zip(cuts.tolist(), cuts[1:].tolist() + [len(index)]):
        cmd, run = int(index[s]), index[s + 1:e]
        if cmd == MESH_END:
            break
        if cmd == MESH_POLYNORM2 and len(run) % 3 == 0:
            found.append(run.reshape(-1, 3))
        elif cmd == MESH_POLYNORM and len(run) % 6 == 0:
            found.append(run[1::2].reshape(-1, 3))
        elif cmd != MESH_ENDPOLY or len(run):
            raise ValueError(f"{what}: its mesh has index command {cmd} followed by {len(run)} indices; only "
                             f"triangle lists (-25, -23) are read. between: none leaves the mesh out")
    tri = np.concatenate(found) if found else np.empty((0, 3), np.int64)
    if tri.size and tri.max() >= vsize:
        raise ValueError(f"{what}: its mesh indexes vertex {tri.max()} of {vsize}")
    return verts[tri]


def _cut(tri: np.ndarray, k: int) -> tuple[np.ndarray, np.ndarray]:
    """The segments (ends a and b, as x and y) in which the plane z = k cuts the triangles. A corner that lies on
    the plane counts as above it, so that a surface through contour points cuts into closed lines there too."""
    up = tri[:, :, 2] >= k
    n = np.arange(len(tri))
    lone = np.where(up.sum(axis=1) == 1, up.argmax(axis=1), up.argmin(axis=1))     # the corner alone on its side
    c, ends = tri[n, lone], []
    for step in (1, 2):
        o = tri[n, (lone + step) % 3]
        ends.append(c[:, :2] + ((k - c[:, 2]) / (o[:, 2] - c[:, 2]))[:, None] * (o[:, :2] - c[:, :2]))
    return ends[0], ends[1]


def _inside(a: np.ndarray, b: np.ndarray, lo: int, hi: int, nx: int, what: str) -> np.ndarray:
    """Even-odd fill of rows lo..hi by the edges a -> b: a pixel is 1 when its centre is inside an odd number of
    the closed lines they form."""
    r0 = np.clip(np.ceil(np.minimum(a[:, 1], b[:, 1]) - 0.5), lo, hi).astype(np.int64)
    r1 = np.clip(np.ceil(np.maximum(a[:, 1], b[:, 1]) - 0.5), lo, hi).astype(np.int64)
    n = r1 - r0                                                # the pixel-centre rows each edge crosses
    e = np.repeat(np.arange(len(a)), n)
    rows = np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n) + r0[e]
    xc = a[e, 0] + (rows + 0.5 - a[e, 1]) * (b[e, 0] - a[e, 0]) / (b[e, 1] - a[e, 1])
    first = np.clip(np.ceil(xc - 0.5), 0, nx).astype(np.int64)             # first pixel centre right of the edge
    count = np.bincount((rows - lo) * (nx + 1) + first, minlength=(hi - lo) * (nx + 1)).reshape(hi - lo, nx + 1)
    odd = np.flatnonzero(count.sum(axis=1) & 1)
    if len(odd):
        raise ValueError(f"{what}: its lines are not closed on row {lo + int(odd[0])}, so they have no inside "
                         f"there; draw: outline draws the lines")
    return (np.cumsum(count, axis=1)[:, :nx] & 1).astype(np.uint8)


def _samples(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """The cells that the segments a -> b pass through, each sampled every half cell of its longest extent."""
    d = b - a
    n = np.ceil(np.abs(d).max(axis=1) * 2).astype(np.int64) + 1            # samples per segment, ends included
    seg = np.repeat(np.arange(len(a)), n)
    t = (np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)) / np.repeat(np.maximum(n - 1, 1), n)
    return np.floor(a[seg] + d[seg] * t[:, None]).astype(np.int64)


class _Object:
    """One object of the model, drawn plane by plane."""

    def __init__(self, b: bytes, obj: dict, what: str, shape: tuple[int, int, int], draw: str, between: str,
                 y_origin: str) -> None:
        self._what, self._shape, self._draw = what, shape, draw
        nz, ny, nx = shape
        # the model's x, y, z -> column, row, section. Pixel i spans [i, i + 1) in x and y, and a point drawn on
        # section k has z = k. IMOD counts y up from the image's first stored row (MRC) or its last (TIFF, which
        # 3dmod flips at load): y_origin says which the raw's reader calls row 0
        flip = y_origin == "bottom"

        def place(p: np.ndarray) -> np.ndarray:
            return np.column_stack([p[:, 0], ny - p[:, 1] if flip else p[:, 1], p[:, 2]])

        closed_obj = obj["kind"] == "closed"
        contours = [(place(p), closed_obj and not cflags & CONT_OPEN and len(p) > 2) for p, cflags in obj["contours"]]
        self._edges: dict[int, tuple[np.ndarray, np.ndarray]] = {}       # fill: section -> its contours' edges
        self._starts = np.zeros(nz + 1, np.int64)                        # outline: the lines' voxels, by section
        self._voxels = (np.empty(0, np.int64), np.empty(0, np.int64))
        if draw == "fill":
            by_z: dict[int, list[np.ndarray]] = {}
            for p, _ in contours:
                by_z.setdefault(int(np.floor(p[0, 2] + 0.5)), []).append(p[:, :2])
            for z, polys in by_z.items():
                polys = [q for q in polys if len(q) >= 3]
                if polys:
                    self._edges[z] = (np.concatenate(polys), np.concatenate([np.roll(q, -1, axis=0) for q in polys]))
        else:
            found = []
            for p, closed in contours:
                q = p + (0.0, 0.0, 0.5)
                a, c = (q, np.roll(q, -1, axis=0)) if closed or len(q) == 1 else (q[:-1], q[1:])
                v = np.unique(_samples(a, c), axis=0)
                found.append(v[(v >= 0).all(axis=1) & (v[:, 0] < nx) & (v[:, 1] < ny) & (v[:, 2] < nz)])
            v = np.concatenate(found) if found else np.empty((0, 3), np.int64)
            v = v[np.argsort(v[:, 2], kind="stable")]
            self._starts, self._voxels = np.searchsorted(v[:, 2], np.arange(nz + 1)), (v[:, 1], v[:, 0])
        # the surfaces between drawn sections: the object's meshes of the finest resolution it has. An object
        # whose contours run through z is its lines; its mesh (a tube round each line) is not drawn
        self._tri = np.empty((0, 3, 3))
        if between == "mesh" and obj["planar"]:
            finest = min(m[0] for m in obj["meshes"])
            self._tri = np.concatenate([_triangles(b, m, what) for m in obj["meshes"] if m[0] == finest])
            if flip:
                self._tri[:, :, 1] = ny - self._tri[:, :, 1]
        self._zlo, self._zhi = self._tri[:, :, 2].min(axis=1), self._tri[:, :, 2].max(axis=1)

    def plane(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi of section k, all columns."""
        nx = self._shape[2]
        a, b = _cut(self._tri[(self._zlo < k) & (self._zhi >= k)], k)
        if self._draw == "fill":
            out = _inside(a, b, lo, hi, nx, f"{self._what}, the mesh on section {k}")
            if k in self._edges:
                out |= _inside(*self._edges[k], lo, hi, nx, f"{self._what}, the contours of section {k}")
            return out
        out = np.zeros((hi - lo, nx), np.uint8)
        s = slice(int(self._starts[k]), int(self._starts[k + 1]))
        vy, vx = self._voxels[0][s], self._voxels[1][s]
        if len(a):
            v = _samples(a, b)
            vy, vx = np.concatenate([vy, v[:, 1]]), np.concatenate([vx, v[:, 0]])
        keep = (vy >= lo) & (vy < hi) & (vx >= 0) & (vx < nx)
        out[vy[keep] - lo, vx[keep]] = 1
        return out


class _Mask:
    """1 where any of the chosen objects is drawn."""
    axes: str = "zyx"
    access: str = "file"          # the model is read whole at open (some MB); a read costs no bytes
    dtype: np.dtype = np.dtype("uint8")
    voxel_size_nm: dict[str, float] | None = None   # pixsize and zscale of a model are display settings, see README

    def __init__(self, b: bytes, shape: tuple[int, int, int], chosen: list[tuple[int, dict]], url: str,
                 draw: str, between: str, y_origin: str) -> None:
        self.shape: tuple[int, ...] = shape
        self.object_names: list[str] = [o["name"] for _, o in chosen]
        # sections that carry a contour, per chosen object number: what was drawn by hand or by IMOD's interpolator
        self.drawn_sections: dict[int, list[int]] = {n: o["sections"] for n, o in chosen}
        self._args = (b, chosen, url, draw, between, y_origin)
        self._objects: list[_Object] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        nz, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        if not isinstance(z, int):
            planes = [self.read({"z": k, "y": y, "x": x}) for k in range(nz)[z]]
            return np.stack(planes) if planes else np.empty((0, ny, nx), self.dtype)[:, y, x]
        k, rows = range(nz)[z], range(ny)[y]
        if isinstance(rows, int):
            return self.read({"z": k, "y": slice(rows, rows + 1), "x": x})[0]
        if not rows:
            return np.empty((0, nx), self.dtype)[:, x]
        if self._objects is None:
            b, chosen, url, draw, between, y_origin = self._args
            self._objects = [_Object(b, o, f"{url} object {n} {o['name']!r}", self.shape, draw, between, y_origin)
                             for n, o in chosen]
            self._args = ()
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        block = self._objects[0].plane(k, lo, hi)
        for o in self._objects[1:]:
            block |= o.plane(k, lo, hi)
        return block[np.asarray(rows) - lo][:, x]


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"imod-model-mesh-lines-krokicki-242 reads one IMOD model, got {len(src.urls)} urls; "
                         f"several objects of one model are named in params.objects")
    url, params = src.urls[0], src.params
    draw, between, y_origin = params.get("draw", "fill"), params.get("between", "mesh"), params.get("y_origin", "top")
    if draw not in DRAW or between not in BETWEEN or y_origin not in Y_ORIGIN:
        raise ValueError(f"param draw must be one of {DRAW}, between one of {BETWEEN} and y_origin one of "
                         f"{Y_ORIGIN}; got {draw!r}, {between!r}, {y_origin!r}")
    with io.open(url) as fh:
        b = fh.read()
    (nx, ny, nz), objects = _model(b, url)
    offered = f"the model's image is x, y, z = {nx, ny, nz} and it holds: {_offered(objects)}"
    wanted = params.get("objects")
    numbers = [wanted] if isinstance(wanted, int) else [int(v) for v in str(wanted).split(",") if v.strip().isdigit()]
    if (wanted is None or isinstance(wanted, bool) or len(numbers) != len(str(wanted).split(","))
            or len(set(numbers)) != len(numbers) or not all(1 <= n <= len(objects) for n in numbers)):
        raise ValueError(f"param objects must be the 1-based numbers of objects of {url}, comma-separated and each "
                         f"once ('3' or '13,14,15,16'), got {wanted!r}; {offered}")
    chosen = [(n, objects[n - 1]) for n in numbers]
    for n, o in chosen:
        what = f"{url} object {n} {o['name']!r}"
        if o["kind"] == "scattered points" or not o["contours"]:
            raise ValueError(f"{what} is {o['kind']} with {len(o['contours'])} contours: nothing to draw; {offered}")
        if draw == "fill" and (o["kind"] != "closed" or not o["planar"]
                               or any(cflags & CONT_OPEN for _, cflags in o["contours"])):
            raise ValueError(f"{what} has open contours or contours that run through z, which have no inside to "
                             f"fill; draw: outline draws them as lines; {offered}")
        if between == "mesh" and o["planar"] and not o["meshes"]:
            raise ValueError(f"{what} has no mesh to take the sections between its drawn ones from; between: none "
                             f"draws the {len(o['sections'])} sections that carry a contour and leaves every other "
                             f"section 0, which then means 'not drawn', not background; {offered}")
    return _Mask(b, (nz, ny, nx), chosen, url, draw, between, y_origin)
