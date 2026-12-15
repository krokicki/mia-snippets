"""One resolution level of an OME-Zarr v2 image (NGFF multiscales) at a plain HTTP(S) URL, presented in c, z, y, x
order whatever order it is stored in, optionally on the voxel grid of another OME-Zarr v2 level.

The URL is a level array's directory or its `.zarray` object (`<image>/s1/.zarray`). The group one directory up
names the array's stored dimensions and, per level, where its voxels lie: `.zattrs` `multiscales`, the level's
`coordinateTransformations` `scale` and `translation`, one number per stored dimension. `params.axes` renames the
stored dimensions where the multiscales name them wrongly (an array stored z, y, x and named x, y, z); every
number stays with its stored dimension and takes the new name. The array is always presented with its axes in
c, z, y, x order: `read` transposes what it has read, so a store kept x, y, z is read as z, y, x.

With `params.grid`, the url of another level array (normally the raw a label pairs with; `params.grid_axes`
renames its dimensions), the array has that array's spatial shape: its voxel 0 sits at index
(translation - grid translation) / scale, compared axis by axis after the renaming, and every voxel outside its
own extent reads as `fill_value`. A label that is an offset crop of its raw then pairs with it shape for shape.
Chunk keys are derived from `.zarray`, so a store with no directory index (an S3 bucket over https) works; a
chunk object the server answers 404 for is an unwritten chunk and reads as `fill_value`.
"""
import json
import zlib
from typing import Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

STORED_AXES = "tczyx"                            # the axis names an OME-Zarr image may have, in the order shown
CACHE_BYTES = 128 << 20                          # decoded chunks kept per array (most recently used)
PLANE_CHUNKS = 64                                # access is "plane" when one stored y-x plane is at most this many
PLANE_BYTES = 256 << 20                          # chunk objects, and one presented plane at most this many bytes
WHOLE = 1e-4                                     # a shift this close to a whole number of voxels is whole
NM_PER_UNIT = {"angstrom": 0.1, "nanometer": 1.0, "micrometer": 1e3, "millimeter": 1e6, "centimeter": 1e7,
               "meter": 1e9}                     # NGFF (UDUNITS-2) names of the length units read
DECODERS: dict[str, Callable[[bytes], bytes]] = {
    "zlib": zlib.decompress,
    "gzip": lambda b: zlib.decompress(b, 31),
    "blosc": lambda b: bytes(imagecodecs.blosc_decode(b)),
    "zstd": lambda b: bytes(imagecodecs.zstd_decode(b)),
}


