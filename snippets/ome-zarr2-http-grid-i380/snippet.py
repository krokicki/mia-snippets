"""One resolution level of an OME-Zarr v2 image (NGFF multiscales) at a plain HTTP(S) URL, optionally placed on the
voxel grid of another level array, with a CellMap annotation's "not an object" codes read as background.

The URL is a level array's directory or its `.zarray` object (`<image>/s0/.zarray`). The group one directory up
names the array's axes, its voxel size and where its voxel 0 lies (`.zattrs` `multiscales`: `axes`, and the
level's `scale` and `translation`, followed by the multiscale's own). With `params.grid`, the url of another
level array (normally the raw level a label pairs with), the array is presented with that array's spatial shape:
its voxel 0 sits at index (translation - grid translation) / scale on each spatial axis, it returns its stored
voxels inside its own extent and `fill_value` everywhere else, and a read that lies wholly outside its extent
makes no request. A label that is an offset crop of its raw then pairs with the raw shape for shape.

When the group's `.zattrs` carry a CellMap annotation encoding (`cellmap.annotation.annotation_type.encoding`,
e.g. `{"absent": 0, "unknown": 255}`), a voxel holding the `unknown` or the `absent` code is returned as 0: the
array is nonzero only where an object was annotated, and 255 is never an object id.

`params.t` and `params.c` pick one timepoint or channel. Chunk keys are derived from `.zarray`, so a store with
no directory index (an S3 bucket over https) works; a chunk object the server answers 404 for is an unwritten
chunk and reads as `fill_value`.
"""
import json
import zlib
from typing import Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "ome-zarr2-http-grid-i380"
STORED_AXES = "tczyx"                            # the axis names an OME-Zarr image may have
SPATIAL = "zyx"
CACHE_BYTES = 256 << 20                          # decoded chunks kept per array (most recently used)
PLANE_VOXELS = 1 << 20                           # a placed array whose own yx plane holds no more is read by plane
SCALE_TOLERANCE = 1e-6                           # relative difference up to which two voxel sizes are equal
SHIFT_TOLERANCE = 1e-3                           # voxels a placement may differ from a whole number by
LISTED = 20                                      # levels an error message lists at most
NOT_OBJECTS = ("absent", "unknown")              # CellMap encoding names of the codes that mark no object
NM_PER_UNIT = {"angstrom": 0.1, "nanometer": 1.0, "micrometer": 1e3, "millimeter": 1e6, "centimeter": 1e7,
               "meter": 1e9}                     # NGFF (UDUNITS-2) names of the length units read
DECODERS: dict[str, Callable[[bytes], bytes]] = {
    "zlib": zlib.decompress,
    "gzip": lambda b: zlib.decompress(b, 31),
    "blosc": lambda b: bytes(imagecodecs.blosc_decode(b)),
    "zstd": lambda b: bytes(imagecodecs.zstd_decode(b)),
}


class _Level:
    """What a multiscale says about one of its datasets, per spatial axis in the axis's own unit: the voxel size
    (`scale`) and the position of voxel 0 (`origin`), each None when the transformations do not give it."""

    def __init__(self, path: str, scale: dict[str, float] | None, origin: dict[str, float] | None,
                 units: dict[str, str | None], found: str):
        self.path, self.scale, self.origin, self.units = path, scale, origin, units
        self.found = found                          # the transformations as written, for an error message

    def voxel_nm(self) -> dict[str, float] | None:
        """The voxel size in nm; None without a scale or when a spatial axis has no length unit read here."""
        if self.scale is None or any(str(u) not in NM_PER_UNIT for u in self.units.values()):
            return None
        return {a: s * NM_PER_UNIT[str(self.units[a])] for a, s in self.scale.items()}

    def text(self) -> str:
        if self.scale is None:
            return f"no scale this snippet can read ({self.found})"
        where = f"translation {_fmt(self.origin)}" if self.origin is not None else \
            f"no translation this snippet can read ({self.found})"
        units = set(self.units.values())
        unit = "no unit" if units == {None} else str(units.pop()) if len(units) == 1 else \
            "units " + " ".join(f"{a} {u}" for a, u in self.units.items())
        return f"scale {_fmt(self.scale)}, {where} ({unit})"


