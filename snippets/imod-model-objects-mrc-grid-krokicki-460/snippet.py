"""Objects of an IMOD binary model (.mod) drawn on the grid of the MRC volume the model belongs to.

`urls` hold the model and the volume's MRC file, of which only the 1024-byte header is read: it is the grid, and
its pixel spacing and origin are compared with the model's image reference. Each object named by `objects` is
drawn as what it is: a scattered-point object as one sphere per point, of the radius the model states (vesicle
centres); a closed-contour object filled, section by section; an open-contour object as lines through x, y and
z. `draw` overrides that, `ids: points` numbers the spheres, `radius` replaces the model's radii. README.md has
the conventions and how they were checked.
"""
import struct
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

MAGIC = b"IMODV1.2"
HEADER = 240                      # the magic and the 232-byte model structure; a model is big-endian throughout
OBJ_OPEN, OBJ_SCATTERED = 1 << 3, 1 << 9          # OBJT flags
CONT_OPEN = 1 << 3                                # CONT flag: an open contour inside a closed object
MODEL_FLIPYZ = 1 << 16                            # model flag: saved on a view with y and z flipped
DRAW = ("auto", "spheres", "fill", "lines")       # values of the `draw` param
IDS = ("mask", "points")                          # values of the `ids` param


def _section(z: np.ndarray) -> np.ndarray:
    """The section a stored z lies on: IMOD's own rounding (a point drawn on section k has z = k)."""
    return np.floor(z + 0.5).astype(np.int64)


class _Mrc:
    """The grid of the volume, from its 1024-byte header."""

    def __init__(self, h: bytes, url: str) -> None:
        if len(h) < 1024:
            raise ValueError(f"{url}: {len(h)} bytes, too short for an MRC header")
        order = ">" if h[212] == 0x11 else "<"                         # MACHST: 0x44 little, 0x11 big
        nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
        m = struct.unpack_from(order + "3i", h, 28)
        cell = struct.unpack_from(order + "3f", h, 40)
        maps = struct.unpack_from(order + "3i", h, 64)
        if min(nx, ny, nz) < 1 or not 0 <= mode <= 127:
            raise ValueError(f"{url}: not an MRC header (n = {nx, ny, nz}, mode = {mode}) and not an IMOD model "
                             f"(first bytes {h[:8]!r})")
        if maps != (1, 2, 3):
            raise ValueError(f"{url}: unsupported axis order mapc/mapr/maps = {maps}, only 1 2 3")
        self.url = url
        self.dims: tuple[int, int, int] = (nx, ny, nz)
        # pixel spacing as IMOD takes it (cell / m), and the origin, both in the header's unit; None without a cell
        ok = all(c > 0 and k > 0 for c, k in zip(cell, m))
        self.spacing: tuple[float, ...] | None = tuple(c / k for c, k in zip(cell, m)) if ok else None
        self.origin: tuple[float, ...] = struct.unpack_from(order + "3f", h, 196)


