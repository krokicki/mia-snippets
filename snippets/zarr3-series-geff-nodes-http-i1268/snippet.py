"""A time series kept as one Zarr v3 array over plain HTTP(S), and the nodes of a GEFF graph marked on its grid.

One url is a raw: a Zarr v3 array (its directory or its `zarr.json`), presented whole in the order t c z y x of
the axes it has, so a series is one array with a t axis and a region names one frame. Two urls are a label: the
same array and a GEFF graph (a Zarr v3 group with `attributes.geff`), whose nodes are marked on the array's grid,
one voxel each, holding the node's id; frame i of the label is the nodes whose t property is i, the index on the
array's t axis.

The axes are `params.axes`, else the `axes` of the image group one directory above the array (OME-Zarr
`multiscales`, under `attributes.ome` or `attributes` itself), else the array's `dimension_names`. The voxel size
is that group's `scale` for the array, in the unit its axes name or, where they name none, `params.unit`.

Chunk keys are derived from the metadata, so a host without directory listings (Hugging Face) works; a chunk the
host answers 404 for was never written and reads as `fill_value`.
"""
import json
import zlib
from itertools import product
from typing import BinaryIO, Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "zarr3-series-geff-nodes-http-i1268"
SHOWN_AXES = "tczyx"                             # the letters an axis may have, in the order they are presented
CACHE_BYTES = 256 << 20                          # decoded chunks kept per array (most recently used)
BATCH = 16                                       # chunks asked of the host in one call
NM_PER_UNIT = {"angstrom": 0.1, "picometer": 1e-3, "nanometer": 1.0, "micrometer": 1e3, "millimeter": 1e6,
               "centimeter": 1e7, "meter": 1e9}  # the OME-Zarr length units read
ABBREVIATED = {"a": "angstrom", "å": "angstrom", "pm": "picometer", "nm": "nanometer", "um": "micrometer",
               "µm": "micrometer", "μm": "micrometer", "micron": "micrometer", "mm": "millimeter",
               "cm": "centimeter", "m": "meter"}
INDEX_UNITS = (None, "", "pixel", "pixels", "px", "voxel", "voxels", "frame", "frames", "index")
DTYPES = ("bool", "int8", "int16", "int32", "int64", "uint8", "uint16", "uint32", "uint64", "float16", "float32",
          "float64")                             # the Zarr v3 data types read; each is numpy's name for itself


# ---------------------------------------------------------------------------------------------- bytes of the store

def _one(io: IO, url: str) -> bytes | None:
    """The object at `url`, or None when the host says it is not there (in a Zarr store: never written)."""
    def body(fh: BinaryIO) -> bytes:
        return fh.read()

    try:
        try:
            with io.open(url) as fh:
                return body(fh)
        except NeedsFetch:      # no Content-Length, or a server without Range: stage the object whole
            with io.fetch(url).open("rb") as fh:
                return body(fh)
    except Exception as e:      # io raises its HTTP client's status error; 404 and 410 alone are read as absence
        if getattr(getattr(e, "response", None), "status_code", None) in (404, 410):
            return None
        raise


def _bodies(io: IO, urls: list[str]) -> list[bytes | None]:
    """The objects at `urls`, in that order, asked together where the harness can (SPEC §2, `io.read_many`)."""
    many = getattr(io, "read_many", None)
    if many is not None and urls:
        try:
            return many(list(urls))
        except NeedsFetch:      # a host that gives no length or ignores Range: one at a time, staged whole
            pass
    return [_one(io, url) for url in urls]


def _base(url: str) -> str:
    """A node's url without the trailing slash or `zarr.json` it may be given with."""
    url = url.rstrip("/")
    return url[:-len("/zarr.json")] if url.endswith("/zarr.json") else url


