"""A label only: binary mask TIFFs that were rasterised from OBJ surface meshes and cropped to them, placed on
the grid of the TIFF stack the meshes were drawn in, as one `zyx` label holding the masks' own values.

`urls`, in any order: one image TIFF (the grid: read for its sizes and its ImageJ calibration, never a pixel)
and, for every mask TIFF, the OBJ it was rasterised from. A mask and its mesh are paired by file name (`_key`);
the image is the one TIFF that no mesh pairs with.

A mask is the voxelisation of its mesh's axis-aligned bounding box at the mask's own voxel size s (its ImageJ
header), x the column, y the row, z the page: mask voxel (k, j, i) is the mesh's inside test at

    (x, y, z) = bounding box minimum + ((i + 0.5) sx, (j + 0.5) sy, (k + 0.5) sz)

so it covers [min + s i, min + s (i + 1)) on each axis. Mesh coordinates are in the mask's unit, from the corner
of the image's first voxel. Image voxel (z, y, x) has its centre at ((x + 0.5) vx, (y + 0.5) vy, (z + 0.5) vz)
and takes the value of the mask voxel that covers it (nearest neighbour; the largest value where masks overlap;
0 where none covers it). v is the image's ImageJ calibration, or `voxel_um` where the meshes were drawn with
another one. `flip` mirrors the mesh frame about the image's extent on the axes it names.

`open_array` reads the image's and the masks' headers and every OBJ whole (the bounding box is nowhere but in the
vertices); `read` reads, of each mask, the rows of the pages under the region it is asked for.
"""
import math
import re
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")    # TIFF and BigTIFF, little and big endian
UNIT_UM = {"nm": 1e-3, "nanometer": 1e-3, "um": 1.0, "µm": 1.0, "μm": 1.0, "\\u00B5m": 1.0, "micron": 1.0,
           "microns": 1.0, "micrometer": 1.0, "mm": 1e3}
OBJ_CHUNK = 8 << 20         # an OBJ is read through in pieces of this size: only its bounding box is kept
FIT = 1e-3                  # slack, in mask voxels, of the test that a mask is its mesh's bounding box
Index = int | slice


def _open(io: IO, url: str) -> BinaryIO:
    """A seekable file: by range, or staged whole where ranges will not do (a deflated zip member)."""
    try:
        return io.open(url)
    except NeedsFetch:
        return open(io.fetch(url), "rb")


def _key(url: str) -> str:
    """What pairs a mask with its mesh: the file name without its extension and without a voxel size suffix
    (`_7um`, `_4um`), lower case, letters and digits only. SM8_LL.tif and SM8_LL.obj, REN972_LL_7um.tif and
    REN972_LL.obj, EH3822LU_4um.tif and EH3822_LU.obj all pair."""
    name = re.sub(r"%[0-9A-Fa-f]{2}", " ", url.rsplit("/", 1)[-1].rsplit("::", 1)[-1])
    stem = name.rsplit(".", 1)[0].lower()
    return re.sub(r"[^a-z0-9]", "", re.sub(r"_?\d+um$", "", stem))


