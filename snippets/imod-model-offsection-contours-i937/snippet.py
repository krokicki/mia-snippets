"""Objects of an IMOD binary model (.mod), chosen by the names the model gives them, as a mask or as instance ids
on the model's own image grid: planar contours filled or outlined, the sections between drawn ones taken from the
model's meshes, contours that run through z drawn as 3D lines. A model whose contours lie at z values that are
not whole sections, one level to a section, is drawn with each contour on the section 3dmod shows it on."""
import fnmatch
import re
import struct

import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "imod-model-offsection-contours-i937"
HEADER = 240                      # "IMODV1.2" + the 232-byte model structure; everything is big-endian
OBJ_OPEN, OBJ_SCATTERED = 1 << 3, 1 << 9          # OBJT flags
CONT_OPEN = 1 << 3                                # CONT flag: an open contour inside a closed object
MODEL_FLIPYZ = 1 << 16                            # model flag: y and z were swapped when the model was made
MESH_RES_SHIFT, MESH_RES_MASK = 20, 0xF           # MESH flag bits 20..23: 0 is the full-resolution mesh
# the index list of a MESH: a run of vertex indices after each command. -25: triangles of vertex indices (each
# vertex's normal is the next entry of the vertex list); -23: triangles of (normal, vertex) index pairs
MESH_END, MESH_ENDPOLY, MESH_POLYNORM, MESH_POLYNORM2 = -1, -22, -23, -25
OFF_SECTION = 0.05                # a planar contour's z may be this far from a whole section
UNITS = {0: "pixels", 1: "m", -2: "cm", -3: "mm", -6: "um", -9: "nm", -10: "A", -12: "pm"}     # of the pixel size
IDS = ("binary", "instance")
DRAW = ("fill", "outline")
BETWEEN = ("mesh", "none")
OFF = ("refuse", "nearest")
OVERLAP = ("smaller", "later")
Y_ORIGIN = ("top", "bottom")


def _model(b: bytes, url: str) -> tuple[tuple[int, int, int], list[dict], str]:
    """(nx, ny, nz) of the model's image, its objects (number, name, flags, contours (points n x 3), meshes) and
    what the header says of scale: a sentence for the listing."""
    if len(b) < HEADER or b[:8] != b"IMODV1.2":
        raise ValueError(f"{url} is not an IMOD V1.2 binary model: it starts {b[:8]!r}")
    nx, ny, nz, _, flags = struct.unpack_from(">4iI", b, 136)
    if min(nx, ny, nz) < 1:
        raise ValueError(f"{url}: bad IMOD model header, image dims x, y, z = {nx, ny, nz}")
    if flags & MODEL_FLIPYZ:
        raise ValueError(f"{url}: the model has the flipped-y/z flag set; its contours are not on xy planes")
    # offsets and scales the model was given for display, and the pixel size its author entered
    (xo, yo, zo, xs, ys, zs), (pixsize, units) = struct.unpack_from(">6f", b, 172), struct.unpack_from(">fi", b, 216)
    scale = (f"its header gives the pixel size {pixsize:g} {UNITS.get(units, f'(unit code {units})')}, z-scale "
             f"{zs:g} (the thickness of a section in pixels), scale x, y {xs:g}, {ys:g} and offset {xo:g}, {yo:g}, "
             f"{zo:g}")
    objects: list[dict] = []
    p = HEADER
    while p + 4 <= len(b):
        cid = b[p:p + 4]
        p += 4
        if cid == b"IEOF":
            break
        if cid == b"OBJT":                                    # name[64] extra[64] contsize flags ... (176 bytes)
            if p + 176 > len(b):
                raise ValueError(f"{url}: truncated IMOD model, an object at byte {p - 4}")
            (oflags,) = struct.unpack_from(">I", b, p + 132)
            objects.append({"number": len(objects) + 1, "name": b[p:p + 64].split(b"\0")[0].decode("latin-1"),
                            "flags": oflags, "contours": [], "meshes": []})
            p += 176
        elif cid == b"CONT":                                  # psize flags time surf, then psize * (x, y, z)
            if p + 16 > len(b):
                raise ValueError(f"{url}: truncated IMOD model, a contour at byte {p - 4}")
            psize, cflags = struct.unpack_from(">iI", b, p)
            p += 16
            if psize < 0 or p + 12 * psize > len(b) or not objects:
                raise ValueError(f"{url}: truncated IMOD model, a contour of {psize} points at byte {p - 20}")
            if psize:
                pts = np.frombuffer(b, ">f4", 3 * psize, p).reshape(psize, 3).astype(np.float64)
                objects[-1]["contours"].append((pts, cflags))
            p += 12 * psize
        elif cid == b"MESH":                                  # vsize lsize flag time surf, vertices, index list
            if p + 16 > len(b):
                raise ValueError(f"{url}: truncated IMOD model, a mesh at byte {p - 4}")
            vsize, lsize, mflags = struct.unpack_from(">2iI", b, p)
            p += 16
            if min(vsize, lsize) < 0 or p + 12 * vsize + 4 * lsize > len(b) or not objects:
                raise ValueError(f"{url}: truncated IMOD model, a mesh of {vsize} vertices at byte {p - 20}")
            if lsize:
                objects[-1]["meshes"].append((mflags >> MESH_RES_SHIFT & MESH_RES_MASK, p, vsize, lsize))
            p += 12 * vsize + 4 * lsize
        else:                                                 # every other chunk: id, byte count, data
            if p + 4 > len(b):
                raise ValueError(f"{url}: truncated IMOD model, chunk {cid!r} at byte {p - 4}")
            (size,) = struct.unpack_from(">i", b, p)
            if size < 0:
                raise ValueError(f"{url}: bad IMOD chunk {cid!r} at byte {p - 4}")
            p += 4 + size
    for o in objects:
        _describe(o)
    return (nx, ny, nz), objects, scale