def _document(body: bytes | None, url: str) -> dict | None:
    """A node's `zarr.json` as a mapping; None when the host has none there."""
    if body is None:
        return None
    try:
        doc = json.loads(body)
    except ValueError as e:
        raise ValueError(f"{url}/zarr.json is not JSON: {e}") from None
    if not isinstance(doc, dict):
        raise ValueError(f"{url}/zarr.json is not a JSON object")
    if doc.get("zarr_format") != 3:
        raise ValueError(f"{url}/zarr.json: zarr_format {doc.get('zarr_format')!r}, this snippet reads Zarr v3")
    return doc


def _mapping(value: object) -> dict:
    return value if isinstance(value, dict) else {}


# ----------------------------------------------------------------------------------------------- one Zarr v3 array

def _named(codec: object, where: str) -> tuple[str, dict]:
    """(name, configuration) of one entry of a `codecs` list: an object, or (Zarr 3.1) the bare name."""
    if isinstance(codec, str):
        return codec, {}
    if not isinstance(codec, dict) or not isinstance(codec.get("name"), str):
        raise ValueError(f"{where}: codec {codec!r} is not an object with a name")
    return codec["name"], _mapping(codec.get("configuration"))


class _Chain:
    """A codec chain that makes one chunk's bytes: any `transpose`s, `bytes`, then any of `blosc`, `zstd`, `gzip`."""

    def __init__(self, codecs: object, dtype: np.dtype, rank: int, where: str):
        self._orders: list[list[int]] = []                      # the transposes, in encoding order
        self._unpack: list[Callable[[bytes], bytes]] = []       # bytes -> bytes, in decoding order
        stored: np.dtype | None = None
        for codec in codecs if isinstance(codecs, list) else []:
            name, conf = _named(codec, where)
            if name == "transpose" and stored is None:
                order = conf.get("order")
                if not isinstance(order, list) or sorted(order) != list(range(rank)):
                    raise ValueError(f"{where}: transpose order {order!r} is not a permutation of {rank} axes")
                self._orders.append(order)
            elif name == "bytes" and stored is None:
                endian = conf.get("endian", "little")
                if endian not in ("little", "big"):
                    raise ValueError(f"{where}: bytes codec endian {endian!r}")
                stored = dtype.newbyteorder("<" if endian == "little" else ">")
            elif name == "blosc" and stored is not None:
                self._unpack.insert(0, lambda b: bytes(imagecodecs.blosc_decode(b)))
            elif name == "zstd" and stored is not None:
                self._unpack.insert(0, lambda b: bytes(imagecodecs.zstd_decode(b)))
            elif name == "gzip" and stored is not None:
                self._unpack.insert(0, lambda b: zlib.decompress(b, 31))
            else:
                raise ValueError(f"{where}: codec {name!r} is not read here, or not at this place of {codecs!r}: "
                                 "this snippet reads [transpose ...] bytes [blosc | zstd | gzip ...], a chunk an "
                                 "object; shards (sharding_indexed) and checksums (crc32c) are not read")
        if stored is None:
            raise ValueError(f"{where}: codecs {codecs!r} have no bytes codec")
        self._stored = stored

    def decode(self, data: bytes, shape: tuple[int, ...], where: str) -> np.ndarray:
        """The chunk of `shape` (always whole, as Zarr v3 stores it) in the native byte order."""
        for unpack in self._unpack:
            data = unpack(data)
        if len(data) != int(np.prod(shape)) * self._stored.itemsize:
            raise ValueError(f"{where}: {len(data)} bytes decoded, a {self._stored} chunk of {list(shape)} holds "
                             f"{int(np.prod(shape)) * self._stored.itemsize}")
        for order in self._orders:                              # the shape as the bytes codec saw it
            shape = tuple(shape[i] for i in order)
        chunk = np.frombuffer(data, self._stored).reshape(shape)
        for order in reversed(self._orders):
            chunk = chunk.transpose(np.argsort(order))
        return chunk.astype(self._stored.newbyteorder("="), copy=False)


def _ints(listed: object) -> tuple[int, ...]:
    """A shape from metadata; () when it is not a list of whole numbers that are not negative."""
    if not isinstance(listed, list) or not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0
                                               for n in listed):
        return ()
    return tuple(listed)


