"""Objects of one or several IMOD binary models (.mod) as one outline mask on the grid of the MRC volume they
were drawn on: contour lines and, between drawn sections, the cut of the model's meshes. A model saved with the
flipped-y/z flag (drawn in 3dmod -Y on a tomogram whose sections are xz planes) is put back on the stored grid,
also when the volume was rotated (clip rotx) after the model was drawn."""
import struct

import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "imod-models-mrc-grid-i532"
MAGIC = b"IMODV1.2"
HEADER = 240                      # "IMODV1.2" + the 232-byte model structure; everything is big-endian
OBJ_OPEN, OBJ_SCATTERED = 1 << 3, 1 << 9          # OBJT flags
CONT_OPEN = 1 << 3                                # CONT flag: an open contour inside a closed object
MODEL_FLIPYZ = 1 << 16                            # model flag: the points are stored with y and z exchanged
MESH_RES_SHIFT, MESH_RES_MASK = 20, 0xF           # MESH flag bits 20..23: 0 is the full-resolution mesh
# the index list of a MESH: a run of vertex indices after each command. -25: triangles of vertex indices (each
# vertex's normal is the next entry of the vertex list); -23: triangles of (normal, vertex) index pairs
MESH_END, MESH_ENDPOLY, MESH_POLYNORM, MESH_POLYNORM2 = -1, -22, -23, -25
IMOD_STAMP = 1146047817                           # "IMOD" as an int32 at byte 152 of an MRC header
BETWEEN = ("mesh", "none")
UPRIGHT, ON_EDGE = (0.0, 0.0, 0.0), (90.0, 0.0, 0.0)   # header tilt angles: after clip rotx / as Tilt wrote it
SHOWN = 40


def _same(a: tuple[float, ...], b: tuple[float, ...]) -> bool:
    return all(abs(p - q) < 1e-3 for p, q in zip(a, b))


def _mrc(h: bytes, url: str) -> dict:
    """What the grid needs of an MRC header: n, voxel size and, in a file IMOD wrote, the current tilt angles."""
    if len(h) < 1024:
        raise ValueError(f"{url} is {len(h)} bytes: neither an IMOD model ({MAGIC!r}) nor an MRC header")
    order = ">" if h[212] == 0x11 else "<"                     # MACHST: 0x44 little, 0x11 big
    nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
    mx, my, mz, *cell = struct.unpack_from(order + "3i3f", h, 28)
    maps = struct.unpack_from(order + "3i", h, 64)
    if min(nx, ny, nz) < 1 or not 0 <= mode <= 101 or sorted(maps) != [1, 2, 3]:
        raise ValueError(f"{url} is neither an IMOD binary model (it starts {h[:8]!r}) nor an MRC volume (n = "
                         f"{nx, ny, nz}, mode {mode}, mapc/mapr/maps {maps}). The urls are the IMOD models of "
                         f"one image and the MRC volume they were drawn on")
    if maps != (1, 2, 3):
        raise ValueError(f"{url}: unsupported axis order mapc/mapr/maps = {maps}, only 1 2 3")
    (stamp,) = struct.unpack_from(order + "i", h, 152)
    n = [m if m > 0 else k for m, k in zip((mx, my, mz), (nx, ny, nz))]
    return {"url": url, "dims": (nx, ny, nz),
            "rot": struct.unpack_from(order + "3f", h, 184) if stamp == IMOD_STAMP else None,
            "voxel": {a: c / k / 10 for a, c, k in zip("xyz", cell, n)} if all(c > 0 for c in cell) else None}