class _Model:
    """One model file: its header, the table of its objects and the contours of the objects that are drawn."""

    def __init__(self, b: bytes, url: str, keep: set[int]) -> None:
        if len(b) < HEADER or b[:8] != MAGIC:
            raise ValueError(f"{url}: not an IMOD V1.2 binary model: first bytes {b[:8]!r}")
        nx, ny, nz, _, flags = struct.unpack_from(">4iI", b, 136)
        (zscale,) = struct.unpack_from(">f", b, 192)
        if min(nx, ny, nz) < 1:
            raise ValueError(f"{url}: bad IMOD model header: image dims x, y, z = {nx, ny, nz}")
        self.url = url
        self.dims: tuple[int, int, int] = (nx, ny, nz)
        self.flipped: bool = bool(flags & MODEL_FLIPYZ)
        self.zscale: float = float(zscale) if np.isfinite(zscale) and zscale > 0 else 1.0
        self.reference: tuple[tuple[float, ...], tuple[float, ...]] | None = None   # MINX: (cscale, ctrans)
        self.objects: list[dict] = []
        p = HEADER
        while p + 4 <= len(b):
            cid = b[p:p + 4]
            p += 4
            if cid == b"IEOF":
                break
            if cid == b"OBJT":                                    # name[64] extra[64] contsize flags ... (176 bytes)
                if p + 176 > len(b):
                    raise ValueError(f"{url}: damaged IMOD model: object header at byte {p - 4} is cut off")
                (oflags,) = struct.unpack_from(">I", b, p + 132)
                (point_size,) = struct.unpack_from(">i", b, p + 156)
                self.objects.append({
                    "name": b[p:p + 64].split(b"\0")[0].decode("latin-1"), "open": bool(oflags & OBJ_OPEN),
                    "scattered": bool(oflags & OBJ_SCATTERED), "point_size": point_size, "n_contours": 0,
                    "n_points": 0, "z": None, "spanning": 0, "sized": 0, "sizes": None, "last": 0,
                    "contours": []})                              # [points n x 3, flagged open, sizes n or None]
                p += 176
            elif cid == b"CONT":                                  # psize flags time surf, then psize * (x, y, z)
                if p + 16 > len(b) or not self.objects:
                    raise ValueError(f"{url}: damaged IMOD model: contour at byte {p - 4}")
                psize, cflags = struct.unpack_from(">iI", b, p)
                p += 16
                if psize < 0 or p + 12 * psize > len(b):
                    raise ValueError(f"{url}: damaged IMOD model: contour of {psize} points at byte {p - 20}")
                o = self.objects[-1]
                o["last"] = psize
                if psize:
                    pts = np.frombuffer(b, ">f4", 3 * psize, p).reshape(psize, 3)
                    k = _section(pts[:, 2])
                    lo, hi = float(pts[:, 2].min()), float(pts[:, 2].max())
                    o["z"] = (lo, hi) if o["z"] is None else (min(lo, o["z"][0]), max(hi, o["z"][1]))
                    o["n_contours"] += 1
                    o["n_points"] += psize
                    o["spanning"] += int(k.min() != k.max())
                    if len(self.objects) in keep:
                        o["contours"].append([pts.astype(np.float64), bool(cflags & CONT_OPEN), None])
                p += 12 * psize
            elif cid == b"MESH":                                  # vsize lsize flag time surf, vertices, index list
                vsize, lsize = struct.unpack_from(">2i", b, p)
                if vsize < 0 or lsize < 0:
                    raise ValueError(f"{url}: damaged IMOD model: mesh at byte {p - 4}")
                p += 16 + 12 * vsize + 4 * lsize
            else:                                                 # every other chunk: id, byte count, data
                if p + 4 > len(b):
                    break
                (size,) = struct.unpack_from(">i", b, p)
                if size < 0 or p + 4 + size > len(b):
                    raise ValueError(f"{url}: bad IMOD chunk {cid!r} at byte {p - 4}: size {size}")
                if cid == b"SIZE" and self.objects and self.objects[-1]["last"]:
                    # the per-point sizes of the contour just read: one radius per point, negative where the
                    # point has none of its own
                    o = self.objects[-1]
                    if size != 4 * o["last"]:
                        raise ValueError(f"{url}: damaged IMOD model: SIZE chunk of {size} bytes at byte {p - 4} "
                                         f"after a contour of {o['last']} points")
                    s = np.frombuffer(b, ">f4", o["last"], p + 4).astype(np.float64)
                    own = s[s >= 0]
                    if len(own):
                        lo, hi = float(own.min()), float(own.max())
                        o["sized"] += len(own)
                        o["sizes"] = (lo, hi) if o["sizes"] is None else (min(lo, o["sizes"][0]), max(hi, o["sizes"][1]))
                    if len(self.objects) in keep:
                        o["contours"][-1][2] = s
                elif cid == b"MINX" and size >= 72:               # oscale otrans orot cscale ctrans crot, 3 floats each
                    ref = struct.unpack_from(">18f", b, p + 4)
                    self.reference = (ref[9:12], ref[12:15])
                p += 4 + size

    def radius_info(self, o: dict) -> str:
        """What the model says about the size of an object's points."""
        size = f"point size {o['point_size']} px" if o["point_size"] > 0 else "no point size"
        if o["sizes"] is None:
            return f"{size}, no per-point sizes"
        return (f"{size}, per-point sizes on {o['sized']} of {o['n_points']} points "
                f"({o['sizes'][0]:g}..{o['sizes'][1]:g} px)")

    def offers(self) -> str:
        """What the `objects` param can name in this model, for an error."""
        lines = []
        for i, o in enumerate(self.objects, 1):
            kind = "scattered points" if o["scattered"] else "open contours" if o["open"] else "closed contours"
            text = f"{kind}, {o['n_contours']} contours, {o['n_points']} points"
            if o["z"] is not None:
                text += f", z {o['z'][0]:g}..{o['z'][1]:g}"
            if o["spanning"] and not o["scattered"]:
                text += f", {o['spanning']} contours span sections"
            if o["scattered"] or o["point_size"] > 0 or o["sizes"] is not None:
                text += f"; radius: {self.radius_info(o)}"
            lines.append(f"{i} {o['name']!r} ({text})")
        return f"{self.url} has objects: " + "; ".join(lines) if lines else f"{self.url} has no objects"


