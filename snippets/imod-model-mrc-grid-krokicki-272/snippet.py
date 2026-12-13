"""Objects of IMOD binary models (.mod) as lines on the grid of the MRC tomogram they belong to.

The label of a tomogram whose membranes (or other thin structures) were traced in 3dmod. `urls` hold the model,
or several models of one tomogram, and the tomogram's MRC file, of which only the 1024-byte header is read: it
gives the grid, and with the model's header it says how the model's coordinates lie in the file. A model saved
while 3dmod showed the volume with y and z flipped (model flag bit 16) has its points in that view; this snippet
puts them back, on a tomogram stored as the model saw it (thickness along the file's y) and on one rotated by
-90 degrees about x afterwards (clip rotx, trimvol -rx). README.md has the conventions and how they were checked.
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
TOMOGRAMS = ("unrotated", "rotated")              # values of the `tomogram` param


def _mrc_grid(h: bytes, url: str) -> tuple[int, int, int]:
    """(nx, ny, nz) from an MRC header."""
    if len(h) < 1024:
        raise ValueError(f"{url}: {len(h)} bytes, too short for an MRC header")
    order = ">" if h[212] == 0x11 else "<"                         # MACHST: 0x44 little, 0x11 big
    nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
    maps = struct.unpack_from(order + "3i", h, 64)
    if min(nx, ny, nz) < 1 or not 0 <= mode <= 127:
        raise ValueError(f"{url}: not an MRC header (n = {nx, ny, nz}, mode = {mode}) and not an IMOD model "
                         f"(first bytes {h[:8]!r})")
    if maps != (1, 2, 3):
        raise ValueError(f"{url}: unsupported axis order mapc/mapr/maps = {maps}, only 1 2 3")
    return nx, ny, nz


class _Model:
    """One model file: its header at open, its objects when they are asked for."""

    def __init__(self, fh: BinaryIO, url: str, head: bytes) -> None:
        self._fh, self.url = fh, url
        nx, ny, nz, nobj, flags = struct.unpack_from(">4iI", head, 136)
        if min(nx, ny, nz) < 1:
            raise ValueError(f"{url}: bad IMOD model header: image dims x, y, z = {nx, ny, nz}")
        self.dims: tuple[int, int, int] = (nx, ny, nz)
        self.n_objects: int = nobj
        self.flipped: bool = bool(flags & MODEL_FLIPYZ)
        self._objects: list[dict] | None = None

    def objects(self) -> list[dict]:
        """Every object in file order: name, open, scattered, contours [(points n x 3, closed)]. Reads the file."""
        if self._objects is not None:
            return self._objects
        self._fh.seek(0)
        b = self._fh.read()
        objs: list[dict] = []
        p = HEADER
        while p + 4 <= len(b):
            cid = b[p:p + 4]
            p += 4
            if cid == b"IEOF":
                break
            if cid == b"OBJT":                                    # name[64] extra[64] contsize flags ... (176 bytes)
                (oflags,) = struct.unpack_from(">I", b, p + 132)
                objs.append({"name": b[p:p + 64].split(b"\0")[0].decode("latin-1"), "open": bool(oflags & OBJ_OPEN),
                             "scattered": bool(oflags & OBJ_SCATTERED), "contours": []})
                p += 176
            elif cid == b"CONT":                                  # psize flags time surf, then psize * (x, y, z)
                psize, cflags = struct.unpack_from(">iI", b, p)
                p += 16
                if psize < 0 or p + 12 * psize > len(b) or not objs:
                    raise ValueError(f"{self.url}: damaged IMOD model: contour of {psize} points at byte {p - 20}")
                if psize:
                    pts = np.frombuffer(b, ">f4", 3 * psize, p).reshape(psize, 3).astype(np.float64)
                    objs[-1]["contours"].append((pts, not objs[-1]["open"] and not cflags & CONT_OPEN))
                p += 12 * psize
            elif cid == b"MESH":                                  # vsize lsize flag time surf, vertices, index list
                vsize, lsize = struct.unpack_from(">2i", b, p)
                p += 16 + 12 * vsize + 4 * lsize
            else:                                                 # every other chunk: id, byte count, data
                (size,) = struct.unpack_from(">i", b, p)
                if size < 0:
                    raise ValueError(f"{self.url}: bad IMOD chunk {cid!r} at byte {p - 4}: size {size}")
                p += 4 + size
        self._objects = objs
        return objs

    def offers(self) -> str:
        """What the `objects` param can name in this model, for an error."""
        lines = []
        for i, o in enumerate(self.objects(), 1):
            kind = "scattered points" if o["scattered"] else "open contours" if o["open"] else "closed contours"
            n = sum(len(pts) for pts, _ in o["contours"])
            z = [pts[:, 2] for pts, _ in o["contours"]]
            span = f", stored z {min(v.min() for v in z):g}..{max(v.max() for v in z):g}" if z else ""
            lines.append(f"{i} {o['name']!r} ({kind}, {len(o['contours'])} contours, {n} points{span})")
        return f"{self.url} has objects: " + "; ".join(lines) if lines else f"{self.url} has no objects"


class _Lines:
    axes: str = "zyx"
    access: str = "file"          # the first read reads every model whole (up to tens of MB); later reads cost nothing
    dtype: np.dtype = np.dtype("uint8")
    voxel_size_nm: dict[str, float] | None = None   # the raw's header has it; a model's pixel size is a display setting

    def __init__(self, models: list[_Model], numbers: list[list[int]], grid: tuple[int, int, int],
                 layouts: list[str]) -> None:
        nx, ny, nz = grid
        self.shape: tuple[int, ...] = (nz, ny, nx)
        self.layouts: list[str] = layouts                  # per model: "same", "flipped" or "flipped-rotated"
        self.object_names: list[str] | None = None         # set by the first read
        self._models, self._numbers = models, numbers
        self._z: np.ndarray | None = None                  # the line voxels, sorted by z
        self._y: np.ndarray | None = None
        self._x: np.ndarray | None = None

    def _to_file(self, pts: np.ndarray, layout: str, dims: tuple[int, int, int]) -> np.ndarray:
        """Model points (x, y, z) as continuous file coordinates (x, y, z): voxel i covers [i, i + 1)."""
        x, y, z = pts[:, 0], pts[:, 1], pts[:, 2]
        if layout == "same":                               # a point on section k has z = k (IMOD rounds z + 0.5)
            return np.column_stack([x, y, np.floor(z + 0.5) + 0.5])
        # the flipped view's section: stored as k or as k + 0.5, and after 3dmod transformed it a little under
        # (407.99982 for 408), so k is taken from [k - 0.25, k + 0.75)
        row = np.floor(z + 0.25)
        if layout == "flipped":                            # the view's y is the file's z, its section the file's y
            return np.column_stack([x, row + 0.5, y])
        return np.column_stack([x, y, dims[2] - 1 - row + 0.5])   # and the file was turned by -90 degrees about x

    def _build(self) -> None:
        nz, ny, nx = self.shape
        names: list[str] = []
        keys: list[np.ndarray] = []
        for model, numbers, layout in zip(self._models, self._numbers, self.layouts):
            objs = model.objects()
            for n in numbers:
                if not 1 <= n <= len(objs):
                    raise ValueError(f"object {n} is not in the model. {model.offers()}")
                o = objs[n - 1]
                if o["scattered"]:
                    raise ValueError(f"object {n} {o['name']!r} is scattered points, not contours. {model.offers()}")
                if not o["contours"]:
                    raise ValueError(f"object {n} {o['name']!r} has no contours. {model.offers()}")
                names.append(o["name"])
                for pts, closed in o["contours"]:
                    f = self._to_file(pts, layout, model.dims)
                    a = f if closed or len(f) == 1 else f[:-1]
                    d = (np.roll(f, -1, axis=0) if closed or len(f) == 1 else f[1:]) - a
                    k = np.ceil(np.abs(d).max(axis=1) * 2).astype(np.int64) + 1     # samples per segment, ends included
                    seg = np.repeat(np.arange(len(a)), k)
                    t = (np.arange(k.sum()) - np.repeat(np.cumsum(k) - k, k)) / np.repeat(np.maximum(k - 1, 1), k)
                    v = np.floor(a[seg] + d[seg] * t[:, None]).astype(np.int64)
                    ok = ((v >= 0) & (v < (nx, ny, nz))).all(axis=1)
                    keys.append(np.unique((v[ok, 2] * ny + v[ok, 1]) * nx + v[ok, 0]))
        key = np.unique(np.concatenate(keys)) if keys else np.empty(0, np.int64)
        if not len(key):
            raise ValueError(f"no contour of objects {self._numbers} passes through the tomogram "
                             f"(zyx {list(self.shape)}); layouts {self.layouts}")
        self._z, rest = np.divmod(key, ny * nx)
        self._y, self._x = np.divmod(rest, nx)
        self.object_names = names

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
        if self._z is None:
            self._build()
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        a, b = np.searchsorted(self._z, [k, k + 1])               # this plane's voxels, sorted by row
        a, b = a + np.searchsorted(self._y[a:b], [lo, hi])
        block = np.zeros((hi - lo, nx), self.dtype)
        block[self._y[a:b] - lo, self._x[a:b]] = 1
        return block[np.asarray(rows) - lo][:, x]


def _numbers(param: object, models: list[_Model]) -> list[list[int]]:
    """The `objects` param as one list of object numbers per model."""
    def offers() -> str:
        return " ".join(m.offers() + "." for m in models)

    if param is None:
        raise ValueError("param objects is required: the 1-based numbers of the objects to draw, e.g. '1,2'. " + offers())
    groups = str(param).split(";")
    if not all(n.strip().isdigit() for g in groups for n in g.split(",")):
        raise ValueError(f"param objects must be 1-based object numbers separated by commas, with ';' between "
                         f"the lists of several models, got {param!r}. " + offers())
    if len(groups) == 1:
        groups = groups * len(models)
    if len(groups) != len(models):
        raise ValueError(f"param objects {param!r} has {len(groups)} lists for {len(models)} models; give one list "
                         f"for all of them or one per model in url order. " + offers())
    numbers = [[int(n) for n in g.split(",")] for g in groups]
    if any(not 1 <= n <= m.n_objects for m, g in zip(models, numbers) for n in g):
        raise ValueError(f"param objects {param!r} names an object that is not in its model. " + offers())
    return numbers


def _layout(model: _Model, grid: tuple[int, int, int], tomogram: str | None, mrc_url: str) -> str:
    """How a model's points lie in the MRC file: "same", "flipped" or "flipped-rotated"."""
    mx, my, mz = model.dims
    if not model.flipped:
        if tomogram is not None:
            raise ValueError(f"tomogram: {tomogram} is set but {model.url} does not have the flipped-y/z flag, so "
                             f"its points are the file's; remove the param")
        if grid != model.dims:
            raise ValueError(f"{model.url} was drawn on an image of x, y, z = {model.dims}, but {mrc_url} is "
                             f"{grid}: this is not the tomogram of that model, or it was binned or trimmed since")
        return "same"
    fits = [t for t, dims in zip(TOMOGRAMS, ((mx, mz, my), (mx, my, mz))) if grid == dims]
    if not fits:
        raise ValueError(f"{model.url} has the flipped-y/z flag and image dims x, y, z = {model.dims}: it fits a "
                         f"tomogram of x, y, z = {(mx, mz, my)} (as the model saw it, thickness along y) or "
                         f"{(mx, my, mz)} (rotated by -90 degrees about x since), but {mrc_url} is {grid}")
    if tomogram is None and len(fits) == 2:
        raise ValueError(f"{model.url} has the flipped-y/z flag and its image has as many rows as sections "
                         f"({my}), so the shapes do not say how {mrc_url} is stored: set tomogram to one of "
                         f"{TOMOGRAMS} (unrotated: as the reconstruction wrote it, thickness along the file's y; "
                         f"rotated: turned by -90 degrees about x since, e.g. clip rotx or trimvol -rx, as the "
                         f"file's last header label would say)")
    if tomogram is not None and tomogram not in fits:
        raise ValueError(f"tomogram: {tomogram} does not fit: {model.url} has image dims x, y, z = {model.dims} "
                         f"and {mrc_url} is {grid}, which is {fits[0]}; remove the param")
    return "flipped" if (tomogram or fits[0]) == "unrotated" else "flipped-rotated"


def open_array(src: Source, io: IO) -> Array:
    tomogram: str | None = src.params.get("tomogram")
    if tomogram is not None and tomogram not in TOMOGRAMS:
        raise ValueError(f"param tomogram must be one of {TOMOGRAMS} or absent, got {tomogram!r}")
    models: list[_Model] = []
    grids: list[tuple[tuple[int, int, int], str]] = []
    for url in src.urls:
        fh = io.open(url)
        head = fh.read(1024)
        if head[:4] == b"IMOD":
            if head[:8] != MAGIC or len(head) < HEADER:
                raise ValueError(f"{url}: not an IMOD V1.2 binary model: first bytes {head[:8]!r}")
            models.append(_Model(fh, url, head))
        else:
            grids.append((_mrc_grid(head, url), url))
    if not models or len(grids) != 1:
        raise ValueError(f"urls must hold the IMOD model(s) of one tomogram and that tomogram's MRC file (read for "
                         f"its header: the grid); got {len(models)} models and {len(grids)} other files")
    grid, mrc_url = grids[0]
    numbers = _numbers(src.params.get("objects"), models)
    return _Lines(models, numbers, grid, [_layout(m, grid, tomogram, mrc_url) for m in models])