def _describe(o: dict) -> None:
    """What decides how an object can be drawn. A contour lies on the section that most of its points round to
    (IMOD's rounding, floor(z + 0.5)); one whose points reach further than the next section runs through z.
    Contours between whole sections are counted by the levels (z values) they lie at: `crowded` is the number of
    sections on which two or more such levels fall."""
    sections, through, off, broken = [], False, 0.0, False
    levels: dict[int, list[float]] = {}                       # section -> the z of its contours off a whole section
    for pts, _ in o["contours"]:
        if not np.isfinite(pts).all():
            broken = True
            continue
        z = np.floor(pts[:, 2] + 0.5).astype(np.int64)
        lo = int(z.min())
        if int(z.max()) - lo > 1:
            through = True
            sections += np.unique(z).tolist()
        else:
            sections.append(lo + int(np.bincount(z - lo).argmax()))
            away = float(np.abs(pts[:, 2] - z).max())
            off = max(off, away)
            if away > OFF_SECTION:
                levels.setdefault(sections[-1], []).append(float(np.median(pts[:, 2])))
    o["contour_sections"] = sections                          # one per contour, when none runs through z
    o["sections"] = sorted(set(sections))
    o["through"] = through
    o["kind"] = "scattered points" if o["flags"] & OBJ_SCATTERED else "open" if o["flags"] & OBJ_OPEN else "closed"
    o["open_contours"] = sum(1 for _, cflags in o["contours"] if cflags & CONT_OPEN)
    o["off"] = off
    o["crowded"] = sum(1 for zs in levels.values() if max(zs) - min(zs) > OFF_SECTION)
    # nothing with an inside: every contour is one or two points and there is no mesh (the nodes of a skeleton
    # traced elsewhere, markers of a measurement)
    o["points_only"] = bool(o["contours"]) and not o["meshes"] and all(len(pts) < 3 for pts, _ in o["contours"])
    s = o["sections"]
    tags = [] if o["kind"] == "closed" else [o["kind"]]
    if not o["contours"]:
        tags.append("mesh only" if o["meshes"] else "empty")
    if broken:
        tags.append("points not finite")
    if through:
        tags.append("runs through z")
    elif off > OFF_SECTION:
        tags.append(f"z between sections, up to {off:.2f} off, " +
                    (f"{o['crowded']} sections hold several levels" if o["crowded"] else "one level per section"))
    if o["kind"] == "closed" and o["points_only"]:
        tags.append("points only")
    if o["kind"] == "closed" and o["open_contours"]:
        tags.append("open contours")
    o["skips"] = bool(s) and not through and s[-1] - s[0] + 1 != len(s)
    if o["skips"] and not o["meshes"] and not o["points_only"]:
        tags.append("no mesh, sections skipped")
    o["tags"] = tags