class _Meta:
    """`.zarray` of one level array, and what the `.zattrs` of the group one directory up say about it: its
    axes, voxel size and position (`multiscales`) and the codes that mark no object (CellMap annotation)."""

    def __init__(self, io: IO, url: str, what: str = "the url"):
        self.url = _array_url(url)
        meta = _json(io, f"{self.url}/.zarray")
        if meta is None:
            inside = _level_paths(_json(io, f"{self.url}/.zattrs") or {})
            raise FileNotFoundError(
                f"{self.url}/.zarray not found (HTTP 404): {what} must be a level array of an OME-Zarr v2 image "
                "(<image>/s0 or <image>/s0/.zarray), not the group and not a Zarr v3 array (zarr.json)"
                + (f"; {self.url} is an image group, its level arrays are {inside}" if inside else ""))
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
        attrs = _json(io, f"{group}/.zattrs") or {}
        self.axes, self.level, self.levels = _multiscale(attrs, group, path, len(self.shape))
        self.not_objects: dict[str, int] = _not_objects(attrs, self.stored)

    def spatial(self) -> dict[str, int]:
        return {a: n for a, n in zip(self.axes, self.shape) if a in SPATIAL}


class _OmeZarrArray:
    def __init__(self, io: IO, meta: _Meta, pins: dict[str, int], shift: dict[str, int] | None,
                 extent: dict[str, int]):
        self._io, self._m = io, meta
        self._pins = pins                           # stored axis -> its one index
        # per stored axis: the index of this array's voxel 0 on the presented grid, and the presented length
        self._shift = [(shift or {}).get(a, 0) for a in meta.axes]
        self._extent = [extent.get(a, n) for a, n in zip(meta.axes, meta.shape)]
        self.axes = "".join(a for a in meta.axes if a not in pins)
        self.shape: tuple[int, ...] = tuple(n for a, n in zip(meta.axes, self._extent) if a in self.axes)
        self.dtype = meta.stored.newbyteorder("=")
        size, chunk = dict(zip(meta.axes, meta.shape)), dict(zip(meta.axes, meta.chunks))
        whole = all(chunk[a] >= size[a] for a in "yx")              # every read costs the yx plane anyway
        small = shift is not None and size["y"] * size["x"] <= PLANE_VOXELS
        self.access = "plane" if whole or small else "chunk"
        voxel = meta.level.voxel_nm()
        self.voxel_size_nm: dict[str, float] | None = {a: voxel[a] for a in self.axes if a in SPATIAL} \
            if voxel else None
        self._zeroed = sorted({v for v in meta.not_objects.values() if v != 0})   # codes returned as 0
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
            for code in self._zeroed:                   # "unknown" (and a non-zero "absent") is no object
                block[block == code] = 0
            for i, p in enumerate(picks):
                if p.step != 1:
                    block = np.take(block, np.asarray(p) - lo[i], axis=i)
        return block[tuple(slice(None) if isinstance(s, slice) else 0 for s in sels)]

    def _box(self, lo: list[int], hi: list[int]) -> np.ndarray:
        """Voxels [lo, hi) of the presented grid, in a new array. Whatever lies outside the stored array, and
        every chunk of it that was never written, is fill_value; only the chunks under the box's part of the
        array are fetched."""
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
    """(multiscale, dataset) for every dataset the `multiscales` of a group's `.zattrs` list."""
    multiscales = attrs.get("multiscales")
    return [(ms, ds) for ms in (multiscales if isinstance(multiscales, list) else []) if isinstance(ms, dict)
            for ds in (ms.get("datasets") if isinstance(ms.get("datasets"), list) else []) if isinstance(ds, dict)]


def _level_paths(attrs: dict) -> list[str]:
    """The dataset paths a group's `.zattrs` list; empty when it is not an image group."""
    return [str(ds.get("path")) for _, ds in _datasets(attrs)][:LISTED]


