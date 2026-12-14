"""One resolution level of an OME-Zarr v2 image (NGFF multiscales) at a plain HTTP(S) URL, placed in physical space.

The URL is a level array's directory or its `.zarray` object (`<image>/s0/.zarray`). The group one directory up
names the array's axes and, per level, where its voxels are: the `coordinateTransformations` `scale` and
`translation` of its `multiscales`. With `params.grid`, the url of another level array, the array is presented on
that array's voxel box: it has that array's spatial shape, and its voxel 0 there is the voxel of its own that has
the same physical position, `(grid translation - own translation) / scale` voxels into it. A raw bound with the
label crop it pairs with as `grid` is the part of the raw under that crop; a label bound with its raw as `grid`
covers the whole raw, with `fill_value` wherever it has no voxels. Chunk keys are derived from `.zarray`, so a
store with no directory index (an S3 bucket over https) works; a chunk object the server answers 404 for is an
unwritten chunk and reads as `fill_value`.
"""
import json
import zlib
from typing import Callable, Iterable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

STORED_AXES = "tczyx"                            # the axis names an OME-Zarr image may have
SPATIAL = "zyx"
CACHE_BYTES = 128 << 20                          # decoded chunks kept per array (most recently used)
WHOLE = 1e-4                                     # how far from a whole voxel a shift between two grids may be
NM_PER_UNIT = {"angstrom": 0.1, "nanometer": 1.0, "micrometer": 1e3, "millimeter": 1e6, "centimeter": 1e7,
               "meter": 1e9}                     # NGFF (UDUNITS-2) names of the length units read
DECODERS: dict[str, Callable[[bytes], bytes]] = {
    "zlib": zlib.decompress,
    "gzip": lambda b: zlib.decompress(b, 31),
    "blosc": lambda b: bytes(imagecodecs.blosc_decode(b)),
    "zstd": lambda b: bytes(imagecodecs.zstd_decode(b)),
}


class _Meta:
    """`.zarray` of one level array, and its axes, scale and translation from the group's `.zattrs` multiscales."""

    def __init__(self, io: IO, url: str, what: str):
        self.url = _array_url(url)
        meta = _json(io, f"{self.url}/.zarray")
        if meta is None:
            raise FileNotFoundError(f"{what} {self.url}/.zarray not found (HTTP 404): it must be a level array of "
                                    "an OME-Zarr v2 image (<image>/s0 or <image>/s0/.zarray), not the image group "
                                    f"and not a Zarr v3 array (zarr.json){_levels_of_group(io, self.url)}")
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
        group, _, path = self.url.rpartition("/")
        self.group = group
        ms, level = _multiscale(io, group, path)
        self.axes, self.units = _axes(ms.get("axes"), len(self.shape), group)
        self.levels = _levels(ms, self.axes)        # {path: (scale, translation) or None}, every level of the image
        self.placed = self.levels[level]            # this level's, one number per stored axis, in the axes' units

    def describe(self) -> str:
        """What the image group says about its levels: the choices for a url or a `grid` that does not fit."""
        spatial = [i for i, a in enumerate(self.axes) if a in SPATIAL]
        names = "/".join(self.axes[i] for i in spatial)
        units = sorted({str(self.units[i]) for i in spatial})
        rows = []
        for path, placed in self.levels.items():
            if placed is None:
                rows.append(f"{path}: no readable scale")
            else:
                rows.append(f"{path}: scale {_join(placed[0][i] for i in spatial)} translation "
                            f"{_join(placed[1][i] for i in spatial)}")
        return f"{self.group} ({names}, unit {'/'.join(units)}) has the levels " + "; ".join(rows)