def _row(o: dict) -> str:
    return f"{o['number']}: {o['name']!r}" + (f" [{', '.join(o['tags'])}]" if o["tags"] else "")


def _rows(objects: list[dict]) -> str:
    return "; ".join(_row(o) for o in objects)


def _runs(numbers: list[int]) -> str:
    """Sorted numbers as '1, 4-197, 199'."""
    out, start, last = [], numbers[0], numbers[0]
    for n in numbers[1:] + [None]:
        if n is None or n != last + 1:
            out.append(str(start) if start == last else f"{start}-{last}")
            start = n
        last = n
    return ", ".join(out)


def _offered(dims: tuple[int, int, int], objects: list[dict], scale: str) -> str:
    """Everything the model offers to choose from: its name forms with counts, then every object."""
    forms: dict[str, list[int]] = {}
    for o in objects:
        forms.setdefault(re.sub(r"\d+", "N", o["name"]), []).append(o["number"])
    by_form = "; ".join(f"{f!r} {len(n)} ({_runs(n)})" for f, n in forms.items())
    return (f"the model's image is x, y, z = {dims}, {scale}, and it holds {len(objects)} objects. Their names with every "
            f"run of digits written N, how many objects have that form and their numbers: {by_form}. Every "
            f"object as number: name, with what limits how it is drawn in brackets (open: outline only; scattered "
            f"points: not drawn; empty: no contour and no mesh, drawn as nothing; mesh only: drawn from its mesh; "
            f"runs through z: outline only, as 3D lines; z between sections: its contours are not on whole "
            f"sections, with the furthest that one is from its section, and either 'one level per section' "
            f"(drawn with off_section: nearest) or the number of sections on which several levels fall (not drawn: "
            f"the model is not in sections of this image); points only: every contour is one or two points and "
            f"there is no mesh, the nodes of a skeleton or markers, nothing to fill, outline only; points not "
            f"finite: a contour holds a coordinate that is no number, not drawn; open contours: outline only; no "
            f"mesh, sections skipped: needs between: none): {_rows(objects)}")


def _patterns(params: dict, key: str) -> list[str]:
    value = params.get(key)
    if value is None:
        return []
    if not isinstance(value, str):
        raise ValueError(f"param {key} must be a string of name patterns separated by ';', got {value!r}")
    return [p.strip() for p in value.split(";") if p.strip()]


def _takes(patterns: list[str], o: dict) -> bool:
    """An object answers to its name (surrounding blanks apart, case kept) and to '#<its number>'."""
    name, number = o["name"].strip(), f"#{o['number']}"
    return any(p == number or fnmatch.fnmatchcase(name, p) for p in patterns)


def _triangles(b: bytes, mesh: tuple[int, int, int, int], what: str) -> np.ndarray:
    """One MESH chunk as triangles (n, 3, 3): the x, y, z of each corner."""
    _, p, vsize, lsize = mesh
    verts = np.frombuffer(b, ">f4", 3 * vsize, p).reshape(vsize, 3).astype(np.float32)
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
                             f"triangle lists (-25, -23) are read. between: none leaves the meshes out")
    tri = np.concatenate(found) if found else np.empty((0, 3), np.int64)
    if tri.size and tri.max() >= vsize:
        raise ValueError(f"{what}: its mesh indexes vertex {tri.max()} of {vsize}")
    return verts[tri]


def _cut(tri: np.ndarray, k: int) -> tuple[np.ndarray, np.ndarray]:
    """The segments (ends a and b, as x and y) in which the plane z = k cuts the triangles. A corner that lies on
    the plane counts as above it, so that a surface through contour points cuts into closed lines there too."""
    tri = tri.astype(np.float64)
    up = tri[:, :, 2] >= k
    n = np.arange(len(tri))
    lone = np.where(up.sum(axis=1) == 1, up.argmax(axis=1), up.argmin(axis=1))     # the corner alone on its side
    c, ends = tri[n, lone], []
    for step in (1, 2):
        o = tri[n, (lone + step) % 3]
        ends.append(c[:, :2] + ((k - c[:, 2]) / (o[:, 2] - c[:, 2]))[:, None] * (o[:, :2] - c[:, :2]))
    return ends[0], ends[1]