def _multiscale(attrs: dict, group: str, path: str, rank: int) -> tuple[str, _Level, list[_Level]]:
    """(axes, the level array `path`, every level of its image) from the `multiscales` of the `.zattrs` of the
    group one directory up: the entry whose `datasets` name the array's directory."""
    listed = _datasets(attrs)
    for ms, ds in listed:
        if str(ds.get("path")).strip("/") == path:
            axes, units = _axes(ms.get("axes"), rank, group)
            levels = [_level(axes, units, d, ms) for m, d in listed if m is ms]
            return axes, _level(axes, units, ds, ms), levels
    raise ValueError(f"{group}/.zattrs has no multiscales dataset with path {path!r}: the url must be a level "
                     "array directly inside an OME-Zarr v2 image group"
                     + (f", whose levels are {_level_paths(attrs)}" if listed else ""))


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
    return "".join(names), [u if isinstance(u, str) else None for u in units]


def _numbers(value: object, n: int) -> bool:
    return (isinstance(value, list) and len(value) == n
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value))


def _level(axes: str, units: list[str | None], dataset: dict, multiscale: dict) -> _Level:
    """One dataset's voxel size and the position of its voxel 0 per spatial axis, in the axes' units: index ->
    world is the dataset's coordinateTransformations in the order written, then the multiscale's own (NGFF 0.4).
    The voxel size is None when a scale is missing, unreadable or not positive; the position is None then too,
    and when a transformation is neither a scale, a translation nor an identity, or a translation is unreadable."""
    lists = [dataset.get("coordinateTransformations"), multiscale.get("coordinateTransformations")]
    found = json.dumps([tr for listed in lists if isinstance(listed, list) for tr in listed])[:300]
    path, unit_of = str(dataset.get("path")), {a: u for a, u in zip(axes, units) if a in SPATIAL}
    scale, origin, scaled, placed = [1.0] * len(axes), [0.0] * len(axes), False, True
    for listed in lists:
        for tr in listed if isinstance(listed, list) else []:
            kind = tr.get("type") if isinstance(tr, dict) else None
            if kind == "scale":
                s = tr.get("scale")
                if not _numbers(s, len(axes)):
                    return _Level(path, None, None, unit_of, found)
                scale = [a * float(b) for a, b in zip(scale, s)]
                origin = [a * float(b) for a, b in zip(origin, s)]
                scaled = True
            elif kind == "translation" and _numbers(tr.get("translation"), len(axes)):
                origin = [a + float(b) for a, b in zip(origin, tr["translation"])]
            elif kind != "identity":
                placed = False
    voxel = {a: s for a, s in zip(axes, scale) if a in SPATIAL}
    if not scaled or not all(v > 0 for v in voxel.values()):
        return _Level(path, None, None, unit_of, found)
    return _Level(path, voxel, {a: o for a, o in zip(axes, origin) if a in SPATIAL} if placed else None, unit_of,
                  found)


def _not_objects(attrs: dict, stored: np.dtype) -> dict[str, int]:
    """The codes a CellMap annotation group declares for voxels that are no object, by name ("absent",
    "unknown"), from `cellmap.annotation.annotation_type.encoding` of the group's `.zattrs`; only whole numbers
    an integer array of dtype `stored` can hold. Empty for any other group."""
    doc: object = attrs
    for key in ("cellmap", "annotation", "annotation_type", "encoding"):
        doc = doc.get(key) if isinstance(doc, dict) else None
    if not isinstance(doc, dict) or stored.kind not in "iu":
        return {}
    held = np.iinfo(stored)
    return {name: v for name in NOT_OBJECTS for v in [doc.get(name)]
            if isinstance(v, int) and not isinstance(v, bool) and held.min <= v <= held.max}


def _fmt(values: dict[str, float]) -> str:
    return " ".join(f"{a} {v:.10g}" for a, v in values.items())


def _same(a: float, b: float) -> bool:
    return abs(a - b) <= SCALE_TOLERANCE * max(a, b)


def _factors(meta: _Meta, grid: _Meta, axis: str) -> tuple[float, float]:
    """What the array's and the grid's numbers on `axis` are multiplied by to be compared: 1 and 1 when both
    name the same unit (or none), their units in nm when both are length units read here."""
    unit, g_unit = meta.level.units[axis], grid.level.units[axis]
    if unit == g_unit:
        return 1.0, 1.0
    if str(unit) in NM_PER_UNIT and str(g_unit) in NM_PER_UNIT:
        return NM_PER_UNIT[str(unit)], NM_PER_UNIT[str(g_unit)]
    raise ValueError(f"{meta.url} has unit {unit!r} on axis {axis}, params.grid {grid.url} has {g_unit!r}: they "
                     f"cannot be compared (the same unit on both, or two of {', '.join(NM_PER_UNIT)})")


