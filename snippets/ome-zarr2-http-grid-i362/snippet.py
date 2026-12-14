"""One resolution level of an OME-Zarr v2 image (NGFF 0.4 multiscales) at a plain HTTP(S) URL, optionally placed on
the voxel grid of another level by the scale and translation both carry.

The URL is a level array's directory or its `.zarray` object (`<image group>/s1/.zarray`). The group one directory
up names the array's axes and, per level, a `scale` and a `translation` (`.zattrs` `multiscales`): voxel `i` of a
level is centred at `translation + scale * i`. With `params.grid`, the url of another level array (normally the raw
a label pairs with), the array is presented on that level's voxel grid: it has the grid's spatial shape, its voxel
0 sits at index `(translation - grid translation) / scale`, and every voxel outside its own extent reads as
`fill_value`. A label that is a small crop of its raw then pairs with it shape for shape. Nothing is resampled:
the two levels must have the same voxel size and lie a whole number of voxels apart, and the error says which
levels of the image do when the one named does not.

Chunk keys are derived from `.zarray`, so a store with no directory index (an S3 bucket over https) works; a chunk
object the server answers 404 for is an unwritten chunk and reads as `fill_value`.
"""
import json
import zlib
from typing import Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "ome-zarr2-http-grid-i362"
STORED_AXES = "tczyx"                            # the axis names an OME-Zarr image may have
CACHE_BYTES = 256 << 20                          # decoded chunks kept per array (most recently used)
PLANE_CHUNKS = 64                                # a y-x plane stored in at most this many chunk objects is read whole
WHOLE = 1e-3                                     # a shift this close to a whole number of voxels is that number
NM_PER_UNIT = {"angstrom": 0.1, "nanometer": 1.0, "micrometer": 1e3, "millimeter": 1e6, "centimeter": 1e7,
               "meter": 1e9}                     # NGFF (UDUNITS-2) names of the length units read
DECODERS: dict[str, Callable[[bytes], bytes]] = {
    "zlib": zlib.decompress,
    "gzip": lambda b: zlib.decompress(b, 31),
    "blosc": lambda b: bytes(imagecodecs.blosc_decode(b)),
    "zstd": lambda b: bytes(imagecodecs.zstd_decode(b)),
}
Geometry = tuple[dict[str, float], dict[str, float]]     # per spatial axis, in nm: voxel size, centre of voxel 0


class _Level:
    """`.zarray` of one level array, and its axes and geometry from the image group's `.zattrs` multiscales."""

    def __init__(self, io: IO, url: str):
        self.url = _array_url(url)
        meta = _json(io, f"{self.url}/.zarray")
        if meta is None:
            raise FileNotFoundError(f"{self.url}/.zarray not found (HTTP 404): the url must be a level array of an "
                                    f"OME-Zarr v2 image (<image group>/<level> or its .zarray), not a group and "
                                    f"not a Zarr v3 array (zarr.json). {_offers(io, self.url)}")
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
        self.group, _, self.path = self.url.rpartition("/")
        multiscale, dataset = _multiscale(io, self.group, self.path)
        self.axes, units = _axes(multiscale.get("axes"), len(self.shape), self.group)
        outer = multiscale.get("coordinateTransformations")
        self.geometry = _geometry(self.axes, units, [dataset.get("coordinateTransformations"), outer])
        # every level of the image with its geometry, for the errors that name the choices
        self.levels: list[tuple[str, Geometry | None]] = [
            (str(ds.get("path")), _geometry(self.axes, units, [ds.get("coordinateTransformations"), outer]))
            for ds in multiscale["datasets"] if isinstance(ds, dict)]

    def offers(self) -> str:
        return f"Levels of {self.group} (voxel size in nm @ centre of voxel 0 in nm): " + "; ".join(
            f"{path} " + (f"{_nm(g[0])} @ {_nm(g[1])}" if g else "no scale in a known length unit")
            for path, g in self.levels)