def _fill(value: object, dtype: np.dtype, url: str) -> np.generic:
    """Zarr v3 `fill_value` as a scalar of `dtype`: a JSON number or boolean, and for a float also "NaN",
    "Infinity", "-Infinity" or its bits as a hex string ("0x7fc00000")."""
    if dtype.kind == "f" and isinstance(value, str):
        if value in ("NaN", "Infinity", "-Infinity"):
            return dtype.type(value.replace("Infinity", "inf"))
        if value.startswith("0x") and len(value) == 2 + 2 * dtype.itemsize:
            return np.frombuffer(bytes.fromhex(value[2:]), dtype.newbyteorder(">"))[0].astype(dtype)
    is_bool = isinstance(value, bool)
    if (dtype.kind == "b" and is_bool) or (dtype.kind == "f" and isinstance(value, (int, float)) and not is_bool):
        return dtype.type(value)
    if dtype.kind in "iu" and isinstance(value, float) and value.is_integer():
        value = int(value)                                  # 0.0 written for an integer type
    if dtype.kind in "iu" and isinstance(value, int) and not is_bool \
            and np.iinfo(dtype).min <= value <= np.iinfo(dtype).max:
        return dtype.type(value)
    raise ValueError(f"{url}: fill_value {value!r} is not a value of {dtype}")


