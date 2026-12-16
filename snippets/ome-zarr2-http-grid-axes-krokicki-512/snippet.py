"""One resolution level of an OME-Zarr v2 image (NGFF multiscales) at a plain HTTP(S) URL, presented in c, z, y, x
order whatever order it is stored in, optionally on the voxel grid of another OME-Zarr v2 level.

The URL is a level array's directory or its `.zarray` object (`<image>/s1/.zarray`). The group one directory up
names the array's dimensions and, per level, where its voxels lie: `.zattrs` `multiscales`, the level's
`coordinateTransformations` `scale` and `translation`. `params.axes` names the stored dimensions instead, for an
image whose `.zattrs` names them wrongly (x, y, z written on an array stored z, y, x): each dimension keeps its
length, scale, translation and unit, and only its letter changes. The array's `axes`, `shape` and voxel size are
then given in c, z, y, x order and `read` returns its blocks in that order, transposed from storage. With
`params.grid`, the url of another level array (normally the raw a label pairs with; `params.grid_axes` names its
dimensions), the array has that array's spatial shape: its voxel 0 sits at index (translation - grid
translation) / scale, and every voxel outside its own extent reads as `fill_value`. Chunk keys are derived from
`.zarray`, so a store with no directory index (an S3 bucket over https) works; a chunk object the server answers
404 for is an unwritten chunk and reads as `fill_value`.
"""
import copy
import itertools
import json
import zlib
from typing import Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "ome-zarr2-http-grid-axes-krokicki-512"
STORED_AXES = "tczyx"                            # the axis names an OME-Zarr image may have
CANON = "czyx"                                   # the order an array is presented in
CACHE_BYTES = 128 << 20                          # decoded chunks kept per array (most recently used)
PLANE_CHUNKS = 64                                # access is "plane" when one y-x plane is at most this many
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
    """`.zarray` of one level array, and what the group's `.zattrs` multiscales say about it: the names of its
    dimensions, each one's unit, and the level's scale and translation (voxel i of a dimension lies at
    scale * i + translation). `axes` names the dimensions in storage order: `stated` (params.axes or
    params.grid_axes, `param` saying which) when given, else the names of `.zattrs`."""

    def __init__(self, io: IO, url: str, stated: object, param: str):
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
        self.param = param
        self.stated = stated is not None            # the binding named the dimensions, .zattrs did not
        rank = len(self.shape)
        attrs = _json(io, f"{self.group}/.zattrs") or {}
        multiscales = attrs.get("multiscales")
        offered: list[str] = []
        for ms in multiscales if isinstance(multiscales, list) else []:
            datasets = [ds for ds in (ms.get("datasets") or [] if isinstance(ms, dict) else [])
                        if isinstance(ds, dict)]
            offered += [str(ds.get("path")) for ds in datasets]
            for ds in datasets:
                if str(ds.get("path")).strip("/") == self.path:
                    self.named, self.units = _named(ms.get("axes"), rank)
                    upper = ms.get("coordinateTransformations")
                    self.transform = _transform(rank, [ds.get("coordinateTransformations"), upper])
                    # every level of the image, for the errors that have to name the choices
                    self.levels = [(str(d.get("path")), _transform(rank, [d.get("coordinateTransformations"), upper]))
                                   for d in datasets]
                    self.axes = self._letters(stated)
                    return
        raise ValueError(f"{self.group}/.zattrs has no multiscales dataset with path {self.path!r} (it names "
                         f"{offered[:100]}): the url must be a level array directly inside an OME-Zarr v2 image group")

    def _letters(self, stated: object) -> str:
        """One of t, c, z, y, x per stored dimension: `stated` when the binding gives it, else what `.zattrs`
        names (a 5D image without names is tczyx, as before NGFF 0.3). An error lists the dimensions."""
        rank = len(self.shape)
        if stated is None:
            letters = STORED_AXES if self.named is None and rank == 5 else "".join(
                n if len(n) == 1 else "?" for n in self.named or ["?"] * rank)
            if _fits(letters, rank):
                return letters
            raise ValueError(f"{self.group}/.zattrs multiscales names the dimensions {self.named!r}, which are not "
                             f"{rank} distinct axes named t, c, z, y, x with y and x among them: name them with "
                             f"params.{self.param}, one letter per stored dimension (reason in the binding). "
                             f"{self.describe_dims()}")
        if isinstance(stated, str) and _fits(stated.lower(), rank):
            return stated.lower()
        raise ValueError(f"params.{self.param} {stated!r} does not name the stored dimensions of {self.url}: it "
                         f"takes {rank} distinct letters from t, c, z, y, x in storage order, y and x among them, "
                         f"e.g. {''.join(CANON[-rank:]) if rank <= 4 else STORED_AXES!r}. {self.describe_dims()}")

    def renamed(self, axes: str) -> "_Level":
        """This level with other letters on its dimensions; nothing else changes."""
        other = copy.copy(self)
        other.axes = axes
        return other

    def geometry(self, axis: str) -> tuple[float, float, str | None] | None:
        """(scale, translation, unit) of the dimension named `axis`, in nm when its unit is one this snippet knows
        (the unit is then 'nanometer'), else in the file's own unit; None when the level has no usable scale."""
        if self.transform is None:
            return None
        i = self.axes.index(axis)
        unit = self.units[i]
        factor = NM_PER_UNIT.get(str(unit))
        if factor is None:
            return self.transform[0][i], self.transform[1][i], unit
        return self.transform[0][i] * factor, self.transform[1][i] * factor, "nanometer"

    def voxel_nm(self) -> dict[str, float] | None:
        """The level's scale in nm per spatial axis, z first; None when a spatial axis has no scale or no known
        length unit."""
        found = {a: self.geometry(a) for a in CANON if a in self.axes and a != "c"}
        if any(g is None or g[2] != "nanometer" or g[0] <= 0 for g in found.values()):
            return None
        return {a: g[0] for a, g in found.items() if g is not None}

    def describe_levels(self) -> str:
        """The levels of this array's image, each with its scale and translation in storage order."""
        said = [f"{path}: scale {list(t[0])}, translation {list(t[1])}" if t else f"{path}: no scale"
                for path, t in self.levels[:100]]
        return (f"levels of {self.group} (in storage order, read here as {self.axes}; units "
                f"{sorted({str(u) for u in self.units})}): " + "; ".join(said))

    def describe_dims(self) -> str:
        """Every stored dimension of this level: its length, its chunk, the name `.zattrs` gives it, and what its
        scale makes of its length, which is what a name is checked against."""
        said = []
        for i, (n, c) in enumerate(zip(self.shape, self.chunks)):
            name = "no name" if self.named is None else f"named {self.named[i]!r}"
            if self.transform is None:
                where = "no scale"
            else:
                scale, shift = self.transform[0][i], self.transform[1][i]
                unit = self.units[i] or "(no unit)"
                where = f"scale {scale:g}, translation {shift:g}, extent {n * scale:g} {str(unit)[:40]}"
            said.append(f"dimension {i}: length {n}, chunk {c}, {name} in .zattrs, {where}")
        return f"{self.url} stores {'; '.join(said[:16])}"


