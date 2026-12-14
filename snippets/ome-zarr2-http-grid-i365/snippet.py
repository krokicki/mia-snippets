"""One resolution level of an OME-Zarr v2 image or label (NGFF multiscales) at a plain HTTP(S) URL, optionally
presented on the voxel grid of another level array by both groups' multiscales scale and translation.

The URL is a level array's directory or its `.zarray` object (`<group>/s0/.zarray`). The group one directory up
names the array's axes, its voxel size and where its voxel 0 lies (`.zattrs` `multiscales`: `axes`, and the level's
`coordinateTransformations` scale and translation). With `params.grid`, the url of another level array, the array
takes that array's shape along z, y and x: its voxel 0 sits at index (translation - grid translation) / scale, and
whatever lies outside its own extent reads as `fill_value`. That places a small annotated block on its raw's grid,
or presents the part of a raw that lies under such a block. Chunk keys are derived from `.zarray`, so a store with
no directory index (an S3 bucket over https) works; a chunk object the server answers 404 for is an unwritten chunk
and reads as `fill_value`.

A CellMap annotation (`.zattrs` `cellmap.annotation.annotation_type`) reserves a value for voxels that were not
annotated (`encoding.unknown`, 255). It is not an object id, so `params.unknown` says how it is read whenever the
file does not state that the array holds no such voxel.
"""
import json
import zlib
from typing import Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "ome-zarr2-http-grid-i365"
STORED_AXES = "tczyx"                            # the axis names an OME-Zarr image may have
SPATIAL = "zyx"
CACHE_BYTES = 128 << 20                          # decoded chunks kept per array (most recently used)
SCALE_TOLERANCE = 1e-6                           # relative difference up to which two voxel sizes are the same
SHIFT_TOLERANCE = 1e-3                           # voxels a placement may be away from a whole number of voxels
NM_PER_UNIT = {"angstrom": 0.1, "nanometer": 1.0, "micrometer": 1e3, "millimeter": 1e6, "centimeter": 1e7,
               "meter": 1e9}                     # NGFF (UDUNITS-2) names of the length units read
DECODERS: dict[str, Callable[[bytes], bytes]] = {
    "zlib": zlib.decompress,
    "gzip": lambda b: zlib.decompress(b, 31),
    "blosc": lambda b: bytes(imagecodecs.blosc_decode(b)),
    "zstd": lambda b: bytes(imagecodecs.zstd_decode(b)),
}
UNKNOWN_CHOICES = ("absent", "keep")

# (voxel size, position of the centre of voxel 0), both in nm per spatial axis; None when the multiscales does not
# give them in a length unit this snippet knows
Geometry = tuple[dict[str, float], dict[str, float]] | None


class _Level:
    """`.zarray` of one level array, and what the `multiscales` of its group say about it and its sibling levels."""

    def __init__(self, io: IO, url: str):
        self.url = _array_url(url)
        self.group, _, self.path = self.url.rpartition("/")
        meta = _json(io, f"{self.url}/.zarray")
        if meta is None:
            raise FileNotFoundError(f"{self.url}/.zarray not found (HTTP 404): the url must be a level array of an "
                                    f"OME-Zarr v2 group (<group>/s0 or <group>/s0/.zarray), not the group and not "
                                    f"a Zarr v3 array (zarr.json){_group_hint(io, self.url)}")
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
        self.group_attrs: dict = _json(io, f"{self.group}/.zattrs") or {}
        self.axes, self.levels = _multiscale(self.group_attrs, self.group, self.path, len(self.shape))
        self.geometry: Geometry = dict(self.levels)[self.path]