class _Stored:
    """One Zarr v3 array with a regular grid of chunks, an object each: its metadata, and its voxels by box."""

    def __init__(self, io: IO, url: str, meta: dict):
        self._io, self.url = io, url
        if meta.get("node_type") != "array":
            raise ValueError(f"{url}/zarr.json: node_type {meta.get('node_type')!r} is not an array")
        if meta.get("data_type") not in DTYPES:
            raise ValueError(f"{url}: data_type {meta.get('data_type')!r} is not one of {', '.join(DTYPES)}")
        self.dtype = np.dtype(meta["data_type"])
        self.shape = _ints(meta.get("shape"))
        rank = len(self.shape)
        grid = _mapping(meta.get("chunk_grid"))
        if grid.get("name") != "regular":
            raise ValueError(f"{url}: chunk_grid {meta.get('chunk_grid')!r} is not a regular grid")
        self.chunks = _ints(_mapping(grid.get("configuration")).get("chunk_shape"))
        if not rank or len(self.chunks) != rank or min(self.chunks) < 1:
            raise ValueError(f"{url}: shape {meta.get('shape')!r} with chunk_shape {list(self.chunks)}")
        if meta.get("storage_transformers"):
            raise ValueError(f"{url}: storage_transformers {meta['storage_transformers']!r} are not supported")
        encoding = _mapping(meta.get("chunk_key_encoding"))
        kind = encoding.get("name", "default")
        if kind not in ("default", "v2"):
            raise ValueError(f"{url}: chunk_key_encoding {meta.get('chunk_key_encoding')!r} is not default or v2")
        separator = _mapping(encoding.get("configuration")).get("separator", "/" if kind == "default" else ".")
        if separator not in ("/", "."):
            raise ValueError(f"{url}: chunk key separator {separator!r}")
        self._prefix, self._separator = ["c"] if kind == "default" else [], separator
        self._fill = _fill(meta.get("fill_value"), self.dtype, url)
        self.names = meta.get("dimension_names")
        self._chain = _Chain(meta.get("codecs"), self.dtype, rank, url)
        self._absent: set[tuple[int, ...]] = set()                      # chunks that were never written
        self._cache: dict[tuple[int, ...], np.ndarray] = {}             # decoded chunks, oldest first

    def key(self, cidx: tuple[int, ...]) -> str:
        """The url of the chunk object at grid position `cidx`."""
        return f"{self.url}/" + self._separator.join(self._prefix + [str(k) for k in cidx])

    def whole(self) -> np.ndarray:
        return self.select([slice(None)] * len(self.shape))

    def select(self, sels: list[int | slice]) -> np.ndarray:
        """numpy-style selection of the stored array, one int or slice per stored axis; an int drops its axis."""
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
        """Voxels [lo, hi) of the stored array; what was never written is fill_value. The chunks under the box
        that are not held are asked of the host together, BATCH at a time."""
        out = np.full([h - l for l, h in zip(lo, hi)], self._fill, self.dtype)
        under = list(product(*[range(l // c, (h - 1) // c + 1) for l, h, c in zip(lo, hi, self.chunks)]))
        for start in range(0, len(under), BATCH):
            batch = under[start:start + BATCH]
            held = {cidx: self._held(cidx) for cidx in batch if cidx in self._cache}
            asked = [cidx for cidx in batch if cidx not in held and cidx not in self._absent]
            bodies = dict(zip(asked, _bodies(self._io, [self.key(cidx) for cidx in asked])))
            for cidx in batch:
                chunk = held[cidx] if cidx in held else self._decoded(cidx, bodies[cidx]) if cidx in bodies else None
                if chunk is None:
                    continue
                src, dst = [], []
                for k, c, l, h in zip(cidx, self.chunks, lo, hi):
                    first, last = max(l, k * c), min(h, (k + 1) * c)
                    src.append(slice(first - k * c, last - k * c))
                    dst.append(slice(first - l, last - l))
                out[tuple(dst)] = chunk[tuple(src)]
        return out

    def _held(self, cidx: tuple[int, ...]) -> np.ndarray:
        self._cache[cidx] = self._cache.pop(cidx)           # most recently used last
        return self._cache[cidx]

    def _decoded(self, cidx: tuple[int, ...], body: bytes | None) -> np.ndarray | None:
        """The chunk at `cidx` from its object's bytes, kept; None when the host has no such object."""
        if body is None:
            self._absent.add(cidx)
            return None
        chunk = self._chain.decode(body, self.chunks, self.key(cidx))
        self._cache[cidx] = chunk
        while len(self._cache) > 1 and sum(c.nbytes for c in self._cache.values()) > CACHE_BYTES:
            del self._cache[next(iter(self._cache))]
        return chunk


# ------------------------------------------------------------ the grid: axes, voxel size, what a read costs

def _datasets(group: dict) -> list[tuple[dict, dict]]:
    """(multiscale, dataset) for every dataset the image group's `multiscales` name, under `attributes.ome`
    (OME-Zarr 0.5) or `attributes` itself (as 0.4 keeps them, and as the tested Zarr v3 stores do)."""
    attrs = _mapping(group.get("attributes"))
    listed = _mapping(attrs.get("ome")).get("multiscales", attrs.get("multiscales"))
    found = []
    for ms in listed if isinstance(listed, list) else []:
        datasets = _mapping(ms).get("datasets")
        for dataset in datasets if isinstance(datasets, list) else []:
            if isinstance(dataset, dict) and isinstance(dataset.get("path"), str):
                found.append((ms, dataset))
    return found


def _scale(transforms: object, rank: int, where: str) -> list[float] | None:
    """The `scale` of a coordinateTransformations list; a translation or identity beside it does not change a
    voxel's size. None when the list has no scale; anything else in it is refused."""
    scale = None
    for step in transforms if isinstance(transforms, list) else []:
        kind = _mapping(step).get("type")
        if kind == "scale":
            values = step.get("scale")
            if not isinstance(values, list) or len(values) != rank or not all(
                    isinstance(v, (int, float)) and not isinstance(v, bool) and np.isfinite(v) and v > 0
                    for v in values):
                raise ValueError(f"{where}: scale {values!r} is not {rank} positive numbers")
            scale = [float(a) * float(b) for a, b in zip(scale or [1.0] * rank, values)]
        elif kind not in ("translation", "identity"):
            raise ValueError(f"{where}: coordinateTransformations {transforms!r} hold a {kind!r}; this snippet "
                             "reads scale, translation and identity")
    return scale


def _length_unit(text: object) -> str | None:
    """A unit's name as NM_PER_UNIT has it ("um", "microns", "Micrometre" are micrometer); None when it is no
    length unit read here."""
    if not isinstance(text, str):
        return None
    name = text.strip().lower().replace("metre", "meter")
    for known in (name, name[:-1] if name.endswith("s") else name):
        if ABBREVIATED.get(known, known) in NM_PER_UNIT:
            return ABBREVIATED.get(known, known)
    return None


def _fits(names: object, rank: int) -> bool:
    return (isinstance(names, (list, str)) and len(names) == rank and len(set(names)) == rank
            and all(n in tuple(SHOWN_AXES) for n in names) and {"y", "x"} <= set(names))


def _lowered(names: object) -> object:
    return [n.strip().lower() if isinstance(n, str) else n for n in names] if isinstance(names, list) else names


class _Grid:
    """The array a raw reads and a label is marked on: its stored axes, its voxel size and its scale per axis."""

    def __init__(self, io: IO, stored: _Stored, params: dict):
        self.stored, url, rank = stored, stored.url, len(stored.shape)
        parent, _, name = url.rpartition("/")
        group = _document(_bodies(io, [f"{parent}/zarr.json"])[0], parent) if "://" in parent.rstrip("/") else None
        ms, dataset = next(((ms, d) for ms, d in _datasets(group or {}) if d["path"].strip("/") == name), ({}, {}))
        where = f"{parent}/zarr.json multiscales, dataset {name!r}"
        listed = ms.get("axes")
        ome_names = _lowered([a.get("name") if isinstance(a, dict) else a for a in listed]) \
            if isinstance(listed, list) else None
        ome_units = [a.get("unit") if isinstance(a, dict) else None for a in listed] \
            if isinstance(listed, list) and len(listed) == rank else [None] * rank
        own, outer = _scale(dataset.get("coordinateTransformations"), rank, where), \
            _scale(ms.get("coordinateTransformations"), rank, where)
        scale = [a * b for a, b in zip(own, outer or [1.0] * rank)] if own else None
        says = (f"shape {list(stored.shape)}, dimension_names {stored.names!r}; the group above it "
                + (f"names it in multiscales with axes {listed!r} and scale {scale!r}" if dataset
                   else "has no zarr.json" if group is None
                   else f"does not name it in multiscales (datasets {[d['path'] for _, d in _datasets(group)]})"))

        given = params.get("axes")
        if given is not None:
            if not isinstance(given, str) or not _fits(given, rank):
                raise ValueError(f"params.axes must name the {rank} axes of {url} in stored order, distinct "
                                 f"letters from t, c, z, y, x with y and x among them, got {given!r}. The array "
                                 f"has {says}")
            self.axes = given
        elif _fits(ome_names, rank):
            self.axes = "".join(ome_names)
        elif _fits(_lowered(stored.names), rank):
            self.axes = "".join(_lowered(stored.names))
        else:
            raise ValueError(f"{url} does not say what its {rank} axes are: {says}. Set params.axes to the stored "
                             "order of the axes as letters from t, c, z, y, x (tzyx), from what the dataset's "
                             "documents say, with a reason in the binding")
        self.size = dict(zip(self.axes, stored.shape))
        self.scale = dict(zip(self.axes, scale)) if scale else None    # per axis, in the unit of that axis

        unit, space = params.get("unit"), [a for a in self.axes if a in "zyx"]
        stated = {a: _length_unit(u) for a, u in zip(self.axes, ome_units)}
        offers = f"one of {', '.join(NM_PER_UNIT)} (or {', '.join(ABBREVIATED)})"
        if unit is not None:
            known = _length_unit(unit)
            if known is None:
                raise ValueError(f"params.unit {unit!r} is not a length unit read here: {offers}")
            if scale is None:
                raise ValueError(f"params.unit is set but {url} has no scale to take it: {says}")
            if any(u is not None for a, u in zip(self.axes, ome_units) if a in space):
                raise ValueError(f"params.unit is set but the group above {url} names the units of its axes "
                                 f"itself ({listed!r}): leave params.unit out")
            stated = {a: known for a in space}
        if scale is not None and all(stated[a] is not None for a in space):
            self.voxel_size_nm: dict[str, float] | None = {a: self.scale[a] * NM_PER_UNIT[stated[a]] for a in space}
        else:
            self.voxel_size_nm = None

    def shown(self, without: str = "") -> str:
        return "".join(a for a in SHOWN_AXES if a in self.axes and a not in without)

    def access(self) -> str:
        """What a read costs: `frame` where a chunk holds every plane of a time point (`file` without a t axis),
        `plane` where it holds one whole plane, else `chunk`."""
        chunk = dict(zip(self.axes, self.stored.chunks))
        if any(chunk[a] < self.size[a] for a in "yx"):
            return "chunk"
        if "z" not in self.axes or chunk["z"] == 1:
            return "plane"
        if chunk["z"] < self.size["z"]:
            return "chunk"
        return "frame" if "t" in self.axes else "file"


class _Series:
    """The array itself, presented in the order t c z y x of the axes it has."""

    def __init__(self, grid: _Grid):
        self._grid = grid
        self.axes = grid.shown()
        self.shape: tuple[int, ...] = tuple(grid.size[a] for a in self.axes)
        self.dtype = grid.stored.dtype
        self.voxel_size_nm = grid.voxel_size_nm
        self.access = grid.access()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        stored = self._grid.axes
        sels = [region.get(a, slice(None)) for a in stored]
        block = self._grid.stored.select(sels)
        left = [a for a, s in zip(stored, sels) if isinstance(s, slice)]        # the block's axes, as stored
        return np.ascontiguousarray(block.transpose([left.index(a) for a in SHOWN_AXES if a in left]))


# ------------------------------------------------------------------------------------------------ the GEFF graph

def _column(io: IO, url: str, body: bytes | None, count: int | None, what: str) -> np.ndarray:
    """A one-dimensional numeric array of the graph, read whole (`count` values where that is known)."""
    meta = _document(body, url)
    if meta is None:
        raise FileNotFoundError(f"{url}/zarr.json not found (HTTP 404): the graph has no {what} there")
    stored = _Stored(io, url, meta)
    if len(stored.shape) != 1 or stored.dtype.kind not in "iuf" or count not in (None, stored.shape[0]):
        raise ValueError(f"{url}: {what} is {stored.dtype} {list(stored.shape)}, not one number a node"
                         + ("" if count is None else f" ({count} nodes)"))
    return stored.whole()


def _nodes(io: IO, url: str, doc: dict, grid: _Grid) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """(ids, voxel index per axis of the label) of the graph's nodes, checked against the grid."""
    geff = _mapping(_mapping(doc.get("attributes")).get("geff"))
    listed = geff.get("axes") if isinstance(geff.get("axes"), list) else []
    by_name = {a["name"].strip().lower(): a for a in listed if isinstance(a, dict) and isinstance(a.get("name"), str)}
    props = sorted(_mapping(geff.get("node_props_metadata")))
    wanted = grid.shown(without="c")
    offers = (f"the graph (geff_version {geff.get('geff_version')!r}) has the axes "
              f"{[a.get('name') if isinstance(a, dict) else a for a in listed]} and the node properties {props}")
    prop: dict[str, str] = {}
    for axis in wanted:
        entry = by_name.get(axis)
        if entry is None and (listed or axis not in props):
            raise ValueError(f"{url}: no axis of the graph is named {axis!r}, an axis of {grid.stored.url} "
                             f"(stored axes {grid.axes}, shape {list(grid.stored.shape)}); {offers}. This snippet "
                             "pairs the graph's axes with the array's by name")
        prop[axis] = entry["name"] if entry else axis
        if entry is None:
            continue
        unit = entry.get("unit")
        if (unit.strip().lower() if isinstance(unit, str) else unit) not in INDEX_UNITS:
            raise ValueError(f"{url}: the graph's axis {axis!r} is in {unit!r}, so its node property is a "
                             f"position in that unit and not an index into {grid.stored.url}; this snippet marks "
                             f"voxel indices (unit null, pixel, voxel, frame)")
        if entry.get("offset") not in (None, 0, 0.0):
            raise ValueError(f"{url}: the graph's axis {axis!r} has offset {entry.get('offset')!r}; this snippet "
                             "marks voxel indices of a graph whose origin is the array's (offset null or 0)")
        stated, mine = entry.get("scale"), grid.scale[axis] if grid.scale else None
        if isinstance(stated, (int, float)) and not isinstance(stated, bool) and stated != 1 and mine is not None \
                and abs(stated - mine) > 1e-6 * abs(mine):
            raise ValueError(f"{url}: the graph's axis {axis!r} has scale {stated!r} and {grid.stored.url} has "
                             f"{mine!r} (its group's multiscales): the graph is not on this array's grid. Bind the "
                             "array the graph was made on")

    urls = [f"{url}/nodes/ids"] + [f"{url}/nodes/props/{prop[a]}/values" for a in wanted]
    metas = _bodies(io, [f"{u}/zarr.json" for u in urls])
    ids = _column(io, urls[0], metas[0], None, "nodes/ids")
    if ids.dtype.kind not in "iu":
        raise ValueError(f"{urls[0]}: node ids are {ids.dtype}, not whole numbers")
    count = len(ids)
    if count and (int(ids.min()) < 1 or len(np.unique(ids)) != count):
        raise ValueError(f"{urls[0]}: the {count} node ids are from {int(ids.min())} to {int(ids.max())}, "
                         f"{len(np.unique(ids))} of them distinct; a label needs each node its own id above 0 "
                         "(0 is the background)")
    at: dict[str, np.ndarray] = {}
    for axis, u, meta in zip(wanted, urls[1:], metas[1:]):
        values = _column(io, u, meta, count, f"node property {prop[axis]!r}")
        if values.dtype.kind == "f":
            if not np.isfinite(values).all():
                raise ValueError(f"{u}: {int((~np.isfinite(values)).sum())} of {count} nodes have no finite value")
            values = np.floor(values.astype(np.float64) + 0.5)      # the voxel whose centre is nearest
        at[axis] = values.astype(np.int64)
    outside = np.zeros(count, bool)
    for axis in wanted:
        outside |= (at[axis] < 0) | (at[axis] >= grid.size[axis])
    spans = ", ".join(f"{a} {int(at[a].min())}..{int(at[a].max())} of 0..{grid.size[a] - 1}" for a in wanted) \
        if count else "no nodes"
    if outside.any():
        first = int(np.flatnonzero(outside)[0])
        raise ValueError(f"{url}: {int(outside.sum())} of {count} nodes lie outside {grid.stored.url} (the nodes "
                         f"span {spans}); the first is node {int(ids[first])} at "
                         f"{', '.join(f'{a} {int(at[a][first])}' for a in wanted)}. The graph is not on this "
                         "array's grid, or its node properties are not voxel indices")
    if count:
        places, held = np.unique(np.stack([at[a] for a in wanted]), axis=1, return_counts=True)
        if len(held) != count:
            twice = places[:, held > 1][:, 0]
            raise ValueError(f"{url}: {int((held > 1).sum())} voxels hold more than one node, the first at "
                             f"{', '.join(f'{a} {int(v)}' for a, v in zip(wanted, twice))}; one id a voxel can "
                             "be marked, so a node would be lost")
    return ids, at


class _Marks:
    """The nodes as a label on the grid: 0, and a node's id at its voxel."""

    def __init__(self, grid: _Grid, ids: np.ndarray, at: dict[str, np.ndarray]):
        self.axes = grid.shown(without="c")
        self.shape: tuple[int, ...] = tuple(grid.size[a] for a in self.axes)
        self.dtype = np.dtype(np.uint32 if not len(ids) or int(ids.max()) <= np.iinfo(np.uint32).max
                              else np.uint64)
        self.voxel_size_nm = grid.voxel_size_nm
        self.access = "plane"                               # painting costs no bytes; a plane can be searched
        order = np.argsort(at[self.axes[0]], kind="stable")     # by frame, where the label has frames
        self._ids = ids[order].astype(self.dtype)
        self._at = {a: v[order] for a, v in at.items()}

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        first, last = 0, len(self._ids)
        sels = [region.get(a, slice(None)) for a in self.axes]
        if not isinstance(sels[0], slice):                  # one frame: the run of its nodes
            index = range(self.shape[0])[sels[0]]
            first, last = (int(i) for i in np.searchsorted(self._at[self.axes[0]], [index, index + 1]))
        keep, where, shape = np.ones(last - first, bool), [], []
        for axis, extent, sel in zip(self.axes, self.shape, sels):
            values = self._at[axis][first:last]
            if not isinstance(sel, slice):
                keep &= values == range(extent)[sel]        # an index out of range raises IndexError, like numpy
                continue
            picked = range(extent)[sel]
            shape.append(len(picked))
            steps = (values - picked.start) // picked.step if len(picked) else np.zeros(len(values), np.int64)
            keep &= ((values - picked.start) % picked.step == 0) & (steps >= 0) & (steps < len(picked)) \
                if len(picked) else False
            where.append(steps)
        out = np.zeros(shape, self.dtype)
        if where:
            out[tuple(steps[keep] for steps in where)] = self._ids[first:last][keep]
        elif keep.any():
            out[()] = self._ids[first:last][keep][0]
        return out


# ----------------------------------------------------------------------------------------------------- opening

def _levels(url: str, doc: dict) -> str:
    """What an image group says of the arrays below it, for the error that refuses the group."""
    found = [f"{url}/{d['path'].strip('/')}" for _, d in _datasets(doc)]
    return ("it names the arrays " + ", ".join(found[:20]) + (" ..." if len(found) > 20 else "")) if found else \
        f"it names no arrays (attributes keys {sorted(_mapping(doc.get('attributes')))})"


def open_array(src: Source, io: IO) -> Array:
    urls = [_base(u) for u in src.urls]
    if len(urls) not in (1, 2):
        raise ValueError(f"{NAME} reads a raw from one url (a Zarr v3 array) and a label from two (a GEFF graph "
                         f"and the array of its raw), got {len(urls)} urls")
    docs = [_document(body, url) for url, body in zip(urls, _bodies(io, [f"{u}/zarr.json" for u in urls]))]
    arrays, graphs = [], []
    for url, doc in zip(urls, docs):
        if doc is None:
            raise FileNotFoundError(f"{url}/zarr.json not found (HTTP 404): a url must be a Zarr v3 array or a GEFF "
                                    "graph, as its directory or its zarr.json; a Zarr v2 node has no zarr.json and "
                                    "is not read by this snippet")
        if doc.get("node_type") == "array":
            arrays.append((url, doc))
        elif isinstance(_mapping(doc.get("attributes")).get("geff"), dict):
            graphs.append((url, doc))
        else:
            raise ValueError(f"{url}/zarr.json is a group that is neither an array nor a GEFF graph (no "
                             f"attributes.geff): {_levels(url, doc)}. Bind an array's own directory or zarr.json")
    if len(arrays) != 1 or len(graphs) != len(urls) - 1:
        raise ValueError(f"{NAME} reads a raw from one url, a Zarr v3 array, and a label from two, a GEFF graph "
                         f"and the array of its raw, in either order; got {len(arrays)} arrays "
                         f"({[u for u, _ in arrays]}) and {len(graphs)} graphs ({[u for u, _ in graphs]})")
    grid = _Grid(io, _Stored(io, *arrays[0]), src.params)
    if not graphs:
        return _Series(grid)
    return _Marks(grid, *_nodes(io, *graphs[0], grid))
