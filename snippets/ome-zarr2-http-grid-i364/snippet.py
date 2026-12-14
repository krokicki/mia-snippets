"""One resolution level of an OME-Zarr v2 image (NGFF multiscales) at a plain HTTP(S) URL, optionally presented on
the voxel grid of another level array.

The URL is a level array's directory or its `.zarray` object (`<image>/s0/.zarray`). The group one directory up
names the array's axes, and the level's `coordinateTransformations` give its voxel size (`scale`) and the position
of its voxel 0 (`translation`), both in the axes' units. With `params.grid`, the url of a level array of another
image, the array is presented on that array's voxel grid: its shape is the grid's in z, y and x, its voxel 0 sits at
index (translation - grid translation) / scale, and a voxel of the grid that it does not cover reads as
`fill_value`. A label that is an offset crop of its raw then pairs with the raw, and a raw given its label as the
grid is the block of it that the label covers. Chunk keys are derived from `.zarray`, so a store with no directory
index (an S3 bucket over https) works; a chunk object the server answers 404 for is an unwritten chunk.
"""
import json
import zlib
from typing import Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

AXES = "czyx"                                    # the axis names this snippet reads
CACHE_BYTES = 128 << 20                          # decoded chunks kept per array (most recently used)
WHOLE = 1e-3                                     # a shift this close to a whole number of voxels is whole
NM_PER_UNIT = {"angstrom": 0.1, "nanometer": 1.0, "micrometer": 1e3, "millimeter": 1e6, "centimeter": 1e7,
               "meter": 1e9}                     # NGFF (UDUNITS-2) names of the length units read
DECODERS: dict[str, Callable[[bytes], bytes]] = {
    "zlib": zlib.decompress,
    "gzip": lambda b: zlib.decompress(b, 31),
    "blosc": lambda b: bytes(imagecodecs.blosc_decode(b)),
    "zstd": lambda b: bytes(imagecodecs.zstd_decode(b)),
}
Affine = tuple[tuple[float, ...], tuple[float, ...]]    # (scale, translation), one number per stored axis


class _Meta:
    """`.zarray` of one level array, and what the image group's `.zattrs` multiscales say about it."""

    def __init__(self, io: IO, url: str, what: str):
        self.url = _array_url(url)
        self.group, _, self.path = self.url.rpartition("/")
        meta = _json(io, f"{self.url}/.zarray")
        if meta is None:
            own = _levels(_json(io, f"{self.url}/.zattrs") or {})
            offers = (f"; it is an image group, add one of its levels to the url: {_listed(own)}" if own else
                      "; it is not an OME-Zarr v2 image group either (no .zattrs multiscales), nor a Zarr v3 array "
                      "(zarr.json) that this snippet reads")
            raise FileNotFoundError(f"{what} {self.url}/.zarray not found (HTTP 404): the url must be a level "
                                    f"array of an OME-Zarr v2 image (<image>/s0 or <image>/s0/.zarray){offers}")
        if meta.get("zarr_format") != 2:
            raise ValueError(f"{self.url}: zarr_format {meta.get('zarr_format')!r}, this snippet reads Zarr v2")
        self.shape = tuple(int(n) for n in meta["shape"])
        self.chunks = tuple(int(n) for n in meta["chunks"])
        if not self.shape or len(self.chunks) != len(self.shape) or min(self.chunks) < 1:
            raise ValueError(f"{self.url}: shape {self.shape} with chunks {self.chunks}")
        self.stored = np.dtype(meta["dtype"])       # as in the chunks, byte order included
        if self.stored.kind not in "biuf":
            raise ValueError(f"{self.url}: dtype {meta['dtype']!r} is not a plain bool, integer or float type")
        if meta.get("filters"):
            raise ValueError(f"{self.url}: filters {meta['filters']!r} are not supported")
        compressor = meta.get("compressor")
        if compressor is not None and compressor.get("id") not in DECODERS:
            raise ValueError(f"{self.url}: compressor {compressor.get('id')!r} is not one of {sorted(DECODERS)}")
        self.decode: Callable[[bytes], bytes] | None = DECODERS[compressor["id"]] if compressor else None
        self.order: str = meta.get("order", "C")
        if self.order not in ("C", "F"):
            raise ValueError(f"{self.url}: order {self.order!r}")
        self.separator: str = meta.get("dimension_separator") or "."
        fill = meta.get("fill_value")
        self.fill = np.zeros((), self.stored.newbyteorder("="))[()] if fill is None else \
            np.array(float(fill) if isinstance(fill, str) else fill).astype(self.stored.newbyteorder("="))[()]
        # the multiscale of the group that lists this array, and the level's place in it
        self.levels = _levels(_json(io, f"{self.group}/.zattrs") or {})
        level = next((lv for lv in self.levels if lv[0] == self.path), None)
        if level is None:
            offers = f"it lists {_listed(self.levels)}" if self.levels else "it has no multiscales"
            raise ValueError(f"{self.group}/.zattrs has no multiscales dataset with path {self.path!r} ({offers}): "
                             "the url must be a level array directly inside an OME-Zarr v2 image group")
        self.axes, self.units = _axes(level[1], len(self.shape), self.group)
        self.affine: Affine | None = _affine(level[2], len(self.shape))

    def describe(self) -> str:
        """The level's scale and translation as the group states them, for an error message."""
        if self.affine is None:
            return f"{self.url} ({self.axes}) has no scale the snippet can read in {self.group}/.zattrs"
        return (f"{self.url} ({self.axes}, units {list(self.units)}) has scale {list(self.affine[0])}, "
                f"translation {list(self.affine[1])}")