def _inside(a: np.ndarray, b: np.ndarray, box: tuple[int, int, int, int], what: str) -> np.ndarray:
    """Even-odd fill of rows r0..r1 and columns c0..c1 by the edges a -> b: a pixel is True when its centre is
    inside an odd number of the closed lines they form."""
    r0, r1, c0, c1 = box
    w = c1 - c0
    e0 = np.clip(np.ceil(np.minimum(a[:, 1], b[:, 1]) - 0.5), r0, r1).astype(np.int64)
    e1 = np.clip(np.ceil(np.maximum(a[:, 1], b[:, 1]) - 0.5), r0, r1).astype(np.int64)
    n = e1 - e0                                                # the pixel-centre rows each edge crosses
    e = np.repeat(np.arange(len(a)), n)
    rows = np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n) + e0[e]
    xc = a[e, 0] + (rows + 0.5 - a[e, 1]) * (b[e, 0] - a[e, 0]) / (b[e, 1] - a[e, 1])
    first = np.clip(np.ceil(xc - 0.5) - c0, 0, w).astype(np.int64)         # first pixel centre right of the edge
    count = np.bincount((rows - r0) * (w + 1) + first, minlength=(r1 - r0) * (w + 1)).reshape(r1 - r0, w + 1)
    odd = np.flatnonzero(count.sum(axis=1) & 1)
    if len(odd):
        raise ValueError(f"{what}: its lines are not closed on row {r0 + int(odd[0])}, so they have no inside "
                         f"there; draw: outline draws the lines, and exclude leaves the object out")
    return (np.cumsum(count, axis=1)[:, :w] & 1).astype(bool)


def _samples(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """The cells that the segments a -> b pass through, each sampled every half cell of its longest extent."""
    d = b - a
    n = np.ceil(np.abs(d).max(axis=1) * 2).astype(np.int64) + 1            # samples per segment, ends included
    seg = np.repeat(np.arange(len(a)), n)
    t = (np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)) / np.repeat(np.maximum(n - 1, 1), n)
    return np.floor(a[seg] + d[seg] * t[:, None]).astype(np.int64)