class _GridArray:
    def __init__(self, io: IO, level: _Level, shift: dict[str, int], sizes: dict[str, int] | None,
                 remap: tuple[int, int] | None):
        self._io, self._m = io, level
        own = dict(zip(level.axes, level.shape))
        self.axes = level.axes.replace("t", "")     # a t axis has length 1 here (open_array) and is not presented
        self.shape: tuple[int, ...] = tuple(sizes[a] if sizes and a in SPATIAL else own[a] for a in self.axes)
        self.dtype = level.stored.newbyteorder("=")
        chunk = dict(zip(level.axes, level.chunks))
        self.access = "plane" if sizes is None and all(chunk[a] >= own[a] for a in "yx") else "chunk"
        scale = level.geometry[0] if level.geometry else None
        self.voxel_size_nm: dict[str, float] | None = {a: scale[a] for a in self.axes if a in SPATIAL} if scale else None
        # per stored axis: the index on the presented grid of the stored array's voxel 0, and the presented length
        self._shift = [shift.get(a, 0) for a in level.axes]
        self._sizes = [1 if a == "t" else self.shape[self.axes.index(a)] for a in level.axes]
        self._remap = remap                         # (the file's code for unknown, the code it is read as)
        self._missing: set[str] = set()             # chunk keys the server answered 404 for
        self._cache: dict[str, np.ndarray] = {}     # decoded chunks, oldest first

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        """numpy-style selection of the presented array, one int or slice per axis; an int drops its axis."""
        sels: list[int | slice] = [0 if a == "t" else region.get(a, slice(None)) for a in self._m.axes]
        picks = [range(n)[s] if isinstance(s, slice) else range(range(n)[s], range(n)[s] + 1)
                 for s, n in zip(sels, self._sizes)]    # an int out of range raises IndexError, like numpy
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
        """Voxels [lo, hi) of the presented grid. Whatever lies outside the stored array, and every chunk that was
        never written, is fill_value; a box wholly outside the stored array costs no request."""
        m = self._m
        out = np.full([h - l for l, h in zip(lo, hi)], m.fill, self.dtype)
        first = [max(l - s, 0) for l, s in zip(lo, self._shift)]            # the box in stored indices, clipped
        last = [min(h - s, n) for h, s, n in zip(hi, self._shift, m.shape)]
        if any(a >= b for a, b in zip(first, last)):
            return out
        spans = [range(a // c, (b - 1) // c + 1) for a, b, c in zip(first, last, m.chunks)]
        for idx in np.ndindex(*[len(s) for s in spans]):
            cidx = [s[i] for s, i in zip(spans, idx)]
            chunk = self._chunk(cidx)
            if chunk is None:
                continue
            src, dst = [], []
            for k, c, a, b, l, s in zip(cidx, m.chunks, first, last, lo, self._shift):
                start, stop = max(a, k * c), min(b, (k + 1) * c)
                src.append(slice(start - k * c, stop - k * c))
                dst.append(slice(start + s - l, stop + s - l))
            out[tuple(dst)] = chunk[tuple(src)]
        if self._remap is not None:
            out[out == self._remap[0]] = self._remap[1]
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


def _datasets(attrs: dict) -> list[tuple[dict, list[dict]]]:
    """Every multiscale of a group's `.zattrs` with its datasets, leaving out whatever is not a JSON object."""
    multiscales = attrs.get("multiscales")
    found = []
    for ms in multiscales if isinstance(multiscales, list) else []:
        if isinstance(ms, dict):
            listed = ms.get("datasets")
            found.append((ms, [ds for ds in listed if isinstance(ds, dict)] if isinstance(listed, list) else []))
    return found


def _group_hint(io: IO, url: str) -> str:
    """For a url that is no array: the level arrays it holds, when it is an OME-Zarr group."""
    paths = [str(ds.get("path")) for _, datasets in _datasets(_json(io, f"{url}/.zattrs") or {}) for ds in datasets]
    return f". {url} is an OME-Zarr group; bind one of its level arrays: {', '.join(paths)}" if paths else ""


def _multiscale(attrs: dict, group: str, path: str, rank: int) -> tuple[str, list[tuple[str, Geometry]]]:
    """(axes in storage order, [(level path, its geometry)]) of the multiscale in the group's `.zattrs` whose
    `datasets` name the array directory `path`."""
    found = _datasets(attrs)
    for ms, datasets in found:
        paths = [str(ds.get("path")).strip("/") for ds in datasets]
        if path in paths:
            axes, units = _axes(ms.get("axes"), rank, group)
            return axes, [(p, _geometry(axes, units, [ds.get("coordinateTransformations"),
                                                      ms.get("coordinateTransformations")]))
                          for p, ds in zip(paths, datasets)]
    listed = [str(ds.get("path")) for _, datasets in found for ds in datasets]
    raise ValueError(f"{group}/.zattrs has no multiscales dataset with path {path!r} (it lists "
                     f"{', '.join(listed) or 'none'}): the url must be a level array directly inside an OME-Zarr "
                     f"v2 group")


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


def _geometry(axes: str, units: list[str | None], transforms: list[object]) -> Geometry:
    """A level's voxel size and the position of its voxel 0 in nm per spatial axis: its own
    `coordinateTransformations` applied in the order listed, then the multiscale's. None when there is no scale,
    a transformation is malformed, a scale is not positive, or a spatial axis has no length unit read here."""
    scale, origin, scaled = [1.0] * len(axes), [0.0] * len(axes), False
    for listed in transforms:
        for tr in listed if isinstance(listed, list) else []:
            kind = tr.get("type") if isinstance(tr, dict) else None
            if kind not in ("scale", "translation"):
                continue
            v = tr.get(kind)
            if (not isinstance(v, list) or len(v) != len(axes)
                    or not all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in v)):
                return None
            if kind == "scale":
                scale, origin, scaled = [a * b for a, b in zip(scale, v)], [a * b for a, b in zip(origin, v)], True
            else:
                origin = [a + b for a, b in zip(origin, v)]
    to_nm = {a: NM_PER_UNIT.get(str(u), 0.0) for a, u in zip(axes, units)}
    size = {a: s * to_nm[a] for a, s in zip(axes, scale) if a in SPATIAL}
    if not scaled or not all(v > 0 for v in size.values()):
        return None
    return size, {a: o * to_nm[a] for a, o in zip(axes, origin) if a in SPATIAL}


def _geometry_text(geometry: Geometry) -> str:
    if geometry is None:
        return "no scale in a known length unit"
    size, origin = geometry
    return (f"voxel {' '.join(f'{a} {size[a]:g}' for a in size)} nm, voxel 0 at "
            f"{' '.join(f'{a} {origin[a]:g}' for a in origin)} nm")


def _shift(geometry: Geometry, grid: Geometry) -> dict[str, float] | None:
    """Voxels from voxel 0 of a level with geometry `grid` to voxel 0 of one with `geometry`, per spatial axis; None
    when either has no geometry or the two differ in voxel size."""
    if geometry is None or grid is None:
        return None
    (size, origin), (grid_size, grid_origin) = geometry, grid
    if any(abs(size[a] - grid_size[a]) > SCALE_TOLERANCE * grid_size[a] for a in size):
        return None
    return {a: (origin[a] - grid_origin[a]) / size[a] for a in size}


def _whole(shift: dict[str, float]) -> bool:
    return all(abs(v - round(v)) <= SHIFT_TOLERANCE for v in shift.values())


def _fits(level: _Level, grid: _Level) -> str:
    """For an error: the levels of the two groups, and the pairs of them that share a voxel grid."""
    def sizes(lv: _Level) -> str:
        return ", ".join(f"{p} {' '.join(f'{a} {v:g}' for a, v in g[0].items()) if g else 'no scale'}"
                         for p, g in lv.levels)

    pairs = [f"{p} on {q}" for p, g in level.levels for q, h in grid.levels
             for shift in [_shift(g, h)] if shift is not None and _whole(shift)]
    return (f"Voxel sizes in nm: {level.group} has {sizes(level)}; {grid.group} has {sizes(grid)}. Levels of the "
            f"first that lie on the voxel grid of a level of the second: {', '.join(pairs) or 'none'}")


def _placement(level: _Level, grid: _Level) -> dict[str, int]:
    """Per spatial axis, the index on `grid` of `level`'s voxel 0: (translation - grid translation) / scale, which
    has to be a whole number of voxels on a grid of the same voxel size."""
    spatial = [a for a in level.axes if a in SPATIAL]
    if sorted(spatial) != sorted(a for a in grid.axes if a in SPATIAL):
        raise ValueError(f"{level.url} has axes {level.axes}, params.grid {grid.url} has {grid.axes}; an array is "
                         f"placed on a grid with the same spatial axes")
    for lv in (level, grid):
        if lv.geometry is None:
            raise ValueError(f"params.grid needs a scale (and its translation) in one of the units "
                             f"{', '.join(NM_PER_UNIT)} for every spatial axis of both arrays; the multiscales of "
                             f"{lv.group}/.zattrs give none for {lv.path!r}")
    shift = _shift(level.geometry, grid.geometry)
    if shift is None:
        raise ValueError(f"{level.url} ({_geometry_text(level.geometry)}) and params.grid {grid.url} "
                         f"({_geometry_text(grid.geometry)}) differ in voxel size; an array is placed only on a "
                         f"grid of its own voxel size, never resampled. {_fits(level, grid)}")
    if not _whole(shift):
        raise ValueError(f"{level.url} ({_geometry_text(level.geometry)}) lies "
                         f"{' '.join(f'{a} {v:g}' for a, v in shift.items())} voxels from voxel 0 of params.grid "
                         f"{grid.url} ({_geometry_text(grid.geometry)}), which is not a whole number of voxels: "
                         f"the two levels are on different grids, and nothing is rounded or resampled. "
                         f"{_fits(level, grid)}")
    whole = {a: round(v) for a, v in shift.items()}
    sizes, grid_sizes = dict(zip(level.axes, level.shape)), dict(zip(grid.axes, grid.shape))
    if any(whole[a] >= grid_sizes[a] or whole[a] + sizes[a] <= 0 for a in spatial):
        raise ValueError(f"{level.url} ({level.axes} {list(level.shape)}) would start at index "
                         f"{' '.join(f'{a} {whole[a]}' for a in spatial)} of params.grid {grid.url} ({grid.axes} "
                         f"{list(grid.shape)}): the two do not overlap, so nothing of it could be read")
    return whole


def _annotation(io: IO, level: _Level) -> dict | None:
    """The CellMap annotation attributes of a level array: its own `.zattrs` `cellmap.annotation` (which adds
    `complement_counts`, how many voxels hold each reserved value), else its group's."""
    for attrs in (_json(io, f"{level.url}/.zattrs") or {}, level.group_attrs):
        cellmap = attrs.get("cellmap")
        annotation = cellmap.get("annotation") if isinstance(cellmap, dict) else None
        if isinstance(annotation, dict) and isinstance(annotation.get("annotation_type"), dict):
            return annotation
    return None


def _code(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _unknown(io: IO, level: _Level, choice: object) -> tuple[int, int] | None:
    """(the file's code for unknown, the code it is read as) when `params.unknown` has such voxels read as absent,
    else None. Raises, saying what the file's annotation_type gives, when the choice is needed and missing, is
    not one of the choices, or is made for an array whose attributes reserve no value for unknown."""
    annotation = _annotation(io, level)
    kind = annotation["annotation_type"] if annotation else {}
    encoding = kind.get("encoding") if isinstance(kind.get("encoding"), dict) else {}
    unknown, absent = _code(encoding.get("unknown")), _code(encoding.get("absent"))
    if unknown is None:
        if choice is not None:
            raise ValueError(f"params.unknown is set, but neither {level.url}/.zattrs nor {level.group}/.zattrs "
                             f"has a cellmap.annotation.annotation_type whose encoding reserves a value for "
                             f"'unknown' (annotation_type: {json.dumps(kind) if kind else 'none'}): every value "
                             f"of this array is read as stored; leave params.unknown out")
        return None
    counts = annotation.get("complement_counts") if annotation else None
    count = _code(counts.get("unknown")) if isinstance(counts, dict) else None
    says = (f"{level.url} is a CellMap annotation: class_name {annotation.get('class_name')!r}, annotation_type "
            f"{kind.get('type')!r}, encoding {json.dumps(encoding)}, complement_counts "
            f"{json.dumps(counts) if isinstance(counts, dict) else 'not stated for this level'}. The value "
            f"{unknown} marks voxels that were not annotated; it is not an object id and not a class")
    choices = (f"params.unknown: 'absent' reads them as {absent if absent is not None else 'the absent code'}, "
               f"'keep' reads them as stored ({unknown})")
    if choice is None:
        if count == 0:
            return None                             # the file says there is no such voxel: nothing to decide
        raise ValueError(f"{says}. This array {'holds ' + str(count) if count else 'may hold'} such voxels, so "
                         f"set {choices}")
    if choice not in UNKNOWN_CHOICES:
        raise ValueError(f"params.unknown must be one of {list(UNKNOWN_CHOICES)}, got {choice!r}. {says}. With "
                         f"{choices}")
    if choice == "absent":
        if absent is None:
            raise ValueError(f"params.unknown 'absent' needs an 'absent' code in the encoding. {says}")
        return unknown, absent
    return None


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one level array, got {len(src.urls)} urls")
    level = _Level(io, src.urls[0])
    if "t" in level.axes and level.shape[level.axes.index("t")] != 1:
        raise ValueError(f"{level.url} has {level.shape[level.axes.index('t')]} timepoints ({level.axes} "
                         f"{list(level.shape)}); this snippet reads arrays without a time axis, or with one of "
                         f"length 1")
    grid = src.params.get("grid")
    shift: dict[str, int] = {}
    sizes: dict[str, int] | None = None
    if grid is not None:
        if not isinstance(grid, str) or not grid:
            raise ValueError(f"params.grid must be the url of a level array of an OME-Zarr v2 group "
                             f"(<group>/s0/.zarray), got {grid!r}")
        on = _Level(io, grid)
        shift, sizes = _placement(level, on), dict(zip(on.axes, on.shape))
    return _GridArray(io, level, shift, sizes, _unknown(io, level, src.params.get("unknown")))
