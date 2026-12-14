"""Objects of IMOD binary models (.mod) as one mask on the models' image grid, with the binding saying which row
of the raw the models' y counts from: planar contours filled or outlined, the sections between drawn ones taken
from the models' meshes, contours that run through z drawn as 3D lines. Objects are chosen by number, by a range
of numbers or by a pattern of their names.

Supersedes imod-model-mask-krokicki-455 and draws every binding of it as it does. It adds `between: mesh-if-any`
for a class whose objects are only partly meshed (EMPIAR-13387: the membrane of one cell has a mesh, that of the
next has contours on every fifth section and none): each object's mesh where it has one, the drawn sections of
an object without. The opened array says which objects are which (`sparse`) and which have contours on sections
the image does not hold (`outside`)."""
import fnmatch
import re
import struct

import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "imod-model-mask-krokicki-467"
HEADER = 240                      # "IMODV1.2" + the 232-byte model structure; everything is big-endian
OBJ_OPEN, OBJ_SCATTERED = 1 << 3, 1 << 9          # OBJT flags
CONT_OPEN = 1 << 3                                # CONT flag: an open contour inside a closed object
MODEL_FLIPYZ = 1 << 16                            # model flag: y and z were swapped when the model was made
MESH_RES_SHIFT, MESH_RES_MASK = 20, 0xF           # MESH flag bits 20..23: 0 is the full-resolution mesh
# the index list of a MESH: a run of vertex indices after each command. -25: triangles of vertex indices (each
# vertex's normal is the next entry of the vertex list); -23: triangles of (normal, vertex) index pairs
MESH_END, MESH_ENDPOLY, MESH_POLYNORM, MESH_POLYNORM2 = -1, -22, -23, -25
DRAW = ("fill", "outline")
BETWEEN = ("mesh", "none", "mesh-if-any")
Y_ORIGIN = ("top", "bottom")
ROWS = 80                                         # rows of the list of objects in an error, per model
Y_ORIGIN_HELP = (
    "param y_origin is always needed: it says which row of the raw, as its reader returns it, the model's y "
    "counts from, and the raw's format decides it. 'top': row = y, for a raw that is an MRC file read in its "
    "stored row order (mrc-http-3 and the other MRC readers): IMOD's y starts at the first stored row of an MRC "
    "file. 'bottom': row = ny - y, for a raw whose rows are stored top-down (a TIFF, PNG or JPEG stack), which "
    "3dmod turns over when it loads it. The wrong one gives a mask of the right shape that is mirrored in y")


def _model(b: bytes, url: str) -> tuple[tuple[int, int, int], list[dict]]:
    """(nx, ny, nz) of the model's image and its objects: name, flags, contours (points n x 3), meshes."""
    if len(b) < HEADER or b[:8] != b"IMODV1.2":
        raise ValueError(f"{url} is not an IMOD V1.2 binary model: it starts {b[:8]!r}")
    nx, ny, nz, _, flags = struct.unpack_from(">4iI", b, 136)
    if min(nx, ny, nz) < 1:
        raise ValueError(f"{url}: bad IMOD model header, image dims x, y, z = {nx, ny, nz}")
    if flags & MODEL_FLIPYZ:
        raise ValueError(f"{url}: the model has the flipped-y/z flag set; its contours are not on xy planes "
                         f"(imod-model-mrc-grid-krokicki-272 draws such a model on its MRC tomogram)")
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
        # sections inside the object's z range that carry no contour: only a mesh can say what is there
        o["gaps"] = bool(o["sections"]) and o["sections"][-1] - o["sections"][0] + 1 - len(o["sections"])
    return (nx, ny, nz), objects