class _LevelArray:
    def __init__(self, io: IO, meta: _Meta, grid: _Meta | None):
        self._io, self._m = io, meta
        self.axes = meta.axes
        self.dtype = meta.stored.newbyteorder("=")
        size, chunk = dict(zip(meta.axes, meta.shape)), dict(zip(meta.axes, meta.chunks))
        self.access = "plane" if all(chunk[a] >= size[a] for a in "yx") else "chunk"
        self._shift = (0,) * len(meta.shape)        # index of this array's voxel 0 on the presented grid
        self.shape: tuple[int, ...] = meta.shape
        if grid is not None:
            at, onto = _placement(meta, grid), dict(zip(grid.axes, grid.shape))
            self._shift = tuple(at.get(a, 0) for a in meta.axes)
            self.shape = tuple(onto[a] if a in at else n for a, n in zip(meta.axes, meta.shape))
        self.voxel_size_nm: dict[str, float] | None = _voxel_nm(meta)
        self._missing: set[str] = set()             # chunk keys the server answered 404 for
        self._cache: dict[str, np.ndarray] = {}     # decoded chunks, oldest first

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sels = [region.get(a, slice(None)) for a in self.axes]
        picks = [range(n)[s] if isinstance(s, slice) else range(range(n)[s], range(n)[s] + 1)
                 for s, n in zip(sels, self.shape)]     # an int out of range raises IndexError, like numpy
        if any(len(p) == 0 for p in picks):
            block = np.empty([len(p) for p in picks], self.dtype)
        else:
            lo = [min(p[0], p[-1]) for p in picks]
            hi = [max(p[0], p[-1]) + 1 for p in picks]
            block = self._box(lo, hi)
            for i, p in enumerate(picks):
                if p.step != 1:
                    block = np.take(block, np.asarray(p) - lo[i], axis=i)
        return block[tuple(slice(None) if isinstance(s, slice) else 0 for s in sels)]

    def _box(self, lo: list[int], hi: list[int]) -> np.ndarray:
        """Voxels [lo, hi) of the presented grid; whatever lies outside the stored array is fill_value, and so is
        a chunk that was never written."""
        m = self._m
        out = np.full([h - l for l, h in zip(lo, hi)], m.fill, self.dtype)
        # the same box in the stored array's own index, clipped to its extent
        a_lo = [max(l - s, 0) for l, s in zip(lo, self._shift)]
        a_hi = [min(h - s, n) for h, s, n in zip(hi, self._shift, m.shape)]
        if any(h <= l for l, h in zip(a_lo, a_hi)):
            return out
        spans = [range(l // c, (h - 1) // c + 1) for l, h, c in zip(a_lo, a_hi, m.chunks)]
        for idx in np.ndindex(*[len(s) for s in spans]):
            cidx = [s[i] for s, i in zip(spans, idx)]
            chunk = self._chunk(cidx)
            if chunk is None:
                continue
            src, dst = [], []
            for k, c, l, h, s, o in zip(cidx, m.chunks, a_lo, a_hi, self._shift, lo):
                start, stop = max(l, k * c), min(h, (k + 1) * c)        # in the stored array's index
                src.append(slice(start - k * c, stop - k * c))
                dst.append(slice(start + s - o, stop + s - o))
            out[tuple(dst)] = chunk[tuple(src)]
        return out

    def _chunk(self, cidx: list[int]) -> np.ndarray | None:
        """One decoded chunk (always the full chunk shape, as Zarr v2 stores it), or None when it was never written."""
        m = self._m
        key = m.separator.join(str(k) for k in cidx)
        if key in self._missing:
            return None
        if key in self._cache:
            self._cache[key] = self._cache.pop(key)     # most recently used last
            return self._cache[key]
        data = _body(self._io, f"{m.url}/{key}")
        if data is None:
            self._missing.add(key)
            return None
        if m.decode is not None:
            data = m.decode(data)
        if len(data) != int(np.prod(m.chunks)) * m.stored.itemsize:
            raise ValueError(f"{m.url}/{key}: {len(data)} bytes decoded, a {m.stored} chunk of {m.chunks} holds "
                             f"{int(np.prod(m.chunks)) * m.stored.itemsize}")
        chunk = np.frombuffer(data, m.stored).reshape(m.chunks, order=m.order).astype(self.dtype, copy=False)
        self._cache[key] = chunk
        while len(self._cache) > 1 and sum(c.nbytes for c in self._cache.values()) > CACHE_BYTES:
            del self._cache[next(iter(self._cache))]
        return chunk


def _array_url(url: str) -> str:
    """The array directory's url without a trailing slash, from the directory url or its `.zarray` url."""
    url = url.rstrip("/")
    return url[:-len("/.zarray")] if url.endswith("/.zarray") else url


def _body(io: IO, url: str) -> bytes | None:
    """The whole object, or None when the server says 404 (in a Zarr store: this key was never written)."""
    try:
        try:
            with io.open(url) as fh:
                return fh.read()
        except NeedsFetch:      # no Content-Length, or a server without Range: stage the object whole
            return io.fetch(url).read_bytes()
    except Exception as e:      # io raises its HTTP client's status error; 404 is the only status read as absence
        if getattr(getattr(e, "response", None), "status_code", None) == 404:
            return None
        raise


def _json(io: IO, url: str) -> dict | None:
    data = _body(io, url)
    if data is None:
        return None
    doc = json.loads(data)
    if not isinstance(doc, dict):
        raise ValueError(f"{url} is not a JSON object")
    return doc


def _levels(attrs: dict) -> list[tuple[str, object, list[object]]]:
    """Every level a group's `.zattrs` multiscales list, as (the dataset's path, its multiscale's `axes`, its
    coordinateTransformations in the order they apply: the dataset's own, then the multiscale's)."""
    multiscales = attrs.get("multiscales")
    return [(str(ds.get("path")).strip("/"), ms.get("axes"),
             [ds.get("coordinateTransformations"), ms.get("coordinateTransformations")])
            for ms in (multiscales if isinstance(multiscales, list) else []) if isinstance(ms, dict)
            for ds in (ms.get("datasets") if isinstance(ms.get("datasets"), list) else []) if isinstance(ds, dict)]


def _listed(levels: list[tuple[str, object, list[object]]]) -> str:
    """The levels of an image with their scales, for an error message that names the choices."""
    def scale(axes: object, transforms: list[object]) -> str:
        affine = _affine(transforms, len(axes) if isinstance(axes, list) else 0)
        return f"scale {list(affine[0])}" if affine else "no scale"
    return ", ".join(f"{path} ({scale(axes, transforms)})" for path, axes, transforms in levels)


def _axes(listed: object, rank: int, group: str) -> tuple[str, tuple[str | None, ...]]:
    """Axis letters in storage order and each axis's unit, from a multiscale's `axes` (NGFF 0.4 objects, 0.3
    names)."""
    items = listed if isinstance(listed, list) else []
    names = [str(a.get("name") if isinstance(a, dict) else a).lower() for a in items]
    units = tuple(a.get("unit") if isinstance(a, dict) else None for a in items)
    if (len(names) != rank or any(n not in tuple(AXES) for n in names) or len(set(names)) != rank
            or not {"y", "x"} <= set(names)):
        raise ValueError(f"{group}/.zattrs multiscales axes {listed!r} are not {rank} distinct axes named c, z, y, "
                         "x with y and x among them, which is what this snippet reads (it has no time axis)")
    return "".join(names), units


def _affine(transforms: list[object], rank: int) -> Affine | None:
    """Scale and translation per stored axis, in the axes' units, of coordinateTransformations lists applied in
    order (index * scale + translation is the position of a voxel). None when there is no scale, a scale is not
    positive, or a transformation is anything but a scale or translation given as one number per axis."""
    scale, shift, found = [1.0] * rank, [0.0] * rank, False
    for listed in transforms:
        if listed is None:
            continue
        if not isinstance(listed, list):
            return None
        for tr in listed:
            kind = tr.get("type") if isinstance(tr, dict) else None
            if kind == "identity":
                continue
            if kind not in ("scale", "translation"):
                return None
            v = tr.get(kind)
            if (not isinstance(v, list) or len(v) != rank
                    or not all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in v)):
                return None
            if kind == "scale":
                scale, shift, found = [a * n for a, n in zip(scale, v)], [a * n for a, n in zip(shift, v)], True
            else:
                shift = [a + n for a, n in zip(shift, v)]
    if not found or min(scale) <= 0:
        return None
    return tuple(scale), tuple(shift)


def _voxel_nm(meta: _Meta) -> dict[str, float] | None:
    """The level's scale in nm for each spatial axis; None without a scale or a length unit this snippet knows."""
    if meta.affine is None:
        return None
    voxel = {a: s * NM_PER_UNIT.get(str(u), 0.0) for a, s, u in zip(meta.axes, meta.affine[0], meta.units)
             if a in "zyx"}
    return voxel if all(v > 0 for v in voxel.values()) else None


def _placement(meta: _Meta, grid: _Meta) -> dict[str, int]:
    """Index on `grid` of `meta`'s voxel 0 for each spatial axis: (translation - grid translation) / scale. The two
    must have the same spatial axes and voxel size, lie a whole number of voxels apart and overlap."""
    both = f"{meta.describe()}; params.grid {grid.describe()}"
    spatial = [a for a in meta.axes if a in "zyx"]
    if sorted(spatial) != sorted(a for a in grid.axes if a in "zyx"):
        raise ValueError(f"an array is only placed on a grid with its own spatial axes: {both}")
    if meta.affine is None or grid.affine is None:
        raise ValueError("params.grid needs a coordinateTransformations scale (and translation, else 0) for the "
                         f"level in both image groups' .zattrs multiscales: {both}")
    at: dict[str, int] = {}
    for a in spatial:
        i, j = meta.axes.index(a), grid.axes.index(a)
        unit, grid_unit = meta.units[i], grid.units[j]
        to_nm, grid_to_nm = NM_PER_UNIT.get(str(unit)), NM_PER_UNIT.get(str(grid_unit))
        if to_nm is None or grid_to_nm is None:     # not lengths this snippet converts: the same unit, or no placing
            if unit != grid_unit:
                raise ValueError(f"axis {a} has unit {unit!r} here and {grid_unit!r} on the grid, which cannot be "
                                 f"compared: {both}")
            to_nm = grid_to_nm = 1.0
        scale, grid_scale = meta.affine[0][i] * to_nm, grid.affine[0][j] * grid_to_nm
        if abs(scale - grid_scale) > 1e-6 * grid_scale:
            raise ValueError(f"an array is only placed on a grid of its own voxel size, and axis {a} differs: "
                             f"{both}. Bind the levels whose scales are equal: {meta.group} has "
                             f"{_listed(meta.levels)}; {grid.group} has {_listed(grid.levels)}")
        shift = (meta.affine[1][i] * to_nm - grid.affine[1][j] * grid_to_nm) / grid_scale
        if abs(shift - round(shift)) > WHOLE:
            raise ValueError(f"axis {a}: the array lies {shift:.6g} voxels from the grid's voxel 0, which is not a "
                             f"whole number, so its voxels are not the grid's: {both}")
        at[a] = int(round(shift))
        if at[a] >= grid.shape[j] or at[a] + meta.shape[i] <= 0:
            raise ValueError(f"axis {a}: the array covers index {at[a]} to {at[a] + meta.shape[i] - 1} of the grid, "
                             f"which has {grid.shape[j]} voxels there, so the two do not overlap: {both}")
    return at


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"ome-zarr2-http-grid-i364 reads one level array, got {len(src.urls)} urls")
    meta = _Meta(io, src.urls[0], "url")
    grid = src.params.get("grid")
    if grid is not None and not isinstance(grid, str):
        raise ValueError(f"params.grid must be the url of a level array of an OME-Zarr v2 image, got {grid!r}")
    return _LevelArray(io, meta, _Meta(io, grid, "params.grid") if grid is not None else None)