class _Drawn:
    axes: str = "zyx"
    access: str = "file"          # open_array reads the model whole (tens of MB); reads cost no bytes
    voxel_size_nm: dict[str, float] | None = None   # the raw's header has it; a model's pixel size is a display setting

    def __init__(self, model: _Model, numbers: list[int], draw: str, ids: str, radius: float | None) -> None:
        nx, ny, nz = model.dims
        self.shape: tuple[int, ...] = (nz, ny, nx)
        self._zscale = model.zscale
        self._instance = ids == "points"
        self._draw = draw
        self._objects = [model.objects[n - 1] for n in numbers]
        self.object_names: list[str] = [o["name"] for o in self._objects]
        self.drawn: list[str] = []                         # per object: "spheres", "fill" or "lines"
        centres: list[np.ndarray] = []
        radii: list[np.ndarray] = []
        inside = 0
        for n, o in zip(numbers, self._objects):
            what = f"object {n} {o['name']!r}"
            how = draw if draw != "auto" else "spheres" if o["scattered"] else "lines" if o["open"] else "fill"
            if not o["contours"]:
                raise ValueError(f"{what} has no contours. {model.offers()}")
            if o["scattered"] and how != "spheres":
                raise ValueError(f"{what} is scattered points, which have no line between them and no inside: "
                                 f"draw: {how} does not fit it; leave draw out (spheres). {model.offers()}")
            if ids == "points" and how != "spheres":
                raise ValueError(f"ids: points numbers spheres, one per point, but {what} would be drawn as {how}: "
                                 f"name only scattered-point objects, or set draw: spheres. {model.offers()}")
            pts = np.concatenate([c[0] for c in o["contours"]])
            inside += int(((pts[:, :2] >= 0).all(axis=1) & (pts[:, 0] < nx) & (pts[:, 1] < ny)
                           & (_section(pts[:, 2]) >= 0) & (_section(pts[:, 2]) < nz)).sum())
            if how == "spheres":
                if radius is not None:
                    r = np.full(len(pts), float(radius))
                else:
                    own = np.concatenate([np.full(len(c[0]), -1.0) if c[2] is None else c[2] for c in o["contours"]])
                    r = np.where(own >= 0, own, float(o["point_size"]))
                    if not (r > 0).all():
                        raise ValueError(f"{what}: {int((r <= 0).sum())} of its {len(r)} points have no radius in the "
                                         f"model ({model.radius_info(o)}): set the param radius (pixels) with the "
                                         f"reason for the value. {model.offers()}")
                centres.append(pts)
                radii.append(r)
            elif how == "fill":
                spans = [c[0][:, 2] for c in o["contours"] if (draw == "fill" or not c[1])
                         and len(c[0]) >= 3 and np.ptp(_section(c[0][:, 2]))]
                if spans:
                    raise ValueError(f"{what} has {len(spans)} contours that span sections (the first z "
                                     f"{spans[0].min():g}..{spans[0].max():g}), which have no inside on a section "
                                     f"to fill: draw: lines draws them. {model.offers()}")
            self.drawn.append(how)
        if radius is not None and "spheres" not in self.drawn:
            raise ValueError(f"param radius is set but no object of {numbers} is drawn as spheres ({self.drawn}); "
                             f"remove it. {model.offers()}")
        if not inside:
            raise ValueError(f"no point of objects {numbers} lies inside the volume (x, y, z = {model.dims}). "
                             f"{model.offers()}")
        self._centres = np.concatenate(centres) if centres else np.empty((0, 3))
        self._radii = np.concatenate(radii) if radii else np.empty(0)
        self.n_spheres: int = len(self._radii)
        self.dtype: np.dtype = np.dtype("uint8" if not self._instance else
                                        "uint16" if self.n_spheres <= 65535 else "uint32")
        self._fills: dict[int, list[list[np.ndarray]]] | None = None   # section -> per object, its polygons (x, y)
        self._z = self._y = self._x = np.empty(0, np.int64)            # the line voxels, sorted by z, y, x

    def _line(self, pts: np.ndarray, closed: bool) -> np.ndarray:
        """The voxels a contour's line passes through, as z * ny * nx + y * nx + x; each segment is sampled every
        half voxel of its longest extent."""
        nz, ny, nx = self.shape
        f = pts + (0.0, 0.0, 0.5)                          # voxel i covers [i, i + 1); a point on section k has z = k
        loop = closed or len(f) == 1
        a = f if loop else f[:-1]
        d = (np.roll(f, -1, axis=0) if loop else f[1:]) - a
        k = np.ceil(np.abs(d).max(axis=1) * 2).astype(np.int64) + 1     # samples per segment, ends included
        seg = np.repeat(np.arange(len(a)), k)
        t = (np.arange(k.sum()) - np.repeat(np.cumsum(k) - k, k)) / np.repeat(np.maximum(k - 1, 1), k)
        v = np.floor(a[seg] + d[seg] * t[:, None]).astype(np.int64)
        ok = ((v >= 0) & (v < (nx, ny, nz))).all(axis=1)
        return np.unique((v[ok, 2] * ny + v[ok, 1]) * nx + v[ok, 0])

    def _build(self) -> None:
        """Sort what is drawn by section: polygons to fill and the voxels of the lines."""
        nz, ny, nx = self.shape
        fills: dict[int, list[list[np.ndarray]]] = {}
        keys: list[np.ndarray] = []
        for o, how in zip(self._objects, self.drawn):
            if how == "spheres":
                continue
            group: dict[int, list[np.ndarray]] = {}
            for pts, flagged_open, _ in o["contours"]:
                if how == "fill" and (self._draw == "fill" or not flagged_open):
                    k = int(_section(pts[:1, 2])[0])
                    if len(pts) >= 3 and 0 <= k < nz:
                        group.setdefault(k, []).append(pts[:, :2])
                else:
                    keys.append(self._line(pts, not o["open"] and not flagged_open))
            for k, polys in group.items():
                fills.setdefault(k, []).append(polys)
        key = np.unique(np.concatenate(keys)) if keys else np.empty(0, np.int64)
        self._z, rest = np.divmod(key, ny * nx)
        self._y, self._x = np.divmod(rest, nx)
        self._fills = fills

    def _fill(self, block: np.ndarray, polys: list[np.ndarray], lo: int) -> None:
        """Even-odd fill of one object's contours on a section into rows lo.. of `block`: a pixel is 1 when its
        centre is inside an odd number of them."""
        a = np.concatenate(polys)
        b = np.concatenate([np.roll(p, -1, axis=0) for p in polys])
        j0 = max(lo, int(np.ceil(a[:, 1].min() - 0.5)))
        j1 = min(lo + block.shape[0], int(np.floor(a[:, 1].max() - 0.5)) + 1)
        i0 = max(0, int(np.ceil(a[:, 0].min() - 0.5)))
        i1 = min(block.shape[1], int(np.floor(a[:, 0].max() - 0.5)) + 1)
        if j0 >= j1 or i0 >= i1:
            return
        keep = (np.minimum(a[:, 1], b[:, 1]) < j1) & (np.maximum(a[:, 1], b[:, 1]) > j0)
        a, b = a[keep], b[keep]
        yc = np.arange(j0, j1)[:, None] + 0.5                              # pixel-centre rows
        ri, ei = np.nonzero((a[:, 1] <= yc) != (b[:, 1] <= yc))            # edges crossing each row
        xc = a[ei, 0] + (yc[ri, 0] - a[ei, 1]) * (b[ei, 0] - a[ei, 0]) / (b[ei, 1] - a[ei, 1])
        w = i1 - i0
        first = np.clip(np.ceil(xc - 0.5).astype(np.int64) - i0, 0, w)     # first pixel centre right of the edge
        count = np.bincount(ri * (w + 1) + first, minlength=(j1 - j0) * (w + 1)).reshape(j1 - j0, w + 1)
        inside = (np.cumsum(count, axis=1)[:, :w] & 1).astype(bool)
        block[j0 - lo:j1 - lo, i0:i1][inside] = 1

    def _spheres(self, block: np.ndarray, k: int, lo: int) -> None:
        """The discs in which section k cuts the spheres, into rows lo.. of `block`. A pixel is inside when its
        centre is; with ids, a pixel inside several spheres takes the id of the nearest centre."""
        hi, nx = lo + block.shape[0], block.shape[1]
        c, r = self._centres, self._radii
        dz = (k - c[:, 2]) * self._zscale                  # z in pixels of x and y, as 3dmod draws a sphere
        rho2 = r * r - dz * dz
        hit = np.nonzero((rho2 >= 0) & (c[:, 1] + r >= lo) & (c[:, 1] - r <= hi))[0]
        near = np.full(block.shape, np.inf) if self._instance else None
        for i in hit:
            x, y, rho = c[i, 0], c[i, 1], np.sqrt(rho2[i])
            j0, j1 = max(lo, int(np.ceil(y - rho - 0.5))), min(hi, int(np.floor(y + rho - 0.5)) + 1)
            i0, i1 = max(0, int(np.ceil(x - rho - 0.5))), min(nx, int(np.floor(x + rho - 0.5)) + 1)
            if j0 >= j1 or i0 >= i1:
                continue
            d2 = (np.arange(j0, j1)[:, None] + 0.5 - y) ** 2 + (np.arange(i0, i1) + 0.5 - x) ** 2
            inside = d2 <= rho2[i]
            view = block[j0 - lo:j1 - lo, i0:i1]
            if near is None:
                view[inside] = 1
            else:
                d3 = d2 + dz[i] ** 2
                nearest = near[j0 - lo:j1 - lo, i0:i1]
                inside &= d3 < nearest
                nearest[inside] = d3[inside]
                view[inside] = i + 1
        # a sphere smaller than a voxel still marks the voxel its centre is in
        for i in np.nonzero((_section(c[:, 2]) == k) & (c[:, 1] >= lo) & (c[:, 1] < hi)
                            & (c[:, 0] >= 0) & (c[:, 0] < nx))[0]:
            j, col = int(c[i, 1]) - lo, int(c[i, 0])
            if not block[j, col]:
                block[j, col] = i + 1 if self._instance else 1

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        nz, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        if isinstance(z, slice):
            planes = [self.read({"z": k, "y": y, "x": x}) for k in range(nz)[z]]
            return np.stack(planes) if planes else np.empty((0, ny, nx), self.dtype)[:, y, x]
        k, rows = range(nz)[z], range(ny)[y]
        if isinstance(rows, int):
            return self.read({"z": k, "y": slice(rows, rows + 1), "x": x})[0]
        if not rows:
            return np.empty((0, nx), self.dtype)[:, x]
        if self._fills is None:
            self._build()
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        block = np.zeros((hi - lo, nx), self.dtype)
        for polys in self._fills.get(k, ()):
            self._fill(block, polys, lo)
        a, b = np.searchsorted(self._z, [k, k + 1])               # this section's line voxels, sorted by row
        a, b = a + np.searchsorted(self._y[a:b], [lo, hi])
        block[self._y[a:b] - lo, self._x[a:b]] = 1
        if self.n_spheres:
            self._spheres(block, k, lo)
        return block[np.asarray(rows) - lo][:, x]