class _Level:
    """`.zarray` of one level array, and what the group's `.zattrs` multiscales say about it: the name and unit
    of each stored dimension, and the level's scale and translation (voxel i of a dimension lies at
    scale * i + translation). `axes` (params.axes, or params.grid_axes for the grid level; `param` says which)
    renames the stored dimensions: `self.axes` has one letter per stored dimension, in storage order, and every
    unit, scale and translation stays at its dimension's position."""

    def __init__(self, io: IO, url: str, axes: object, param: str):
        self.url = _array_url(url)
        meta = _json(io, f"{self.url}/.zarray")
        if meta is None:
            raise FileNotFoundError(f"{self.url}/.zarray not found (HTTP 404): the url must be a level array of an "
                                    "OME-Zarr v2 image (<image>/s0 or <image>/s0/.zarray), not a group and not a "
                                    f"Zarr v3 array (zarr.json){_group_offer(io, self.url)}")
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
        attrs = _json(io, f"{self.group}/.zattrs") or {}
        multiscales = attrs.get("multiscales")
        offered: list[str] = []
        for ms in multiscales if isinstance(multiscales, list) else []:
            datasets = [ds for ds in (ms.get("datasets") or [] if isinstance(ms, dict) else [])
                        if isinstance(ds, dict)]
            offered += [str(ds.get("path")) for ds in datasets]
            for ds in datasets:
                if str(ds.get("path")).strip("/") == self.path:
                    rank = len(self.shape)
                    self.listed = ms.get("axes")        # as the file has them, for the errors
                    self.named, self.units = _named(self.listed, rank)
                    upper = ms.get("coordinateTransformations")
                    self.transform = _transform(rank, [ds.get("coordinateTransformations"), upper])
                    # every level of the image, for the errors that have to name the choices
                    self.levels = [(str(d.get("path")), _transform(rank, [d.get("coordinateTransformations"), upper]))
                                   for d in datasets]
                    self.renamed = axes is not None
                    self.axes = self._choose(axes, param)
                    return
        raise ValueError(f"{self.group}/.zattrs has no multiscales dataset with path {self.path!r} (it names "
                         f"{offered[:100]}): the url must be a level array directly inside an OME-Zarr v2 image group")

    def _choose(self, axes: object, param: str) -> str:
        """One letter per stored dimension: `axes` when the binding gives it, else the names of the multiscales.
        Either must be distinct letters from t c z y x with y and x among them; the error says what the file
        has per stored dimension, which is what the letters are chosen from."""
        rank = len(self.shape)
        value = self.named if axes is None else list(axes) if isinstance(axes, str) else None
        if (value is not None and len(value) == rank and len(set(value)) == rank
                and set(value) <= set(STORED_AXES) and {"y", "x"} <= set(value)):
            return "".join(value)
        rule = (f"one letter per stored dimension in storage order ({rank} here), each of t, c, z, y, x at most "
                "once, with y and x among them")
        if axes is None:
            raise ValueError(f"{self.group}/.zattrs multiscales axes {repr(self.listed)[:300]} are not {rank} "
                             "distinct axes named t, c, z, y, x with y and x among them; name the dimensions with "
                             f"params.{param}, {rule}. {self.says()}")
        raise ValueError(f"params.{param} {axes!r} does not fit: it is {rule}. {self.says()}")

    def says(self) -> str:
        """What the file has per stored dimension, in storage order: size, the name and unit the multiscales give
        it, the level's scale and translation, and the extent that makes (size x scale). An axis override is
        chosen from these: the record's extents and voxel sizes say which dimension is z, y and x."""
        rank = len(self.shape)
        names = [self.named[i] if i < len(self.named) else None for i in range(rank)]
        said = []
        for i in range(rank):
            one = f"{i}: size {self.shape[i]}, named {names[i]!r}"
            if self.transform is not None:
                unit = self.units[i]
                one += (f", scale {self.transform[0][i]:g}, translation {self.transform[1][i]:g}, "
                        f"extent {self.transform[0][i] * self.shape[i]:g} {unit or '(no unit)'}")
            said.append(one)
        return (f"{self.url} stores shape {list(self.shape)} in chunks of {list(self.chunks)}; its dimensions in "
                f"storage order, as {self.group}/.zattrs multiscales has them: " + "; ".join(said)
                + ("" if self.transform is not None else "; the level has no usable scale"))

    def geometry(self, axis: str) -> tuple[float, float, str | None] | None:
        """(scale, translation, unit) of the stored dimension that `self.axes` calls `axis`, in nm when its unit
        is one this snippet knows (the unit is then 'nanometer'), else in the file's own unit; None when the level
        has no usable scale."""
        if self.transform is None:
            return None
        i = self.axes.index(axis)
        unit = self.units[i]
        factor = NM_PER_UNIT.get(str(unit))
        if factor is None:
            return self.transform[0][i], self.transform[1][i], unit
        return self.transform[0][i] * factor, self.transform[1][i] * factor, "nanometer"

    def voxel_nm(self) -> dict[str, float] | None:
        """The level's scale in nm per spatial axis; None when a spatial axis has no scale or no known length unit."""
        found = {a: self.geometry(a) for a in "zyx" if a in self.axes}
        if any(g is None or g[2] != "nanometer" or g[0] <= 0 for g in found.values()):
            return None
        return {a: g[0] for a, g in found.items() if g is not None}

    def describe_levels(self) -> str:
        """The levels of this array's image, each with its scale and translation in storage order of the axes."""
        said = [f"{path}: scale {list(t[0])}, translation {list(t[1])}" if t else f"{path}: no scale"
                for path, t in self.levels[:100]]
        axes = f"{self.axes} in storage order" + (f", renamed from {self.named}" if self.renamed else "")
        return (f"levels of {self.group} (axes {axes}, units {sorted({str(u) for u in self.units})}): "
                + "; ".join(said))