def _offered(objects: list[dict]) -> str:
    """The model's objects for an error. A run of objects that differ in the digits of their names only (one
    object per vesicle) is one row."""
    rows, k = [], 0
    while k < len(objects):
        o, e = objects[k], k + 1
        like = (re.sub(r"\d+", "#", o["name"]), o["kind"], o["planar"], bool(o["meshes"]), bool(o["sections"]))
        while e < len(objects) and like == (re.sub(r"\d+", "#", objects[e]["name"]), objects[e]["kind"],
                                           objects[e]["planar"], bool(objects[e]["meshes"]),
                                           bool(objects[e]["sections"])):
            e += 1
        s = sorted({v for q in objects[k:e] for v in q["sections"]})
        where = ("no contours" if not s else f"on sections of z {s[0]}..{s[-1]}" if o["planar"] else
                 f"running through z {s[0]}..{s[-1]} (3D lines)")
        mesh = "with" if o["meshes"] else "no"
        if e - k > 1:
            rows.append(f"{k + 1}-{e}: {e - k} objects {o['name']!r} .. {objects[e - 1]['name']!r} {o['kind']}, "
                        f"{where}, {mesh} mesh")
        else:
            count = f"{len(o['contours'])} contours " if s else ""
            rows.append(f"{k + 1}: {o['name']!r} {o['kind']}, {count}{where}, {mesh} mesh")
        k = e
    more = [f"... ({len(rows) - ROWS} more rows)"] if len(rows) > ROWS else []
    return "; ".join(rows[:ROWS] + more)


def _select(spec: str, objects: list[dict]) -> list[int] | str:
    """The 1-based numbers a list of numbers, ranges and name patterns stands for, or the item that fits none."""
    found: set[int] = set()
    for item in (v.strip() for v in spec.split(",")):
        span = re.fullmatch(r"(\d+)(?:\s*-\s*(\d+))?", item)
        if span:
            numbers = list(range(int(span[1]), int(span[2] or span[1]) + 1))
        else:
            numbers = [n for n, o in enumerate(objects, 1) if fnmatch.fnmatchcase(o["name"], item)]
        if not item or not numbers or numbers[0] < 1 or numbers[-1] > len(objects):
            return item
        found.update(numbers)
    return sorted(found)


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
    """One object of a model, drawn plane by plane."""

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
        if between != "none" and obj["planar"] and obj["meshes"]:
            finest = min(m[0] for m in obj["meshes"])
            self._tri = np.concatenate([_triangles(b, m, what) for m in obj["meshes"] if m[0] == finest])
            if flip:
                self._tri[:, :, 1] = ny - self._tri[:, :, 1]
        self._zlo, self._zhi = self._tri[:, :, 2].min(axis=1), self._tri[:, :, 2].max(axis=1)
        # the box the object lies in, so that a read elsewhere skips it (a model can hold hundreds of vesicles)
        pts = np.concatenate([p for p, _ in contours] + [self._tri.reshape(-1, 3)])
        self._box = (int(np.floor(pts[:, 2].min() - 0.5)), int(np.ceil(pts[:, 2].max() + 0.5)),
                     int(np.floor(pts[:, 1].min())) - 1, int(np.ceil(pts[:, 1].max())) + 1)

    def near(self, k: int, lo: int, hi: int) -> bool:
        """Whether rows lo..hi of section k can hold a voxel of the object."""
        z0, z1, y0, y1 = self._box
        return z0 <= k <= z1 and lo <= y1 and hi > y0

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
    """1 where any of the chosen objects of any of the models is drawn."""
    axes: str = "zyx"
    access: str = "file"          # the models are read whole at open (some MB each); a read costs no bytes
    dtype: np.dtype = np.dtype("uint8")
    voxel_size_nm: dict[str, float] | None = None   # pixsize and zscale of a model are display settings, see README

    def __init__(self, shape: tuple[int, int, int], chosen: list[tuple[bytes, str, int, dict]], draw: str,
                 between: str, y_origin: str) -> None:
        self.shape: tuple[int, ...] = shape
        # what is drawn, per model url: the numbers and names of its chosen objects, and the sections of each
        # that carry a contour (drawn by hand or by IMOD's interpolator, as opposed to what the mesh joins)
        self.objects: dict[str, dict[int, str]] = {}
        self.drawn_sections: dict[str, dict[int, list[int]]] = {}
        # sparse: the objects whose sections between drawn ones stay 0 (no mesh joins them, or between is none),
        # where 0 means "not drawn". outside: per object, how many of its drawn sections the image does not hold
        self.sparse: dict[str, list[int]] = {}
        self.outside: dict[str, dict[int, int]] = {}
        for _, url, n, o in chosen:
            self.objects.setdefault(url, {})[n] = o["name"]
            self.drawn_sections.setdefault(url, {})[n] = o["sections"]
            if o["planar"] and o["gaps"] and (between == "none" or not o["meshes"]):
                self.sparse.setdefault(url, []).append(n)
            beyond = sum(1 for s in o["sections"] if not 0 <= s < shape[0])
            if beyond:
                self.outside.setdefault(url, {})[n] = beyond
        self._args = (chosen, draw, between, y_origin)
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
            chosen, draw, between, y_origin = self._args
            self._objects = [_Object(b, o, f"{url} object {n} {o['name']!r}", self.shape, draw, between, y_origin)
                             for b, url, n, o in chosen]
            self._args = ()
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        block = np.zeros((hi - lo, nx), np.uint8)
        for o in self._objects:
            if o.near(k, lo, hi):
                block |= o.plane(k, lo, hi)
        return block[np.asarray(rows) - lo][:, x]