class _Tiff:
    """What a TIFF stack's header says: sizes on z, y, x, dtype, voxel size in um where ImageJ states it, and
    where its pixels start when they are stored uncompressed in one piece."""

    def __init__(self, f: BinaryIO, url: str):
        self.url = url
        f.seek(0)
        with tifffile.TiffFile(f) as tif:
            s = tif.series[0]
            self.layout = f"tifffile axes {s.axes!r} {tuple(s.shape)} {s.dtype}"
            sizes: dict[str, int] = {}
            for letter, n in zip(s.axes, s.shape):
                a = {"Y": "y", "X": "x", "C": "c", "S": "c"}.get(letter, "z")
                if a == "z" and n == 1:
                    continue
                if a in sizes:
                    raise ValueError(f"{url}: {self.layout}: more than one axis longer than 1 beside y, x and "
                                     "channels; this snippet takes a stack of pages over one axis (z, or the "
                                     "frames of an ImageJ stack whose frames are z steps)")
                sizes[a] = int(n)
            self.channels = sizes.get("c", 1)
            self.shape = (sizes.get("z", 1), sizes["y"], sizes["x"])
            self.dtype = np.dtype(s.dtype).newbyteorder(tif.byteorder)
            self.pages = len(s.pages)
            # where page k, row j starts: offset + ((k * ny + j) * nx) * itemsize, when stored in one piece
            self.offset = s.dataoffset if tif.pages[0].compression == 1 and self.channels == 1 else None
            if self.offset is not None and self.offset + int(np.prod(self.shape)) * self.dtype.itemsize > f.seek(0, 2):
                self.offset = None
            self.um: dict[str, float] = {}
            meta = tif.imagej_metadata or {}
            unit = meta.get("unit")
            if tif.is_imagej and unit in UNIT_UM:
                tags = tif.pages[0].tags
                for a, tag in (("y", "YResolution"), ("x", "XResolution")):
                    num, den = tags[tag].value if tag in tags else (0, 0)
                    if num and den:
                        self.um[a] = den / num * UNIT_UM[unit]
                if meta.get("spacing"):
                    self.um["z"] = float(meta["spacing"]) * UNIT_UM[unit]
            self.says = (f"ImageJ unit {unit!r}, spacing {meta.get('spacing')!r}, voxel "
                         f"{ {a: round(self.um[a], 4) for a in 'zyx' if a in self.um} } um") if tif.is_imagej \
                else "no ImageJ metadata"

    def __str__(self) -> str:
        return f"{self.url}: a TIFF, zyx {list(self.shape)} {self.dtype.name}, {self.says}"


def _bounds(f: BinaryIO, url: str) -> tuple[np.ndarray, np.ndarray, int]:
    """(minimum, maximum, count) of the `v x y z` lines of an OBJ text file, each as (x, y, z)."""
    f.seek(0)
    head = f.read(512)
    if b"\0" in head or not head.strip():
        raise ValueError(f"{url}: neither a TIFF nor OBJ text (first bytes {head[:8]!r})")
    f.seek(0)
    lo, hi, count, rest = np.full(3, np.inf), np.full(3, -np.inf), 0, b""
    while True:
        piece = f.read(OBJ_CHUNK)
        data = rest + piece
        if piece:                       # keep the unfinished last line for the next piece
            cut = data.rfind(b"\n") + 1
            data, rest = data[:cut], data[cut:]
        lines = [line.rstrip(b"\r") for line in data.split(b"\n") if line[:2] in (b"v ", b"v\t")]
        if lines:
            try:
                xyz = np.loadtxt(lines, dtype=np.float64, usecols=(1, 2, 3), ndmin=2, comments=None)
            except (ValueError, IndexError) as e:
                raise ValueError(f"{url}: a vertex line that is not `v x y z` in numbers ({e}); it has e.g. "
                                 f"{lines[0][:60]!r}") from None
            if not np.isfinite(xyz).all():
                raise ValueError(f"{url}: a vertex that is not finite")
            lo, hi, count = np.minimum(lo, xyz.min(0)), np.maximum(hi, xyz.max(0)), count + len(xyz)
        if not piece:
            break
    if not count:
        raise ValueError(f"{url}: no `v x y z` line: not an OBJ mesh (it starts {head[:60]!r})")
    return lo, hi, count


class _Mask:
    """One mask TIFF and where it lies: `origin` is its mesh's bounding box minimum and `voxel` its own voxel
    size, both (z, y, x) in um."""

    def __init__(self, io: IO, tiff: _Tiff, origin: tuple[float, ...]):
        self.io, self.url, self.shape, self.dtype, self.offset = io, tiff.url, tiff.shape, tiff.dtype, tiff.offset
        self.voxel = tuple(tiff.um[a] for a in "zyx")
        self.origin = origin

    def rows(self, pages: list[int], j0: int, j1: int) -> np.ndarray:
        """Rows [j0, j1) of the given pages, as (page, row, column): nothing else of the file is read when its
        pixels are stored uncompressed in one piece, whole pages otherwise."""
        nz, ny, nx = self.shape
        out = np.empty((len(pages), j1 - j0, nx), self.dtype.newbyteorder("="))
        f = _open(self.io, self.url)
        try:
            if self.offset is not None:
                for n, k in enumerate(pages):
                    f.seek(self.offset + ((k * ny + j0) * nx) * self.dtype.itemsize)
                    data = f.read((j1 - j0) * nx * self.dtype.itemsize)
                    out[n] = np.frombuffer(data, self.dtype).reshape(j1 - j0, nx)
            else:
                with tifffile.TiffFile(f) as tif:
                    for n, k in enumerate(pages):
                        out[n] = tif.asarray(key=k, series=0).reshape(ny, nx)[j0:j1]
        finally:
            f.close()
        return out