class _OmeZarrArray:
    def __init__(self, io: IO, meta: _Level, pins: dict[str, int], grid: _Level | None):
        self._io, self._m = io, meta
        self._pins = pins                           # stored axis -> its one index
        self.axes = "".join(a for a in CANON if a in meta.axes and a not in pins)
        self.dtype = meta.stored.newbyteorder("=")
        # per stored dimension: the length it is presented with and the index its voxel 0 has there
        self._size: list[int] = list(meta.shape)
        self._shift: list[int] = [0] * len(meta.shape)
        if grid is not None:
            for a, s in _placement(meta, grid).items():
                i = meta.axes.index(a)
                self._size[i], self._shift[i] = grid.shape[grid.axes.index(a)], s
        own, chunk, shown = (dict(zip(meta.axes, v)) for v in (meta.shape, meta.chunks, self._size))
        self.shape: tuple[int, ...] = tuple(shown[a] for a in self.axes)
        self.voxel_size_nm: dict[str, float] | None = meta.voxel_nm()
        objects = -(-own["y"] // chunk["y"]) * -(-own["x"] // chunk["x"])      # under one y-x plane
        thick = int(np.prod([chunk[a] for a in meta.axes if a not in "yx"]))
        cheap = (objects <= PLANE_CHUNKS
                 and objects * thick * chunk["y"] * chunk["x"] * self.dtype.itemsize <= CACHE_BYTES
                 and shown["y"] * shown["x"] * self.dtype.itemsize <= PLANE_BYTES)
        self.access = "plane" if cheap else "chunk"
        self._missing: set[str] = set()             # chunk keys the server answered 404 for
        self._cache: dict[str, np.ndarray] = {}     # decoded chunks, oldest first

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        """numpy-style selection of the presented array: one int or slice per axis (an axis left out is whole), an
        int drops its axis. The block has the axes that are left in c, z, y, x order."""
        stored = self._m.axes
        sels: list[int | slice] = [self._pins[a] if a in self._pins else region.get(a, slice(None)) for a in stored]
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
        block = block[tuple(slice(None) if isinstance(s, slice) else 0 for s in sels)]
        kept = [a for a, s in zip(stored, sels) if isinstance(s, slice)]
        order = [kept.index(a) for a in CANON if a in kept]
        return block if order == sorted(order) else np.ascontiguousarray(block.transpose(order))

    def _box(self, lo: list[int], hi: list[int]) -> np.ndarray:
        """Voxels [lo, hi) of the presented grid, in storage order. Whatever lies outside the stored array, and
        every chunk of it that was never written, is fill_value; only the chunks under the box inside the array
        are fetched."""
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


def _named(listed: object, rank: int) -> tuple[list[str] | None, list[str | None]]:
    """What a multiscale's `axes` says of the stored dimensions (NGFF 0.4 objects, 0.3 names): the name of each,
    lower case, or None when it does not list one per dimension; and the unit of each."""
    items = listed if isinstance(listed, list) else []
    if len(items) != rank:
        return None, [None] * rank
    return ([str(a.get("name") if isinstance(a, dict) else a).lower()[:40] for a in items],
            [a.get("unit") if isinstance(a, dict) else None for a in items])


def _fits(letters: str, rank: int) -> bool:
    """`letters` names `rank` dimensions: distinct, from t c z y x, y and x among them."""
    return (len(letters) == rank and len(set(letters)) == rank and set(letters) <= set(STORED_AXES)
            and {"y", "x"} <= set(letters))


def _transform(rank: int, lists: list[object]) -> tuple[tuple[float, ...], tuple[float, ...]] | None:
    """(scale, translation) per stored dimension of a level: its own `coordinateTransformations` and then the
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


def _shifts(meta: _Level, grid: _Level) -> dict[str, int]:
    """Per spatial axis, the index on `grid` of `meta`'s voxel 0: (translation - grid translation) / scale. The
    two levels must have the same spatial axes and scale, and the shift must be whole voxels; an error names the
    levels of both images, so that a pair of levels that fits can be chosen."""
    choices = f"{meta.describe_levels()}. {grid.describe_levels()}"
    spatial = [a for a in meta.axes if a in "zyx"]
    if sorted(spatial) != sorted(a for a in grid.axes if a in "zyx"):
        raise ValueError(f"{meta.url} has axes {meta.axes}, params.grid {grid.url} has {grid.axes}: an array is "
                         "placed on a grid with the same spatial axes")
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


def _outside(meta: _Level, grid: _Level, shift: dict[str, int]) -> list[str]:
    """The spatial axes on which `meta`, placed at `shift`, has voxels outside `grid`."""
    return [a for a, s in shift.items()
            if s < 0 or s + meta.shape[meta.axes.index(a)] > grid.shape[grid.axes.index(a)]]


def _placement(meta: _Level, grid: _Level) -> dict[str, int]:
    """`_shifts`, refused when it rests on names nobody stated and they look swapped: the array has voxels
    outside the grid as `.zattrs` names its dimensions, and lies inside it whole with the same letters in
    another order. A binding that states the names (params.axes) is taken at its word."""
    shift = _shifts(meta, grid)
    outside = _outside(meta, grid, shift)
    if not outside or meta.stated:
        return shift
    spatial = [a for a in meta.axes if a in "zyx"]
    inside: list[str] = []
    for perm in itertools.permutations(spatial):
        letters = iter(perm)
        axes = "".join(next(letters) if a in "zyx" else a for a in meta.axes)
        if axes == meta.axes:
            continue
        other = meta.renamed(axes)
        try:
            if not _outside(other, grid, _shifts(other, grid)):
                inside.append(axes)
        except ValueError:      # this order is on no grid with params.grid
            continue
    if not inside:
        return shift
    raise ValueError(f"{meta.url} is stored as {list(meta.shape)}, named {meta.axes} by its .zattrs, and params.grid "
                     f"{grid.url} is {list(grid.shape)}, read as {grid.axes}: by these names "
                     f"{100 * _cut(meta, grid, shift):.0f} % of the array lies outside the grid (on {outside}), while "
                     f"with its dimensions named {' or '.join(inside)} it lies inside it whole. Names in a .zattrs "
                     f"can be wrong: state them with params.axes ({inside[0]!r} to transpose the array onto the "
                     f"grid, {meta.axes!r} to keep the .zattrs names and have the part outside cut off), or correct "
                     f"the grid's with params.grid_axes; reason in the binding. {meta.describe_dims()}. "
                     f"{grid.describe_dims()}")


def _cut(meta: _Level, grid: _Level, shift: dict[str, int]) -> float:
    """The share of `meta`'s voxels that lie outside `grid` when it is placed at `shift`."""
    kept = 1.0
    for a, s in shift.items():
        n = meta.shape[meta.axes.index(a)]
        kept *= max(min(s + n, grid.shape[grid.axes.index(a)]) - max(s, 0), 0) / n
    return 1.0 - kept


def _index(params: dict, key: str, meta: _Level) -> int | None:
    """params[key] as an index on the stored axis `key`, checked against its length; None when not given."""
    value = params.get(key)
    if value is None:
        return None
    if key not in meta.axes:
        raise ValueError(f"params.{key} is set but {meta.url} has no {key} axis (axes {meta.axes}). "
                         f"{meta.describe_dims()}")
    n = meta.shape[meta.axes.index(key)]
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < n:
        raise ValueError(f"params.{key} must be an index from 0 to {n - 1} on the {key} axis of {meta.url} "
                         f"(stored as {meta.axes} {meta.shape}), got {value!r}")
    return value


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one level array, got {len(src.urls)} urls")
    meta = _Level(io, src.urls[0], src.params.get("axes"), "axes")
    pins = {a: i for a in "tc" for i in [_index(src.params, a, meta)] if i is not None}
    if "t" in meta.axes and "t" not in pins:
        if meta.shape[meta.axes.index("t")] != 1:
            raise ValueError(f"{meta.url} has {meta.shape[meta.axes.index('t')]} timepoints (stored as {meta.axes} "
                             f"{meta.shape}); set params.t to the one to read (with a reason in the binding)")
        pins["t"] = 0
    grid = src.params.get("grid")
    if grid is not None and not isinstance(grid, str):
        raise ValueError(f"params.grid must be the url of an OME-Zarr v2 level array, got {grid!r}")
    if grid is None and src.params.get("grid_axes") is not None:
        raise ValueError("params.grid_axes names the dimensions of the array params.grid points to, and "
                         "params.grid is not set")
    return _OmeZarrArray(io, meta, pins,
                         _Level(io, grid, src.params.get("grid_axes"), "grid_axes") if grid is not None else None)