def _model(b: bytes, url: str) -> dict:
    """An IMOD model: the dims of its image, its flip flag, the rotation of the image it was saved on (MINX) and
    its objects: name, flags, contours (points n x 3), meshes."""
    if len(b) < HEADER or b[:8] != MAGIC:
        raise ValueError(f"{url} is not an IMOD V1.2 binary model: it starts {b[:8]!r}")
    nx, ny, nz, _, flags = struct.unpack_from(">4iI", b, 136)
    if min(nx, ny, nz) < 1:
        raise ValueError(f"{url}: bad IMOD model header, image dims x, y, z = {nx, ny, nz}")
    flipped, rot = bool(flags & MODEL_FLIPYZ), None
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
            if cid == b"MINX" and size >= 72:                 # old scale, trans, rot; current scale, trans, rot
                rot = struct.unpack_from(">3f", b, p + 4 + 60)
            p += 4 + size
    # a flipped model's z is a section of the 3dmod -Y display, written about k + 0.5 (then the points are the
    # stored image's with y and z exchanged) or about k (then they are the display's own): the larger part of
    # the contour points says which
    zs = [c[:, 2] for o in objects for c, _ in o["contours"]]
    frac = np.concatenate(zs) % 1.0 if zs else np.zeros(0)
    whole = not flipped or 2 * int(np.count_nonzero((frac >= 0.25) & (frac < 0.75))) <= len(frac)
    for o in objects:
        z = [np.floor(c[:, 2] + (0.5 if whole else 0.0)).astype(np.int64) for c, _ in o["contours"]]
        o["kind"] = "scattered points" if o["flags"] & OBJ_SCATTERED else "open" if o["flags"] & OBJ_OPEN else "closed"
        o["through"] = sum(1 for s in z if s.min() != s.max())          # contours that run through z
        o["sections"] = sorted({int(v) for s in z for v in np.unique(s)})
        # a surface: planar contours that a mesh joins. Contours that all run through z are lines (filaments)
        o["surface"] = o["through"] < len(z)
    return {"url": url, "dims": (nx, ny, nz), "flipped": flipped, "rot": rot, "whole_z": whole, "objects": objects,
            "bytes": b}


def _offered(m: dict) -> str:
    rows = []
    for k, o in enumerate(m["objects"], 1):
        s, n = o["sections"], len(o["contours"])
        where = ("no points" if not s else f"on {len(s)} sections of z {s[0]}..{s[-1]}"
                 + (f", {o['through']} of them running through z" if o["through"] else ""))
        rows.append(f"{k}: {o['name']!r} {o['kind']}, {n} contours {where}, {'with' if o['meshes'] else 'no'} mesh")
    return (f"{m['url']} (image x, y, z = {m['dims']}{', flipped-y/z flag set' if m['flipped'] else ''}) holds "
            + ("; ".join(rows[:SHOWN]) or "no objects") + (f"; ... ({len(rows)} objects)" if len(rows) > SHOWN else ""))