class _Placed:
    axes = "zyx"
    access = "plane"            # a plane costs the rows of one page of each mask under it

    def __init__(self, shape: tuple[int, int, int], voxel_size_nm: dict[str, float] | None,
                 centres: list[np.ndarray], masks: list[_Mask]):
        self.shape, self.voxel_size_nm, self.centres, self.masks = shape, voxel_size_nm, centres, masks
        self.dtype = masks[0].dtype.newbyteorder("=")

    def read(self, region: dict[str, Index]) -> np.ndarray:
        idx = [region.get(a, slice(None)) for a in "zyx"]
        spans = []
        for a, n, r in zip("zyx", self.shape, idx):
            if isinstance(r, slice):
                spans.append(np.arange(n)[r])
            else:
                if not -n <= r < n:
                    raise IndexError(f"{a} index {r} out of range for {n}")
                spans.append(np.array([r % n]))
        out = np.zeros(tuple(len(s) for s in spans), self.dtype)
        if out.size:
            um = [c[s] for c, s in zip(self.centres, spans)]      # the centres of the voxels asked for, in the mesh frame
            for m in self.masks:
                here, there = [], []        # per axis: which of the voxels asked for the mask covers, and its own index
                for a in range(3):
                    i = np.floor((um[a] - m.origin[a]) / m.voxel[a]).astype(np.int64)
                    ok = np.flatnonzero((i >= 0) & (i < m.shape[a]))
                    here.append(ok)
                    there.append(i[ok])
                if not all(len(h) for h in here):
                    continue
                pages = np.unique(there[0])
                j0, j1 = int(there[1].min()), int(there[1].max()) + 1
                box = m.rows(pages.tolist(), j0, j1)
                part = box[np.ix_(np.searchsorted(pages, there[0]), there[1] - j0, there[2])]
                at = np.ix_(*here)
                out[at] = np.maximum(out[at], part)
        return out[tuple(slice(None) if isinstance(r, slice) else 0 for r in idx)]


def _voxel(image: _Tiff, given: object) -> list[float]:
    """The image's voxel size (z, y, x) in um in the meshes' frame: its header's, or params.voxel_um's entries."""
    ok = given is None or (isinstance(given, (list, tuple)) and len(given) == 3 and all(
        v is None or (isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < math.inf) for v in given))
    if not ok:
        raise ValueError(f"params.voxel_um {given!r} must be [z, y, x]: three entries, each a positive number of "
                         f"um or null for what the image states. {image}")
    voxel = [image.um.get(a) if given is None or given[n] is None else float(given[n]) for n, a in enumerate("zyx")]
    missing = [a for a, v in zip("zyx", voxel) if v is None]
    if missing:
        raise ValueError(f"the image does not state its voxel size on {', '.join(missing)}, and meshes are placed "
                         "by it: set params.voxel_um to [z, y, x] in um, null where the image's own is meant, "
                         f"from the dataset's description (with a reason in the binding). {image}")
    return voxel