def _placement(meta: _Meta, grid: _Meta) -> dict[str, int]:
    """Index on `grid` of `meta`'s voxel 0 for each spatial axis: (translation - grid translation) / scale. Both
    arrays must have the same spatial axes and voxel size, the shift must be whole voxels, and the array must
    overlap the grid; otherwise ValueError, naming what each array has."""
    own, theirs = meta.spatial(), grid.spatial()
    if sorted(own) != sorted(theirs):
        raise ValueError(f"{meta.url} has the spatial axes {''.join(own)} ({meta.axes} {meta.shape}), params.grid "
                         f"{grid.url} has {''.join(theirs)} ({grid.axes} {grid.shape}); an array is only placed on "
                         "a grid with its own spatial axes")
    for m in (meta, grid):
        if m.level.scale is None or m.level.origin is None:
            raise ValueError("params.grid needs, for both arrays, a multiscales scale and translation this "
                             f"snippet can read; {m.url} has {m.level.text()}")
    scale, origin, g_origin = meta.level.scale, meta.level.origin, grid.level.origin
    assert scale is not None and origin is not None and g_origin is not None
    factors = {a: _factors(meta, grid, a) for a in own}
    both = f"{meta.url} has {meta.level.text()}; params.grid {grid.url} has {grid.level.text()}"

    def fits(level: _Level) -> bool:
        return level.scale is not None and all(_same(scale[a] * f, level.scale[a] * g)
                                               for a, (f, g) in factors.items())

    if not fits(grid.level):
        fitting = [lv.path for lv in grid.levels if fits(lv)]
        levels = "; ".join(f"{lv.path}: {lv.text()}" for lv in grid.levels[:LISTED])
        raise ValueError(f"an array is only placed on a grid of its own voxel size: {both}. The levels of the "
                         f"grid's image are {levels}"
                         + (f". Level {fitting[0]!r} has this array's voxel size" if fitting else
                            ". None has this array's voxel size"))
    shift = {a: (origin[a] * f - g_origin[a] * g) / (scale[a] * f) for a, (f, g) in factors.items()}
    if any(abs(s - round(s)) > SHIFT_TOLERANCE for s in shift.values()):
        raise ValueError(f"the array does not lie a whole number of voxels from the grid's voxel 0 (it would be "
                         f"at index {_fmt(shift)}): {both}")
    whole = {a: int(round(s)) for a, s in shift.items()}
    if any(whole[a] >= theirs[a] or whole[a] + own[a] <= 0 for a in own):
        raise ValueError(f"the array ({_fmt(own)} voxels from index {_fmt(whole)}) lies wholly outside the grid "
                         f"({_fmt(theirs)} voxels): {both}")
    return whole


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
        raise ValueError(f"{NAME} reads one level array, got {len(src.urls)} urls")
    meta = _Meta(io, src.urls[0])
    pins = {a: i for a in "tc" for i in [_index(src.params, a, meta)] if i is not None}
    if "t" in meta.axes and "t" not in pins:
        if meta.shape[meta.axes.index("t")] != 1:
            raise ValueError(f"{meta.url} has {meta.shape[meta.axes.index('t')]} timepoints ({meta.axes} "
                             f"{meta.shape}); set params.t to the one to read, from 0 to "
                             f"{meta.shape[meta.axes.index('t')] - 1} (with a reason in the binding)")
        pins["t"] = 0
    grid = src.params.get("grid")
    if grid is None:
        return _OmeZarrArray(io, meta, pins, None, {})
    if not isinstance(grid, str) or not grid:
        raise ValueError(f"params.grid must be the url of a level array of an OME-Zarr v2 image, got {grid!r}")
    onto = _Meta(io, grid, "params.grid")
    return _OmeZarrArray(io, meta, pins, _placement(meta, onto), onto.spatial())