def _numbers(param: object, n_objects: int) -> list[int] | None:
    """The `objects` param as sorted object numbers, or None when it is not numbers of this model."""
    numbers: set[int] = set()
    for part in str(param).split(","):
        ends = [e.strip() for e in part.split("-")]
        if len(ends) > 2 or not all(e.isascii() and e.isdigit() for e in ends):
            return None
        first, last = int(ends[0]), int(ends[-1])
        if not 1 <= first <= last <= n_objects:
            return None
        numbers.update(range(first, last + 1))
    return sorted(numbers)


def _check_reference(model: _Model, mrc: _Mrc) -> None:
    """Refuse a model whose image reference (MINX) is not this volume's pixel spacing and origin: 3dmod would
    scale or shift such a model when it loads it on the volume, and its points are not voxel indices of it."""
    if model.reference is None or mrc.spacing is None:
        return
    cscale, ctrans = model.reference
    same = all(abs(s / p - 1) < 1e-3 and abs(t + o) < 0.5 * p
               for s, t, p, o in zip(cscale, ctrans, mrc.spacing, mrc.origin))
    if not same:                                           # also when a value is not a number
        raise ValueError(f"{model.url} was saved on an image of pixel spacing {tuple(cscale)} and origin "
                         f"{tuple(-t for t in ctrans)} (its MINX chunk), but {mrc.url} has pixel spacing "
                         f"{mrc.spacing} and origin {mrc.origin}: the volume was binned, trimmed or shifted "
                         f"since, or is another one, and the model's points are not its voxel indices")