def open_array(src: Source, io: IO) -> Array:
    flip = src.params.get("flip") or ""
    if not isinstance(flip, str) or set(flip) - set("zyx") or len(set(flip)) != len(flip):
        raise ValueError(f"params.flip {flip!r} must be letters of 'zyx', each at most once: the axes on which "
                         "the mesh frame is mirrored about the image's extent ('' or left out: none)")
    tiffs: dict[str, list[_Tiff]] = {}
    meshes: dict[str, list[tuple[str, np.ndarray, np.ndarray]]] = {}
    seen = []
    for url in src.urls:
        f = _open(io, url)
        try:
            if f.read(4) in TIFF_MAGIC:
                t = _Tiff(f, url)
                tiffs.setdefault(_key(url), []).append(t)
                seen.append(f"{t} (name key {_key(url)!r})")
            else:
                lo, hi, count = _bounds(f, url)
                meshes.setdefault(_key(url), []).append((url, lo, hi))
                seen.append(f"{url}: an OBJ, {count} vertices, x {lo[0]:.1f}..{hi[0]:.1f}, y {lo[1]:.1f}.."
                            f"{hi[1]:.1f}, z {lo[2]:.1f}..{hi[2]:.1f} (name key {_key(url)!r})")
        finally:
            f.close()
    alone = [k for k in tiffs if k not in meshes]
    if (len(alone) != 1 or len(tiffs) < 2 or set(meshes) - set(tiffs)
            or any(len(v) != 1 for v in list(tiffs.values()) + list(meshes.values()))):
        raise ValueError("urls must be one image TIFF (the grid) and, for every mask TIFF, the OBJ mesh it was "
                         "rasterised from; a mask and its mesh have the same name key (the file name without "
                         "extension and `_<n>um` suffix, letters and digits only) and the image is the one TIFF "
                         "that no mesh pairs with. Got " + "; ".join(seen))
    image = tiffs[alone[0]][0]
    voxel = _voxel(image, src.params.get("voxel_um"))
    extent = [n * v for n, v in zip(image.shape, voxel)]
    masks, dtypes = [], set()
    for key in sorted(meshes):
        t, (url, lo, hi) = tiffs[key][0], meshes[key][0]
        if t.channels != 1 or t.dtype.kind not in "biu":
            raise ValueError(f"{t}: {t.layout}; a mask is one integer or boolean value per voxel")
        if set(t.um) != set("zyx"):
            raise ValueError(f"{t}: the mask does not state its voxel size on z, y and x, which places it")
        origin, top, size = lo[::-1], hi[::-1], [t.um[a] for a in "zyx"]       # (z, y, x)
        want = [(top[a] - origin[a]) / size[a] for a in range(3)]
        if not all(w - FIT <= n <= w + 1 + FIT for w, n in zip(want, t.shape)):
            raise ValueError(f"{t} is not the bounding box of {url} at its voxel size: the mesh spans "
                             f"{[round(float(w), 2) for w in want]} voxels on z, y, x (x {lo[0]:.1f}..{hi[0]:.1f}, "
                             f"y {lo[1]:.1f}..{hi[1]:.1f}, z {lo[2]:.1f}..{hi[2]:.1f} um), which rounds up to "
                             f"{[math.ceil(w) for w in want]}, not {list(t.shape)}. The mask was not rasterised "
                             "from this mesh, or not cropped to it, and nothing else says where it lies")
        if any(origin[a] < -size[a] or top[a] > extent[a] + size[a] for a in range(3)):
            raise ValueError(f"{url} leaves the image: the mesh spans z {lo[2]:.1f}..{hi[2]:.1f}, y {lo[1]:.1f}.."
                             f"{hi[1]:.1f}, x {lo[0]:.1f}..{hi[0]:.1f} um and the image 0..{extent[0]:.1f}, "
                             f"0..{extent[1]:.1f}, 0..{extent[2]:.1f} um at a voxel of {voxel} um (z, y, x; "
                             f"params.voxel_um {src.params.get('voxel_um')!r}). {image}. The mesh was not drawn in "
                             "this image, or with another voxel size (params.voxel_um)")
        masks.append(_Mask(io, t, tuple(float(v) for v in origin)))
        dtypes.add(t.dtype.name)
    if len(dtypes) != 1:
        raise ValueError(f"the masks are of different types {sorted(dtypes)}; one label holds one type")
    centres = []
    for a, (n, v) in enumerate(zip(image.shape, voxel)):
        c = (np.arange(n) + 0.5) * v
        centres.append(n * v - c if "zyx"[a] in flip else c)
    stated = {a: image.um[a] * 1e3 for a in "zyx"} if set(image.um) == set("zyx") else None
    return _Placed(image.shape, stated, centres, masks)