class _OmeZarrArray:
    def __init__(self, io: IO, meta: _Meta, pins: dict[str, int], grid: _Meta | None):
        self._io, self._m = io, meta
        self._pins = pins                           # stored axis -> its one index
        self.axes = "".join(a for a in meta.axes if a not in pins)
        self.dtype = meta.stored.newbyteorder("=")
        # the presented box in the stored array's index: voxel 0 of the presented array is stored voxel `_origin`
        self._origin: tuple[int, ...] = (0,) * len(meta.shape)
        self._extent: tuple[int, ...] = meta.shape  # per stored axis; the grid array's on the spatial axes
        if grid is not None:
            self._origin, self._extent = _placement(meta, grid)
        self.shape: tuple[int, ...] = tuple(n for a, n in zip(meta.axes, self._extent) if a in self.axes)
        size, chunk = dict(zip(meta.axes, self._extent)), dict(zip(meta.axes, meta.chunks))
        self.access = "plane" if all(chunk[a] >= size[a] for a in "yx") and grid is None else "chunk"
        self.voxel_size_nm: dict[str, float] | None = _voxel_nm(meta, self.axes)
        self._missing: set[str] = set()             # chunk keys the server answered 404 for
        self._cache: dict[str, np.ndarray] = {}     # decoded chunks, oldest first

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sels: list[int | slice] = [self._pins[a] if a in self._pins else region.get(a, slice(None))
                                   for a in self._m.axes]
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
        """Voxels [lo, hi) of the presented box, one entry per stored axis; whatever lies outside the stored
        array, and every chunk that was never written, is fill_value."""
        m = self._m
        out = np.full([h - l for l, h in zip(lo, hi)], m.fill, self.dtype)
        # the same box in the stored array's own index, clipped to its extent
        a_lo = [max(l + o, 0) for l, o in zip(lo, self._origin)]
        a_hi = [min(h + o, n) for h, o, n in zip(hi, self._origin, m.shape)]
        if any(h <= l for l, h in zip(a_lo, a_hi)):
            return out
        spans = [range(l // c, (h - 1) // c + 1) for l, h, c in zip(a_lo, a_hi, m.chunks)]
        for idx in np.ndindex(*[len(s) for s in spans]):
            cidx = [s[i] for s, i in zip(spans, idx)]
            chunk = self._chunk(cidx)
            if chunk is None:
                continue
            src, dst = [], []
            for k, c, l, h, o, p in zip(cidx, m.chunks, a_lo, a_hi, self._origin, lo):
                start, stop = max(l, k * c), min(h, (k + 1) * c)        # in the stored array's index
                src.append(slice(start - k * c, stop - k * c))
                dst.append(slice(start - o - p, stop - o - p))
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


def _join(values: Iterable[float]) -> str:
    return "/".join(f"{v:g}" for v in values)


def _multiscales(attrs: dict | None) -> list[dict]:
    listed = (attrs or {}).get("multiscales")
    return [ms for ms in listed if isinstance(ms, dict)] if isinstance(listed, list) else []


def _paths(ms: dict) -> list[str]:
    datasets = ms.get("datasets")
    return [str(ds.get("path")).strip("/") for ds in datasets if isinstance(ds, dict)] \
        if isinstance(datasets, list) else []


def _multiscale(io: IO, group: str, path: str) -> tuple[dict, str]:
    """The `multiscales` entry of the group at `group` whose `datasets` name the directory `path`, and that name."""
    found = _multiscales(_json(io, f"{group}/.zattrs"))
    for ms in found:
        if path in _paths(ms):
            return ms, path
    offered = list(dict.fromkeys(p for ms in found for p in _paths(ms)))    # in the file's order, each once
    raise ValueError(f"{group}/.zattrs has no multiscales dataset with path {path!r}"
                     + (f" (it has {', '.join(offered)})" if offered else " (it has no multiscales)")
                     + ": the url must be a level array directly inside an OME-Zarr v2 image group")


def _levels_of_group(io: IO, url: str) -> str:
    """For the error of a url that is no array: the levels it offers when it is an image group, else nothing."""
    try:
        paths = list(dict.fromkeys(p for ms in _multiscales(_json(io, f"{url}/.zattrs")) for p in _paths(ms)))
    except Exception:           # the error is the missing .zarray; what else the url holds is only a hint
        return ""
    return f". {url} is an image group with the levels {', '.join(paths)}: name one, e.g. " \
           f"{url}/{paths[0]}/.zarray" if paths else ""


def _axes(listed: object, rank: int, group: str) -> tuple[str, list[str | None]]:
    """Axis letters in storage order and each axis's unit, from a multiscale's `axes` (NGFF 0.4 objects, 0.3
    names; before 0.3 there is none and an image is tczyx)."""
    if listed is None and rank == 5:
        return STORED_AXES, [None] * 5
    items = listed if isinstance(listed, list) else []
    names = [str(a.get("name") if isinstance(a, dict) else a).lower() for a in items]
    units = [a.get("unit") if isinstance(a, dict) else None for a in items]
    axes = "".join(names)
    if (len(names) != rank or any(n not in tuple(STORED_AXES) for n in names) or len(set(names)) != rank
            or not {"y", "x"} <= set(names)):
        raise ValueError(f"{group}/.zattrs multiscales axes {listed!r} are not {rank} distinct axes named "
                         f"t, c, z, y, x with y and x among them")
    return axes, units


def _levels(ms: dict, axes: str) -> dict[str, tuple[list[float], list[float]] | None]:
    """Each level's (scale, translation) per stored axis: index i of the level is at scale * i + translation in
    the image's coordinates. A level's own transformations apply first, then the multiscale's (NGFF 0.4); a
    missing translation is 0. None for a level without a scale, or with a transformation that is not a `scale`,
    `translation` or `identity` of one number per axis."""
    out: dict[str, tuple[list[float], list[float]] | None] = {}
    for ds in ms.get("datasets") or []:
        if not isinstance(ds, dict):
            continue
        scale, shift, scaled, ok = [1.0] * len(axes), [0.0] * len(axes), False, True
        for listed in (ds.get("coordinateTransformations"), ms.get("coordinateTransformations")):
            for tr in listed if isinstance(listed, list) else []:
                kind = tr.get("type") if isinstance(tr, dict) else None
                if kind == "identity":
                    continue
                v = tr.get(kind) if kind in ("scale", "translation") else None
                if (not isinstance(v, list) or len(v) != len(axes)
                        or not all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in v)):
                    ok = False
                elif kind == "scale":
                    scale, shift, scaled = [a * b for a, b in zip(scale, v)], [a * b for a, b in zip(shift, v)], True
                else:
                    shift = [a + b for a, b in zip(shift, v)]
        out[str(ds.get("path")).strip("/")] = (scale, shift) if ok and scaled and min(scale) > 0 else None
    return out


def _voxel_nm(meta: _Meta, axes: str) -> dict[str, float] | None:
    """The level's scale in nm for each spatial axis of `axes`; None when the level has no readable scale or a
    spatial axis has no length unit this snippet knows."""
    if meta.placed is None:
        return None
    voxel = {a: s * NM_PER_UNIT.get(str(u), 0.0) for a, s, u in zip(meta.axes, meta.placed[0], meta.units)
             if a in axes and a in SPATIAL}
    return voxel if voxel and all(v > 0 for v in voxel.values()) else None


def _placement(meta: _Meta, grid: _Meta) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """(origin, extent) per stored axis of `meta`: the stored index of voxel 0 of `grid`'s box, and that box's
    size. Both are the array's own on an axis that is not spatial. The two levels must have the same spatial
    axes, the same scale and translations a whole number of voxels apart, and the box must hold some of the
    array."""
    choices = f". {meta.describe()}. {grid.describe()}"
    mine = {a for a in meta.axes if a in SPATIAL}
    if mine != {a for a in grid.axes if a in SPATIAL}:
        raise ValueError(f"{meta.url} has the axes {meta.axes}, params.grid {grid.url} has {grid.axes}: an array "
                         "is only placed on a grid that has its spatial axes")
    for m in (meta, grid):
        if m.placed is None:
            raise ValueError(f"params.grid needs a scale in the multiscales coordinateTransformations of both "
                             f"levels (a translation is 0 when absent); {m.url} has none that can be read{choices}")
    origin, extent = list((0,) * len(meta.shape)), list(meta.shape)
    for i, a in enumerate(meta.axes):
        if a not in SPATIAL:
            continue
        j = grid.axes.index(a)
        to_nm, grid_to_nm = NM_PER_UNIT.get(str(meta.units[i])), NM_PER_UNIT.get(str(grid.units[j]))
        if to_nm is None or grid_to_nm is None:     # no length unit known: only the same unit can be compared
            if meta.units[i] != grid.units[j]:
                raise ValueError(f"axis {a}: {meta.url} is in {meta.units[i]!r}, params.grid {grid.url} in "
                                 f"{grid.units[j]!r}; the two cannot be compared{choices}")
            to_nm = grid_to_nm = 1.0
        scale, shift = meta.placed[0][i] * to_nm, meta.placed[1][i] * to_nm
        grid_scale, grid_shift = grid.placed[0][j] * grid_to_nm, grid.placed[1][j] * grid_to_nm
        if abs(scale - grid_scale) > 1e-6 * scale:
            raise ValueError(f"axis {a}: {meta.url} has scale {scale:g}, params.grid {grid.url} has "
                             f"{grid_scale:g}; an array is only placed on a grid of its own voxel size, so name "
                             f"the level of each image that has the other's scale{choices}")
        at = (grid_shift - shift) / scale
        if abs(at - round(at)) > WHOLE:
            raise ValueError(f"axis {a}: {meta.url} translation {shift:g} is {-at:g} voxels of {scale:g} from "
                             f"params.grid {grid.url} translation {grid_shift:g}, not a whole number: the two "
                             f"levels do not share a voxel grid{choices}")
        origin[i], extent[i] = int(round(at)), grid.shape[j]
        if origin[i] >= meta.shape[i] or origin[i] + extent[i] <= 0:
            raise ValueError(f"axis {a}: params.grid {grid.url} covers the voxels {origin[i]} to "
                             f"{origin[i] + extent[i] - 1} of {meta.url}, which has 0 to {meta.shape[i] - 1}: "
                             f"the two do not overlap, so every voxel would be fill_value{choices}")
    return tuple(origin), tuple(extent)


def _index(params: dict, key: str, meta: _Meta) -> int | None:
    """params[key] as an index on the stored axis `key`, checked against its length; None when not given."""
    value = params.get(key)
    if value is None:
        return None
    if key not in meta.axes:
        raise ValueError(f"params.{key} is set but {meta.url} has no {key} axis (axes {meta.axes})")
    n = meta.shape[meta.axes.index(key)]
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < n:
        raise ValueError(f"params.{key} must be an index from 0 to {n - 1} on the {key} axis of {meta.url} "
                         f"({meta.axes} {meta.shape}), got {value!r}")
    return value


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"ome-zarr2-http-grid-i358 reads one level array, got {len(src.urls)} urls")
    meta = _Meta(io, src.urls[0], "the url")
    pins = {a: i for a in "tc" for i in [_index(src.params, a, meta)] if i is not None}
    if "t" in meta.axes and "t" not in pins:
        if meta.shape[meta.axes.index("t")] != 1:
            raise ValueError(f"{meta.url} has {meta.shape[meta.axes.index('t')]} timepoints ({meta.axes} "
                             f"{meta.shape}); set params.t to the one to read, from 0 to "
                             f"{meta.shape[meta.axes.index('t')] - 1} (with a reason in the binding)")
        pins["t"] = 0
    grid = src.params.get("grid")
    if grid is not None and not isinstance(grid, str):
        raise ValueError(f"params.grid must be the url of a level array of an OME-Zarr v2 image, got {grid!r}")
    return _OmeZarrArray(io, meta, pins, _Meta(io, grid, "params.grid") if grid is not None else None)