class _OmeZarrArray:
    def __init__(self, io: IO, meta: _Level, pins: dict[str, int], grid: _Level | None):
        self._io, self._m = io, meta
        self._pins = pins                           # stored axis -> its one index
        # presented in c, z, y, x order, whatever the storage order: read() transposes
        self.axes = "".join(a for a in STORED_AXES if a in meta.axes and a not in pins)
        self._order = sorted(range(len(meta.axes)), key=lambda i: STORED_AXES.index(meta.axes[i]))
        self.dtype = meta.stored.newbyteorder("=")
        # per stored axis: the length it is presented with and the index its voxel 0 has there
        self._size: list[int] = list(meta.shape)
        self._shift: list[int] = [0] * len(meta.shape)
        if grid is not None:
            for a, s in _placement(meta, grid).items():
                i = meta.axes.index(a)
                self._size[i], self._shift[i] = grid.shape[grid.axes.index(a)], s
        self.shape: tuple[int, ...] = tuple(self._size[meta.axes.index(a)] for a in self.axes)
        self.voxel_size_nm: dict[str, float] | None = meta.voxel_nm()
        own, chunk, shown = (dict(zip(meta.axes, v)) for v in (meta.shape, meta.chunks, self._size))
        objects = -(-own["y"] // chunk["y"]) * -(-own["x"] // chunk["x"])      # under one stored y-x plane
        thick = int(np.prod([chunk[a] for a in meta.axes if a not in "yx"]))
        cheap = (objects <= PLANE_CHUNKS
                 and objects * thick * chunk["y"] * chunk["x"] * self.dtype.itemsize <= CACHE_BYTES
                 and shown["y"] * shown["x"] * self.dtype.itemsize <= PLANE_BYTES)
        self.access = "plane" if cheap else "chunk"
        self._missing: set[str] = set()             # chunk keys the server answered 404 for
        self._cache: dict[str, np.ndarray] = {}     # decoded chunks, oldest first

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        """numpy-style selection of the presented array: one int or slice per axis (an axis left out is whole), an
        int drops its axis. The box is read in storage order and transposed to the presented one."""
        sels: list[int | slice] = [self._pins[a] if a in self._pins else region.get(a, slice(None))
                                   for a in self._m.axes]
        picks = [range(n)[s] if isinstance(s, slice) else range(range(n)[s], range(n)[s] + 1)
                 for s, n in zip(sels, self._size)]     # an int out of range raises IndexError, like numpy
        if any(len(p) == 0 for p in picks):
            block = np.empty([len(p) for p in picks], self.dtype)
        else:
            lo = [min(p[0], p[-1]) for p in picks]
            hi = [max(p[0], p[-1]) + 1 for p in picks]
            block = self._box(lo, hi)
            for i, p in enumerate(picks):
                if p.step != 1:
                    block = np.take(block, np.asarray(p) - lo[i], axis=i)
        block = block.transpose(self._order)        # t, c, z, y, x; the axes read at one index go next
        return np.ascontiguousarray(block[tuple(slice(None) if isinstance(sels[i], slice) else 0
                                                for i in self._order)])

    def _box(self, lo: list[int], hi: list[int]) -> np.ndarray:
        """Voxels [lo, hi) of the presented grid. Whatever lies outside the stored array, and every chunk of it
        that was never written, is fill_value; only the chunks under the box inside the array are fetched."""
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


def _group_offer(io: IO, url: str) -> str:
    """For the error of a url that is no array: what is there instead, as far as `.zattrs` says. The levels of the
    image group at `url`, or of the one above it (a level that does not exist); the class names of a CellMap
    annotation crop, each an image group of its own."""
    try:
        attrs = _json(io, f"{url}/.zattrs")
        above = url.rpartition("/")[0]
        if attrs is None:
            paths = _level_paths(_json(io, f"{above}/.zattrs") or {})
            return f". The image group {above} has the levels {paths}" if paths else ""
    except Exception:           # the error being written is the one to report
        return ""
    paths = _level_paths(attrs)
    if paths:
        return f". {url} is an image group; bind one of its levels: {paths} (as {url}/{paths[0]}/.zarray)"
    cellmap = attrs.get("cellmap")
    names = (cellmap.get("annotation") or {}).get("class_names") if isinstance(cellmap, dict) else None
    if isinstance(names, list) and names:
        return (f". {url} is a group without multiscales; its .zattrs names the classes "
                f"{[str(n)[:40] for n in names[:100]]}, each expected as an image group {url}/<class>")
    return f". {url} is a group without multiscales (.zattrs keys {sorted(str(k)[:40] for k in attrs)[:20]})"


def _level_paths(attrs: dict) -> list[str]:
    """The dataset paths a group's `.zattrs` multiscales name (at most 100)."""
    return [str(ds.get("path"))[:80] for ms in _dicts(attrs.get("multiscales"))
            for ds in _dicts(ms.get("datasets"))][:100]


def _dicts(value: object) -> list[dict]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _named(listed: object, rank: int) -> tuple[list[str], list[str | None]]:
    """The name and the unit of each stored dimension, from a multiscale's `axes` (NGFF 0.4 objects, 0.3 names;
    before 0.3 there is none and a 5D image is tczyx). The names are as the file has them, lower case, valid or
    not; the units are one per dimension, None where the file gives none or lists another number of axes."""
    if listed is None and rank == 5:
        return list(STORED_AXES), [None] * 5
    items = listed if isinstance(listed, list) else []
    names = [str(a.get("name") if isinstance(a, dict) else a).lower()[:40] for a in items[:100]]
    units = [a.get("unit") if isinstance(a, dict) else None for a in items]
    return names, units if len(units) == rank else [None] * rank


def _transform(rank: int, lists: list[object]) -> tuple[tuple[float, ...], tuple[float, ...]] | None:
    """(scale, translation) per stored axis of a level: its own `coordinateTransformations` and then the
    multiscale's, applied in the order they are listed. None when there is no scale, or one of them is not a
    list of `rank` numbers."""
    scale, shift, found = [1.0] * rank, [0.0] * rank, False
    for listed in lists:
        for tr in _dicts(listed):
            kind = tr.get("type")
            if kind not in ("scale", "translation"):
                continue
            v = tr.get(kind)
            if (not isinstance(v, list) or len(v) != rank
                    or not all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in v)):
                return None
            if kind == "scale":
                scale = [a * float(b) for a, b in zip(scale, v)]
                shift = [a * float(b) for a, b in zip(shift, v)]
                found = True
            else:
                shift = [a + float(b) for a, b in zip(shift, v)]
    return (tuple(scale), tuple(shift)) if found else None