def _place(m: dict, raw: dict) -> tuple[np.ndarray, np.ndarray, np.ndarray, str]:
    """How the model's points become points of the stored volume: stored = model[:, perm] * sign + shift, with the
    stored x and y counted from a pixel's edge and z from a section's middle, as IMOD does. Decided by the model's
    flip flag, the rotation of the image the model was saved on (MINX) against the volume's own (header tilt
    angles), and confirmed by the two grids."""
    dims, at, vol = m["dims"], m["rot"], raw["rot"]
    perm, sign, shift = np.arange(3), np.ones(3), np.zeros(3)
    how = "as stored"
    if m["flipped"]:
        # y and z exchanged back. Points written with z about a whole number are the display's (y from a row's
        # edge, z a section's number): half a voxel moves them to the stored image's conventions
        c = 0.5 if m["whole_z"] else 0.0
        perm, shift, dims = np.array([0, 2, 1]), np.array([0.0, c, -c]), (dims[0], dims[2], dims[1])
        how = "y and z exchanged (flipped-y/z flag)"
    told = at is not None and vol is not None
    if dims == raw["dims"] and (not told or _same(at, vol)):
        return perm, sign, shift, how
    if told and _same(at, ON_EDGE) and _same(vol, UPRIGHT) and (dims[0], dims[2], dims[1]) == raw["dims"]:
        # the volume was rotated by -90 degrees about x (clip rotx, trimvol -rx) after the model was saved:
        # new y = old z, new z = (old rows) - old y
        perm, sign, shift = perm[[0, 2, 1]], sign[[0, 2, 1]] * (1, 1, -1), shift[[0, 2, 1]] * (1, 1, -1)
        shift = shift + (0.0, 0.5, dims[1] - 0.5)
        return perm, sign, shift, how + (", then " if m["flipped"] else "") + "rotated by -90 degrees about x as the volume was"
    raise ValueError(
        f"{m['url']} does not lie on the grid of {raw['url']}: the model's image is x, y, z = {m['dims']}"
        f"{' with the flipped-y/z flag (stored image ' + str(dims) + ')' if m['flipped'] else ''}, saved on an "
        f"image with tilt angles {at}; the volume is x, y, z = {raw['dims']} with tilt angles {vol}. Read are a "
        f"model on the volume as it is stored (same angles, same grid) and a model saved before the volume was "
        f"rotated by clip rotx (angles {ON_EDGE} -> {UPRIGHT}, y and z of the grid exchanged); a model of a "
        f"binned or cut-out load is not rescaled")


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
    the plane counts as above it, so that a surface through contour points is cut there too."""
    up = tri[:, :, 2] >= k
    n = np.arange(len(tri))
    lone = np.where(up.sum(axis=1) == 1, up.argmax(axis=1), up.argmin(axis=1))     # the corner alone on its side
    c, ends = tri[n, lone], []
    for step in (1, 2):
        o = tri[n, (lone + step) % 3]
        ends.append(c[:, :2] + ((k - c[:, 2]) / (o[:, 2] - c[:, 2]))[:, None] * (o[:, :2] - c[:, :2]))
    return ends[0], ends[1]


def _samples(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """The cells that the segments a -> b pass through, each sampled every half cell of its longest extent."""
    d = b - a
    n = np.ceil(np.abs(d).max(axis=1) * 2).astype(np.int64) + 1            # samples per segment, ends included
    seg = np.repeat(np.arange(len(a)), n)
    t = (np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)) / np.repeat(np.maximum(n - 1, 1), n)
    return np.floor(a[seg] + d[seg] * t[:, None]).astype(np.int64)


class _Object:
    """One object of a model on the stored grid, drawn plane by plane."""

    def __init__(self, b: bytes, obj: dict, what: str, shape: tuple[int, int, int],
                 place: tuple[np.ndarray, np.ndarray, np.ndarray], between: str) -> None:
        nz, ny, nx = shape
        perm, sign, shift = place
        self._shape = shape
        closed_obj = obj["kind"] == "closed"
        # the contours as lines through the volume, whichever stored planes they lie on: the voxels they pass
        # through, as one sorted number each ((z * ny + y) * nx + x)
        found = []
        for p, cflags in obj["contours"]:
            q = p[:, perm] * sign + shift + (0.0, 0.0, 0.5)
            closed = closed_obj and not cflags & CONT_OPEN and len(q) > 2
            a, c = (q, np.roll(q, -1, axis=0)) if closed or len(q) == 1 else (q[:-1], q[1:])
            v = _samples(a, c)
            v = v[(v >= 0).all(axis=1) & (v[:, 0] < nx) & (v[:, 1] < ny) & (v[:, 2] < nz)]
            found.append((v[:, 2] * ny + v[:, 1]) * nx + v[:, 0])
        self._voxels = np.unique(np.concatenate(found)) if found else np.empty(0, np.int64)
        # the surface between drawn sections: the object's meshes of the finest resolution it has
        self._tri = np.empty((0, 3, 3))
        if between == "mesh" and obj["surface"]:
            finest = min(m[0] for m in obj["meshes"])
            tri = np.concatenate([_triangles(b, m, what) for m in obj["meshes"] if m[0] == finest])
            self._tri = (tri.reshape(-1, 3)[:, perm] * sign + shift).reshape(-1, 3, 3)
        self._zlo, self._zhi = self._tri[:, :, 2].min(axis=1), self._tri[:, :, 2].max(axis=1)

    def plane(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi of stored section k, all columns."""
        _, ny, nx = self._shape
        out = np.zeros((hi - lo, nx), np.uint8)
        s = np.searchsorted(self._voxels, (k * ny * nx, (k + 1) * ny * nx))
        inplane = self._voxels[s[0]:s[1]] - k * ny * nx
        vy, vx = inplane // nx, inplane % nx
        a, b = _cut(self._tri[(self._zlo < k) & (self._zhi >= k)], k)
        if len(a):
            v = _samples(a, b)
            vy, vx = np.concatenate([vy, v[:, 1]]), np.concatenate([vx, v[:, 0]])
        keep = (vy >= lo) & (vy < hi) & (vx >= 0) & (vx < nx)
        out[vy[keep] - lo, vx[keep]] = 1
        return out