class _LevelArray:
    def __init__(self, io: IO, level: _Level, grid: _Level | None):
        self._io, self._m = io, level
        self.axes = "".join(a for a in level.axes if a != "t")
        self.dtype = level.stored.newbyteorder("=")
        self._shift = [0] * len(level.shape)        # index of this array's voxel 0 on the presented grid
        self._extent = list(level.shape)            # the presented grid, per stored axis
        if grid is not None:
            shift, size = _placement(level, grid)
            for i, a in enumerate(level.axes):
                if a in shift:
                    self._shift[i], self._extent[i] = shift[a], size[a]
        self.shape: tuple[int, ...] = tuple(n for a, n in zip(level.axes, self._extent) if a != "t")
        planes = [-(-n // c) for a, n, c in zip(level.axes, level.shape, level.chunks) if a in "yx"]
        self.access = "plane" if planes[0] * planes[1] <= PLANE_CHUNKS else "chunk"
        self.voxel_size_nm: dict[str, float] | None = dict(level.geometry[0]) if level.geometry else None
        self._missing: set[str] = set()             # chunk keys the server answered 404 for
        self._cache: dict[str, np.ndarray] = {}     # decoded chunks, oldest first

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sels: list[int | slice] = [0 if a == "t" else region.get(a, slice(None)) for a in self._m.axes]
        picks = [range(n)[s] if isinstance(s, slice) else range(range(n)[s], range(n)[s] + 1)
                 for s, n in zip(sels, self._extent)]   # an int out of range raises IndexError, like numpy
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
        """Voxels [lo, hi) of the presented grid; whatever lies outside the stored array, and every chunk of it
        that was never written, is fill_value."""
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


def _datasets(attrs: dict) -> list[tuple[dict, dict]]:
    """(multiscale, dataset) for every dataset the `multiscales` of a group's `.zattrs` name."""
    multiscales = attrs.get("multiscales")
    return [(ms, ds) for ms in (multiscales if isinstance(multiscales, list) else []) if isinstance(ms, dict)
            for ds in (ms.get("datasets") if isinstance(ms.get("datasets"), list) else []) if isinstance(ds, dict)]


def _multiscale(io: IO, group: str, path: str) -> tuple[dict, dict]:
    """The multiscale of the group at `group` that names the level array `path`, and that dataset entry."""
    found = _datasets(_json(io, f"{group}/.zattrs") or {})
    for ms, ds in found:
        if str(ds.get("path")).strip("/") == path:
            return ms, ds
    raise ValueError(f"{group}/.zattrs has no multiscales dataset with path {path!r} (it names "
                     f"{[str(ds.get('path')) for _, ds in found]}): the url must be a level array directly inside "
                     "an OME-Zarr v2 image group")


def _offers(io: IO, url: str) -> str:
    """What the group at `url` says it holds, for the error of a url that is no array: the levels of an image
    group, or the label arrays a CellMap crop group names. A store without a directory index says no more."""
    attrs = _json(io, f"{url}/.zattrs")
    if attrs is None:
        group = url.rpartition("/")[0]
        levels = [str(ds.get("path")) for _, ds in _datasets(_json(io, f"{group}/.zattrs") or {})]
        if levels:
            return f"{group} is an image group whose levels are {', '.join(levels)}."
        return f"{url}/.zattrs is not found either, so nothing is known to be at this url."
    levels = [str(ds.get("path")) for _, ds in _datasets(attrs)]
    if levels:
        return f"The url is an image group; its levels, each read as {url}/<level>, are {', '.join(levels)}."
    cellmap = attrs.get("cellmap")
    annotation = cellmap.get("annotation") if isinstance(cellmap, dict) else None
    names = annotation.get("class_names") if isinstance(annotation, dict) else None
    if isinstance(names, list) and names:
        return (f"The url is a group whose .zattrs names the image groups under it (cellmap.annotation."
                f"class_names), each read as {url}/<class>/<level>: {', '.join(str(n) for n in names)}.")
    return f"The url is a group whose .zattrs has no multiscales; its keys are {sorted(attrs)}."


def _axes(listed: object, rank: int, group: str) -> tuple[str, list[str | None]]:
    """Axis letters in storage order and each axis's unit, from a multiscale's `axes` (NGFF 0.4 objects, 0.3
    names; before 0.3 there is none and an image is tczyx)."""
    if listed is None and rank == 5:
        return STORED_AXES, [None] * 5
    items = listed if isinstance(listed, list) else []
    names = [str(a.get("name") if isinstance(a, dict) else a).lower() for a in items]
    units = [a.get("unit") if isinstance(a, dict) else None for a in items]
    if (len(names) != rank or any(n not in tuple(STORED_AXES) for n in names) or len(set(names)) != rank
            or not {"y", "x"} <= set(names)):
        raise ValueError(f"{group}/.zattrs multiscales axes {listed!r} are not {rank} distinct axes named "
                         f"t, c, z, y, x with y and x among them")
    return "".join(names), units


def _geometry(axes: str, units: list[str | None], transforms: list[object]) -> Geometry | None:
    """Voxel size and the centre of voxel 0, in nm per spatial axis, from a level's coordinateTransformations
    followed by the multiscale's own, applied in the order listed (a scale multiplies what came before it, a
    translation adds to it). None when there is no scale, a transformation is not a scale, a translation or an
    identity with one number per axis, a scale is not positive, or a spatial axis has no length unit known here."""
    scale, origin, found = [1.0] * len(axes), [0.0] * len(axes), False
    for listed in transforms:
        for tr in listed if isinstance(listed, list) else []:
            kind = tr.get("type") if isinstance(tr, dict) else None
            if kind == "identity":
                continue
            values = tr.get(kind) if kind in ("scale", "translation") else None
            if (not isinstance(values, list) or len(values) != len(axes)
                    or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values)):
                return None
            if kind == "scale":
                scale = [a * float(b) for a, b in zip(scale, values)]
                origin, found = [a * float(b) for a, b in zip(origin, values)], True
            else:
                origin = [a + float(b) for a, b in zip(origin, values)]
    to_nm = {a: NM_PER_UNIT.get(str(u), 0.0) for a, u in zip(axes, units) if a in "zyx"}
    voxel = {a: s * to_nm[a] for a, s in zip(axes, scale) if a in to_nm}
    if not found or not all(v > 0 for v in voxel.values()):
        return None
    return voxel, {a: o * to_nm[a] for a, o in zip(axes, origin) if a in to_nm}


def _nm(values: dict[str, float]) -> str:
    return " ".join(f"{a} {v:g}" for a, v in values.items())


def _shift(a: Geometry, g: Geometry) -> dict[str, float] | None:
    """Per spatial axis, how many voxels of `g` the centre of `a`'s voxel 0 lies from that of `g`'s; None when
    the two voxel sizes differ."""
    (voxel, origin), (g_voxel, g_origin) = a, g
    if any(abs(voxel[k] - g_voxel[k]) > 1e-6 * g_voxel[k] for k in voxel):
        return None
    return {k: (origin[k] - g_origin[k]) / g_voxel[k] for k in voxel}


def _whole(shift: dict[str, float]) -> bool:
    return all(abs(s - round(s)) <= WHOLE for s in shift.values())


def _placement(level: _Level, grid: _Level) -> tuple[dict[str, int], dict[str, int]]:
    """Per spatial axis: the index on `grid` of `level`'s voxel 0, and the grid's length. Both levels must state
    their geometry in nm, over the same spatial axes, with the same voxel size and a whole-voxel shift."""
    for m in (level, grid):
        if m.geometry is None:
            raise ValueError(f"params.grid needs a scale in a known length unit ({', '.join(NM_PER_UNIT)}) for "
                             f"every spatial axis of both levels, in the coordinateTransformations of their "
                             f"multiscales; {m.url} has none. {m.offers()}.")
    (voxel, origin), (g_voxel, g_origin) = level.geometry, grid.geometry
    if set(voxel) != set(g_voxel):
        raise ValueError(f"{level.url} has spatial axes {''.join(voxel)} ({level.axes}), params.grid {grid.url} "
                         f"has {''.join(g_voxel)} ({grid.axes}); an array is placed on a grid of the same axes")
    fits = [f"{level.group}/{p} on {grid.group}/{q}" for p, a in level.levels for q, g in grid.levels
            if a and g and (d := _shift(a, g)) is not None and _whole(d)]
    choices = (f"Nothing is resampled: bind a level of the array and a level of the raw (as the raw's url and as "
               f"params.grid) that have one voxel size and lie whole voxels apart. "
               + (f"These do: {'; '.join(fits)}. " if fits else "No two levels of these images do. ")
               + f"{level.offers()}. {grid.offers()}.")
    shift = _shift(level.geometry, grid.geometry)
    if shift is None:
        raise ValueError(f"{level.url} has voxel size {_nm(voxel)} nm, params.grid {grid.url} has "
                         f"{_nm(g_voxel)} nm; an array is only placed on a grid of its own voxel size. {choices}")
    if not _whole(shift):
        raise ValueError(f"{level.url} (voxel 0 centred at {_nm(origin)} nm) lies {_nm(shift)} voxels from voxel "
                         f"0 of params.grid {grid.url} (centred at {_nm(g_origin)} nm, voxel size {_nm(g_voxel)} "
                         f"nm), which is not a whole number of voxels on every axis. {choices}")
    size = dict(zip(grid.axes, grid.shape))
    return {a: int(round(s)) for a, s in shift.items()}, {a: size[a] for a in shift}


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one level array, got {len(src.urls)} urls")
    level = _Level(io, src.urls[0])
    if "t" in level.axes and level.shape[level.axes.index("t")] != 1:
        raise ValueError(f"{level.url} has {level.shape[level.axes.index('t')]} timepoints ({level.axes} "
                         f"{level.shape}); {NAME} reads an image of one timepoint")
    grid = src.params.get("grid")
    if grid is not None and (not isinstance(grid, str) or not grid):
        raise ValueError(f"params.grid must be the url of a level array of an OME-Zarr v2 image, got {grid!r}")
    return _LevelArray(io, level, _Level(io, grid) if grid is not None else None)