def open_array(src: Source, io: IO) -> Array:
    urls, params = list(src.urls), src.params
    if not urls:
        raise ValueError(f"{NAME} needs the url of at least one IMOD model")
    draw, between, y_origin = params.get("draw", "fill"), params.get("between", "mesh"), params.get("y_origin")
    if draw not in DRAW or between not in BETWEEN:
        raise ValueError(f"param draw must be one of {DRAW} and between one of {BETWEEN}; got {draw!r}, {between!r}")
    models = []
    for url in urls:
        with io.open(url) as fh:
            b = fh.read()
        models.append((b, url, *_model(b, url)))
    dims = models[0][2]
    for _, url, d, _ in models:
        if d != dims:
            raise ValueError(f"the models were not drawn on one image: {urls[0]} has x, y, z = {dims}, {url} has {d}")
    offered = " | ".join(f"{url}, image x, y, z = {d}, holds: {_offered(objects)}" for _, url, d, objects in models)
    if y_origin not in Y_ORIGIN:
        raise ValueError(f"{Y_ORIGIN_HELP}; got {y_origin!r}. {offered}")
    wanted = params.get("objects")
    lists = [] if wanted is None or isinstance(wanted, bool) else str(wanted).split(";")
    if len(lists) == 1:
        lists = lists * len(models)
    if len(lists) != len(models):
        raise ValueError(f"param objects is always needed: the objects to draw into one mask, each a 1-based number "
                         f"('3'), a range of numbers ('2-31') or a pattern of object names ('*_SV.*'; * ? [] as in "
                         f"a glob, case-sensitive), separated by commas; with several models one list for all of "
                         f"them, or one per model in url order separated by ';' ({len(models)} here). Got "
                         f"{wanted!r}. {offered}")
    chosen: list[tuple[bytes, str, int, dict]] = []
    for (b, url, _, objects), spec in zip(models, lists):
        numbers = _select(spec, objects)
        if isinstance(numbers, str):
            raise ValueError(f"param objects: {numbers!r} is no object of {url} (a number or range outside "
                             f"1..{len(objects)}, or a name pattern that fits no object's name). {offered}")
        for n in numbers:
            o = objects[n - 1]
            what = f"{url} object {n} {o['name']!r}"
            if o["kind"] == "scattered points":
                raise ValueError(f"{what} is scattered points: nothing to draw. {offered}")
            if draw == "fill" and (o["kind"] != "closed" or not o["planar"]
                                   or any(cflags & CONT_OPEN for _, cflags in o["contours"])):
                raise ValueError(f"{what} has open contours or contours that run through z, which have no inside "
                                 f"to fill; draw: outline draws them as lines. {offered}")
            if between == "mesh" and o["planar"] and not o["meshes"] and o["gaps"]:
                raise ValueError(f"{what} has no mesh, and {o['gaps']} sections inside its z range "
                                 f"{o['sections'][0]}..{o['sections'][-1]} carry no contour; between: mesh-if-any "
                                 f"draws the {len(o['sections'])} sections that do for this object and the mesh "
                                 f"of every chosen object that has one, between: none draws only drawn sections "
                                 f"for all of them; a section left 0 that way means 'not drawn', not background. "
                                 f"{offered}")
            if o["contours"]:                                 # an object without contours adds nothing to the mask
                chosen.append((b, url, n, o))
    if not chosen:
        raise ValueError(f"param objects {wanted!r}: none of the chosen objects has a contour. {offered}")
    nx, ny, nz = dims
    return _Mask((nz, ny, nx), chosen, draw, between, y_origin)