class _Object:
    """One object of the model, painted plane by plane into the window it is asked for."""

    def __init__(self, b: bytes, obj: dict, what: str, shape: tuple[int, int, int], draw: str, between: str,
                 y_origin: str) -> None:
        self._what, self._draw = what, draw
        nz, ny, nx = shape
        # the model's x, y, z -> column, row, section. Pixel i spans [i, i + 1) in x and y, and a point drawn on
        # section k has z = k. IMOD counts y up from the image's first stored row (MRC) or its last (TIFF, which
        # 3dmod flips at load): y_origin says which the raw's reader calls row 0
        flip = y_origin == "bottom"
        closed_obj = obj["kind"] == "closed"
        contours = [(np.column_stack([p[:, 0], ny - p[:, 1] if flip else p[:, 1], p[:, 2]]),
                     closed_obj and not cflags & CONT_OPEN and len(p) > 2) for p, cflags in obj["contours"]]
        self._edges: dict[int, tuple[np.ndarray, np.ndarray]] = {}       # fill: section -> its contours' edges
        # what the object's contours enclose on each section that has some, in pixels (each contour's own area,
        # summed): its size there, which decides what stays where two objects overlap
        size: dict[int, float] = {}
        for (p, _), z in zip(contours, obj["contour_sections"] if not obj["through"] else []):
            if len(p) >= 3:
                x, y = p[:, 0] - p[0, 0], p[:, 1] - p[0, 1]
                size[z] = size.get(z, 0.0) + abs(float(x @ np.roll(y, -1) - y @ np.roll(x, -1))) / 2
        self._size_z = np.array(sorted(size), np.float64)
        self._size = np.array([size[z] for z in sorted(size)], np.float64)
        self._starts = np.zeros(nz + 1, np.int64)                        # outline: the lines' voxels, by section
        self._voxels = (np.empty(0, np.int64), np.empty(0, np.int64))
        if draw == "fill":
            by_z: dict[int, list[np.ndarray]] = {}
            for (p, _), z in zip(contours, obj["contour_sections"]):
                if len(p) >= 3:
                    by_z.setdefault(z, []).append(p[:, :2])
            for z, polys in by_z.items():
                self._edges[z] = (np.concatenate(polys), np.concatenate([np.roll(q, -1, axis=0) for q in polys]))
        else:
            found = []
            for p, closed in contours:
                q = p + (0.0, 0.0, 0.5)
                a, c = (q, np.roll(q, -1, axis=0)) if closed or len(q) == 1 else (q[:-1], q[1:])
                found.append(_samples(a, c))
            v = np.concatenate(found) if found else np.empty((0, 3), np.int64)
            v = v[(v >= 0).all(axis=1) & (v[:, 0] < nx) & (v[:, 1] < ny) & (v[:, 2] < nz)]
            key = np.unique((v[:, 2] * ny + v[:, 1]) * nx + v[:, 0])       # each voxel once, sorted by section
            self._starts = np.searchsorted(key, np.arange(nz + 1) * (ny * nx))
            self._voxels = (key // nx % ny, key % nx)
        # the surfaces between drawn sections: the object's meshes of the finest resolution it has. An object
        # whose contours run through z is its lines; its mesh (a tube round each line) is not drawn
        self._tri = np.empty((0, 3, 3), np.float32)
        if between == "mesh" and obj["meshes"] and not obj["through"]:
            finest = min(m[0] for m in obj["meshes"])
            self._tri = np.concatenate([_triangles(b, m, what) for m in obj["meshes"] if m[0] == finest])
            if flip:
                self._tri[:, :, 1] = ny - self._tri[:, :, 1]
        self._zlo, self._zhi = self._tri[:, :, 2].min(axis=1), self._tri[:, :, 2].max(axis=1)
        # the box that holds everything the object draws: sections zmin..zmax, rows r0..r1, columns c0..c1
        pts = [p for p, _ in contours] + ([self._tri.reshape(-1, 3)] if len(self._tri) else [])
        lo, hi = (np.min([p.min(axis=0) for p in pts], axis=0), np.max([p.max(axis=0) for p in pts], axis=0))
        self.zmin, self.zmax = int(np.floor(lo[2] + 0.5)), int(np.floor(hi[2] + 0.5))
        self._box = (max(int(np.floor(lo[1])) - 1, 0), min(int(np.ceil(hi[1])) + 1, ny),
                     max(int(np.floor(lo[0])) - 1, 0), min(int(np.ceil(hi[0])) + 1, nx))
        self._extent = float((hi[0] - lo[0]) * (hi[1] - lo[1]))

    def size(self, k: int) -> float:
        """How large the object is on section k, in pixels: what its contours there enclose; between sections
        that have contours, in proportion; for an object without a contour to fill, the box of all it draws."""
        return float(np.interp(k, self._size_z, self._size)) if len(self._size) else self._extent

    def paint(self, out: np.ndarray, k: int, window: tuple[int, int, int, int], value: int) -> None:
        """Set this object's pixels of section k to `value` in `out`, which is rows lo..hi and columns c0..c1."""
        lo, hi, c0, c1 = window
        r0, r1, w0, w1 = max(lo, self._box[0]), min(hi, self._box[1]), max(c0, self._box[2]), min(c1, self._box[3])
        if not self.zmin <= k <= self.zmax or r0 >= r1 or w0 >= w1:
            return
        a, b = _cut(self._tri[(self._zlo < k) & (self._zhi >= k)], k)
        if self._draw == "fill":
            box = (r0, r1, w0, w1)
            mask = _inside(a, b, box, f"{self._what}, the mesh on section {k}")
            if k in self._edges:
                mask |= _inside(*self._edges[k], box, f"{self._what}, the contours of section {k}")
            out[r0 - lo:r1 - lo, w0 - c0:w1 - c0][mask] = value
            return
        s = slice(int(self._starts[k]), int(self._starts[k + 1]))
        vy, vx = self._voxels[0][s], self._voxels[1][s]
        if len(a):
            v = _samples(a, b)
            vy, vx = np.concatenate([vy, v[:, 1]]), np.concatenate([vx, v[:, 0]])
        keep = (vy >= r0) & (vy < r1) & (vx >= w0) & (vx < w1)
        out[vy[keep] - lo, vx[keep] - c0] = value


class _Label:
    """The chosen objects on the model's grid: 1 where any of them is (binary), or each object's own number
    (instance), the smaller object on a section staying where two overlap."""
    axes: str = "zyx"
    access: str = "file"          # the model is read whole at open (some MB); a read costs no bytes
    voxel_size_nm: dict[str, float] | None = None   # pixsize and zscale of a model are display settings, see README

    def __init__(self, b: bytes, shape: tuple[int, int, int], chosen: list[dict], not_taken: list[dict], url: str,
                 ids: str, draw: str, between: str, y_origin: str, overlap: str) -> None:
        self.shape: tuple[int, ...] = shape
        self.dtype: np.dtype = np.dtype("uint8" if ids == "binary" else
                                        "uint16" if chosen[-1]["number"] < 1 << 16 else "uint32")
        self.objects: dict[int, str] = {o["number"]: o["name"] for o in chosen}        # what is drawn
        self.not_taken: dict[int, str] = {o["number"]: o["name"] for o in not_taken}   # what this label leaves
        self._ids, self._overlap = ids, overlap
        self._args = (b, chosen, url, draw, between, y_origin)
        self._drawn: list[tuple[int, _Object]] | None = None

    def _plane(self, k: int, window: tuple[int, int, int, int]) -> np.ndarray:
        if self._drawn is None:
            b, chosen, url, draw, between, y_origin = self._args
            self._drawn = [(o["number"] if self._ids == "instance" else 1,
                            _Object(b, o, f"{url} object {o['number']} {o['name']!r}", self.shape, draw, between,
                                    y_origin)) for o in chosen]
            self._args = ()
        lo, hi, c0, c1 = window
        out = np.zeros((hi - lo, c1 - c0), self.dtype)
        drawn = [d for d in self._drawn if d[1].zmin <= k <= d[1].zmax]
        if self._ids == "instance" and self._overlap == "smaller":
            # the larger first, so that an object inside another one's outline (a dendrite in the sheath cell
            # that wraps it) stays; the size is the whole object's on this section, whatever the window
            drawn.sort(key=lambda d: -d[1].size(k))
        for value, obj in drawn:              # otherwise in the model's order: the later of two stays
            obj.paint(out, k, window, value)
        return out

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        nz, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        planes, rows, cols = (range(n)[v] if isinstance(v, slice) else range(range(n)[v], range(n)[v] + 1)
                              for v, n in ((z, nz), (y, ny), (x, nx)))      # an index outside the grid raises
        out = np.zeros((len(planes), len(rows), len(cols)), self.dtype)
        if out.size:
            window = (min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1,
                      min(cols[0], cols[-1]), max(cols[0], cols[-1]) + 1)
            pick = np.ix_(np.asarray(rows) - window[0], np.asarray(cols) - window[2])
            for i, k in enumerate(planes):
                out[i] = self._plane(k, window)[pick]
        return out[tuple(slice(None) if isinstance(v, slice) else 0 for v in (z, y, x))]


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one IMOD model, got {len(src.urls)} urls; the objects of one model that "
                         f"make a label are named in params.names")
    url, params = src.urls[0], src.params
    ids, draw = params.get("ids", "binary"), params.get("draw", "fill")
    between, y_origin = params.get("between", "mesh"), params.get("y_origin", "top")
    off_section, overlap = params.get("off_section", "refuse"), params.get("overlap", "smaller")
    if (ids not in IDS or draw not in DRAW or between not in BETWEEN or y_origin not in Y_ORIGIN
            or off_section not in OFF or overlap not in OVERLAP):
        raise ValueError(f"param ids must be one of {IDS}, draw one of {DRAW}, between one of {BETWEEN}, "
                         f"y_origin one of {Y_ORIGIN}, off_section one of {OFF} and overlap one of {OVERLAP}; got "
                         f"{ids!r}, {draw!r}, {between!r}, {y_origin!r}, {off_section!r}, {overlap!r}")
    names, exclude, others = (_patterns(params, key) for key in ("names", "exclude", "others"))
    with io.open(url) as fh:
        b = fh.read()
    dims, objects, scale = _model(b, url)
    offered = _offered(dims, objects, scale)
    if not names:
        raise ValueError(f"param names must give the objects of {url} to draw, as patterns for their names "
                         f"separated by ';' ('*_SV.*; *.ves.*': * any run of characters, ? one, [..] one of a "
                         f"set; '#7' is object 7 whatever its name), got {params.get('names')!r}; {offered}")
    matched = [o for o in objects if _takes(names, o)]
    taken = [o for o in matched if not _takes(exclude, o)]
    said = f"names {'; '.join(names)!r}" + (f" without exclude {'; '.join(exclude)!r}" if exclude else "")
    if not taken:
        raise ValueError(f"{said} takes no object of {url} ({len(matched)} before exclude); {offered}")
    not_taken = [o for o in objects if o not in taken]
    if others:
        left = [o for o in not_taken if not _takes(others, o)]
        if left:
            raise ValueError(f"{len(left)} objects of {url} are taken neither by {said} nor by others "
                             f"{'; '.join(others)!r}: {_rows(left)}; {offered}")

    def refuse(bad: list[dict], why: str) -> None:
        if bad:
            raise ValueError(f"{said} takes {len(bad)} objects of {url} that {why}: {_rows(bad)}; {offered}")

    refuse([o for o in taken if o["kind"] == "scattered points"],
           "are scattered points, which this snippet does not draw; exclude leaves them out")
    refuse([o for o in taken if "points not finite" in o["tags"]],
           "have a contour with a coordinate that is not a finite number; exclude leaves them out")
    between_sections = [o for o in taken if not o["through"] and o["off"] > OFF_SECTION]
    refuse([o for o in between_sections if o["crowded"]],
           f"have contours whose z is more than {OFF_SECTION} from a whole section and that lie at several levels "
           f"within one section, so their points are not in sections of the image the header states (3dmod "
           f"rescales a model that it loads on an image whose header gives another pixel size or origin than the "
           f"one it was drawn on) and nothing in the file says which image they are on; exclude leaves them out")
    if off_section == "refuse":
        refuse(between_sections,
               f"have contours whose z is more than {OFF_SECTION} from a whole section, at most one such level "
               f"to a section. off_section: nearest draws each contour on the section 3dmod shows it on, "
               f"floor(z + 0.5): right for a model drawn on this image, section by section, whose z came back "
               f"from a rescaling a little off (x, y and z then span the image stated above and the levels are "
               f"about one section apart), and wrong for a model of another image; exclude leaves them out")
    if draw == "fill":
        refuse([o for o in taken if o["kind"] != "closed" or o["through"] or o["open_contours"]],
               "are open, have open contours or run through z, which have no inside to fill; draw: outline draws "
               "them as lines, exclude leaves them out")
        refuse([o for o in taken if o["points_only"]],
               "are points only: each contour is one or two points and the object has no mesh (the nodes of a "
               "skeleton, markers of a measurement), so there is no region to fill and none to interpolate "
               "between sections; draw: outline marks the points, exclude leaves them out")
    if between == "mesh":
        refuse([o for o in taken if "no mesh, sections skipped" in o["tags"]],
               "have no mesh and contours on only some sections of their range, so nothing says what lies on the "
               "sections between; between: none draws the contours alone (for every object of the label), and "
               "exclude leaves them out")
    chosen = [o for o in taken if o["contours"] or (o["meshes"] and between == "mesh")]
    if not chosen:
        raise ValueError(f"{said} takes {len(taken)} objects of {url}, none of which has anything to draw"
                         f"{' without its mesh (between: none)' if between == 'none' else ''}; {offered}")
    nx, ny, nz = dims
    return _Label(b, (nz, ny, nx), chosen, not_taken, url, ids, draw, between, y_origin, overlap)