def open_array(src: Source, io: IO) -> Array:
    draw, ids, radius = src.params.get("draw", "auto"), src.params.get("ids", "mask"), src.params.get("radius")
    if draw not in DRAW:
        raise ValueError(f"param draw must be one of {DRAW} or absent, got {draw!r}")
    if ids not in IDS:
        raise ValueError(f"param ids must be one of {IDS} or absent, got {ids!r}")
    if radius is not None and (isinstance(radius, bool) or not isinstance(radius, (int, float))
                               or not 0 < radius < float("inf")):
        raise ValueError(f"param radius must be a sphere radius in pixels, a number above 0, got {radius!r}")
    models: list[tuple[str, bytes, BinaryIO]] = []
    grids: list[_Mrc] = []
    for url in src.urls:
        fh = io.open(url)
        head = fh.read(1024)
        if head[:4] == b"IMOD":
            models.append((url, head, fh))
        else:
            grids.append(_Mrc(head, url))
    if len(models) != 1 or len(grids) != 1:
        raise ValueError(f"urls must hold one IMOD model and the MRC file of the volume it belongs to (read for "
                         f"its header: the grid); got {len(models)} models and {len(grids)} other files")
    url, head, fh = models[0]
    if len(head) < HEADER or head[:8] != MAGIC:
        raise ValueError(f"{url}: not an IMOD V1.2 binary model: first bytes {head[:8]!r}")
    (n_objects,) = struct.unpack_from(">i", head, 148)
    param = src.params.get("objects")
    numbers = None if param is None or isinstance(param, bool) else _numbers(param, n_objects)
    fh.seek(0)
    model = _Model(fh.read(), url, set(numbers or ()))
    if numbers is None or numbers[-1] > len(model.objects):
        got = "it is missing" if param is None else f"got {param!r}"
        raise ValueError(f"param objects must name objects of the model by their 1-based numbers, separated by "
                         f"commas, a run as first-last ('1' or '5,7-19,21'); {got}. {model.offers()}")
    mrc = grids[0]
    if model.flipped:
        raise ValueError(f"{url} has the flipped-y/z flag: its points are in a view with y and z swapped, which "
                         f"this snippet does not read (imod-model-mrc-grid-krokicki-272 draws such a model as lines)")
    if model.dims != mrc.dims:
        raise ValueError(f"{url} was drawn on an image of x, y, z = {model.dims}, but {mrc.url} is {mrc.dims}: "
                         f"this is not the volume of that model, or it was binned or trimmed since")
    _check_reference(model, mrc)
    return _Drawn(model, numbers, draw, ids, None if radius is None else float(radius))