class _Mask:
    """1 where any chosen object of any model is drawn."""
    axes: str = "zyx"
    access: str = "file"          # the models are read whole at open; a read costs no bytes
    dtype: np.dtype = np.dtype("uint8")

    def __init__(self, raw: dict, chosen: list[tuple[dict, int, dict]], between: str) -> None:
        nx, ny, nz = raw["dims"]
        self.shape: tuple[int, ...] = (nz, ny, nx)
        self.voxel_size_nm: dict[str, float] | None = raw["voxel"]      # the volume's: a model's is a display setting
        self.object_names: list[str] = [o["name"] for _, _, o in chosen]
        self.placed: dict[str, str] = {m["url"]: m["how"] for m, _, _ in chosen}
        self._args: tuple | None = (chosen, between)
        self._objects: list[_Object] = []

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
        if self._args is not None:
            chosen, between = self._args
            self._objects = [_Object(m["bytes"], o, f"{m['url']} object {n} {o['name']!r}", (nz, ny, nx),
                                     m["place"], between) for m, n, o in chosen]
            self._args = None
            for m, _, _ in chosen:
                m["bytes"] = b""
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        block = self._objects[0].plane(k, lo, hi)
        for o in self._objects[1:]:
            block |= o.plane(k, lo, hi)
        return block[np.asarray(rows) - lo][:, x]


def _numbers(wanted: object, models: list[dict], offered: str) -> list[list[int]]:
    """The object numbers of each model, from `objects`: '2,3' for one model, 'a.mod:1; b.mod:1,2' for several."""
    grammar = ("param objects names the 1-based numbers of the objects to draw, comma-separated and each once: "
               "'2,3' when there is one model; with several models one entry per model, separated by ';', each "
               "'<end of the model's url>:<numbers>', e.g. 'P2_seg_1.mod:1; P2_seg_2.mod:1'")
    if isinstance(wanted, bool) or not isinstance(wanted, (int, str)):
        raise ValueError(f"{grammar}; got {wanted!r}. {offered}")
    numbers: list[list[int] | None] = [None] * len(models)
    for entry in [e.strip() for e in str(wanted).split(";") if e.strip()]:
        key, _, text = entry.rpartition(":")
        key = key.strip()
        hits = [i for i, m in enumerate(models) if m["url"].endswith(key)] if key else list(range(len(models)))
        parts = [v.strip() for v in text.split(",")]
        if len(hits) != 1 or numbers[hits[0]] is not None:
            raise ValueError(f"{grammar}; in {wanted!r} the entry {entry!r} names {len(hits)} of the "
                             f"{len(models)} models, or one a second time. {offered}")
        m = models[hits[0]]
        if (not all(v.isdigit() for v in parts) or len(set(parts)) != len(parts)
                or not all(1 <= int(v) <= len(m["objects"]) for v in parts)):
            raise ValueError(f"{grammar}; in {wanted!r} the entry {entry!r} does not name objects of {m['url']}, "
                             f"which has {len(m['objects'])}. {offered}")
        numbers[hits[0]] = [int(v) for v in parts]
    if any(n is None for n in numbers):
        missing = [m["url"] for m, n in zip(models, numbers) if n is None]
        raise ValueError(f"{grammar}; {wanted!r} names no objects of {missing}. {offered}")
    return [n for n in numbers if n is not None]


def open_array(src: Source, io: IO) -> Array:
    between = src.params.get("between", "mesh")
    if between not in BETWEEN:
        raise ValueError(f"param between must be one of {BETWEEN}, got {between!r}")
    models, raws = [], []
    for url in src.urls:
        with io.open(url) as fh:
            head = fh.read(8)
            if head == MAGIC:
                models.append(_model(head + fh.read(), url))
            else:
                raws.append(_mrc(head + fh.read(1016), url))
    if len(raws) != 1 or not models:
        raise ValueError(f"{NAME} reads the IMOD models of one image and the one MRC volume they were drawn on "
                         f"(its header gives the grid), told apart by their first bytes, in any order; got "
                         f"{len(models)} models and {len(raws)} volumes in {len(src.urls)} urls")
    raw = raws[0]
    offered = "; ".join(_offered(m) for m in models)
    chosen = []
    for m, numbers in zip(models, _numbers(src.params.get("objects"), models, offered)):
        *m["place"], m["how"] = _place(m, raw)
        for n in numbers:
            o = m["objects"][n - 1]
            what = f"{m['url']} object {n} {o['name']!r}"
            if o["kind"] == "scattered points" or not o["contours"]:
                raise ValueError(f"{what} is {o['kind']} with {len(o['contours'])} contours: no lines to draw. "
                                 f"{offered}")
            if between == "mesh" and o["surface"] and not o["meshes"]:
                raise ValueError(f"{what} has no mesh to take the sections between its drawn ones from; between: "
                                 f"none draws the contours alone, on the {len(o['sections'])} sections that carry "
                                 f"one, and leaves every other voxel 0, which then means 'not drawn', not "
                                 f"background. {offered}")
            chosen.append((m, n, o))
    return _Mask(raw, chosen, between)