def _placement(meta: _Level, grid: _Level) -> dict[str, int]:
    """Per spatial axis, the index on `grid` of `meta`'s voxel 0: (translation - grid translation) / scale, each
    axis taken from the stored dimension that carries its letter in either level (after params.axes and
    params.grid_axes), wherever that dimension is stored. The two levels must have the same spatial axes and
    scale, and the shift must be whole voxels; an error names the levels of both images, so that a pair of levels
    that fits can be chosen."""
    choices = f"{meta.describe_levels()}. {grid.describe_levels()}"
    spatial = [a for a in meta.axes if a in "zyx"]
    if sorted(spatial) != sorted(a for a in grid.axes if a in "zyx"):
        raise ValueError(f"{meta.url} has axes {meta.axes}, params.grid {grid.url} has {grid.axes}: an array is "
                         "placed on a grid with the same spatial axes (params.axes and params.grid_axes name them). "
                         f"{meta.says()}. {grid.says()}")
    shift: dict[str, float] = {}
    for a in spatial:
        own, other = meta.geometry(a), grid.geometry(a)
        if own is None or other is None or own[0] <= 0 or other[0] <= 0:
            raise ValueError(f"params.grid needs a multiscales scale for both levels; {meta.url} has "
                             f"{meta.transform}, {grid.url} has {grid.transform}. {choices}")
        if own[2] != other[2]:
            raise ValueError(f"axis {a}: {meta.url} is in {own[2]!r}, params.grid {grid.url} in {other[2]!r}; "
                             "the two cannot be compared (a unit must be an NGFF length unit, or the same on both)")
        if abs(own[0] - other[0]) > 1e-6 * other[0]:
            raise ValueError(f"axis {a}: {meta.url} has scale {own[0]:g} {own[2] or ''}, params.grid {grid.url} has "
                             f"{other[0]:g}; an array is only placed on a grid of its own voxel size, so bind the "
                             f"level of each image that has the same scale. {choices}")
        shift[a] = (own[1] - other[1]) / other[0]
    if any(abs(s - round(s)) > WHOLE for s in shift.values()):
        raise ValueError(f"{meta.url} voxel 0 lies at {({a: round(s, 4) for a, s in shift.items()})} voxels of "
                         f"params.grid {grid.url}, which is not a whole number of voxels on every axis: the two "
                         f"levels are not on one grid. {choices}")
    return {a: int(round(s)) for a, s in shift.items()}


def _index(params: dict, key: str, meta: _Level) -> int | None:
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
        raise ValueError(f"ome-zarr2-http-grid-axes-krokicki-487 reads one level array, got {len(src.urls)} urls")
    params = src.params
    meta = _Level(io, src.urls[0], params.get("axes"), "axes")
    pins = {a: i for a in "tc" for i in [_index(params, a, meta)] if i is not None}
    if "t" in meta.axes and "t" not in pins:
        if meta.shape[meta.axes.index("t")] != 1:
            raise ValueError(f"{meta.url} has {meta.shape[meta.axes.index('t')]} timepoints ({meta.axes} "
                             f"{meta.shape}); set params.t to the one to read (with a reason in the binding)")
        pins["t"] = 0
    grid = params.get("grid")
    if grid is None:
        if params.get("grid_axes") is not None:
            raise ValueError("params.grid_axes names the dimensions of params.grid, which is not set")
        return _OmeZarrArray(io, meta, pins, None)
    if not isinstance(grid, str):
        raise ValueError(f"params.grid must be the url of an OME-Zarr v2 level array, got {grid!r}")
    return _OmeZarrArray(io, meta, pins, _Level(io, grid, params.get("grid_axes"), "grid_axes"))
