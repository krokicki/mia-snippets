"""One dataset of an N5 container (one array, e.g. one level of a multiscale) at a plain HTTP(S) URL, block by block.

The URL is the dataset's directory or its `attributes.json` object (`<container>.n5/<group>/s1/attributes.json`).
Everything comes from that one document: `dimensions`, `blockSize`, `dataType` and `compression`, and where it has
them the axis names and the voxel size (`transform`, `pixelResolution`). N5 stores an array with its first
dimension varying fastest and conventionally names its dimensions x, y, z; the array is presented with the
dimensions reversed (z, y, x), which is the order its blocks hold in C order and the order of a Zarr or TIFF array
of the same volume. Block objects are named `<dataset>/<i0>/<i1>/...` by block index in N5 order, so no directory
listing is needed (an S3 bucket over https); an object the server answers 404 for is a block that was never
written and reads as 0. A stored offset (`transform.translate`) is not applied: `read` returns the stored voxels at
their own index.
"""
import bz2
import json
import lzma
import zlib
from typing import Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "n5-http-i355"
DTYPES = ("uint8", "uint16", "uint32", "uint64", "int8", "int16", "int32", "int64", "float32", "float64")
CACHE_BYTES = 256 << 20             # decoded blocks kept per array (most recently used)
OFFERED = 16                        # datasets of a group that an error describes at most
NM_PER_UNIT = {"nm": 1.0, "nanometer": 1.0, "nanometers": 1.0, "nanometre": 1.0, "nanometres": 1.0,
               "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "microns": 1e3, "micrometer": 1e3,
               "micrometers": 1e3, "micrometre": 1e3, "micrometres": 1e3,
               "mm": 1e6, "millimeter": 1e6, "millimeters": 1e6, "cm": 1e7, "centimeter": 1e7, "centimeters": 1e7,
               "m": 1e9, "meter": 1e9, "meters": 1e9, "angstrom": 0.1, "angstroms": 0.1, "å": 0.1}
# compression type -> (block data, the bytes the block must decode to) -> at most one byte more than that
DECODERS: dict[str, Callable[[bytes, int], bytes]] = {
    "raw": lambda b, want: b,
    "gzip": lambda b, want: zlib.decompressobj(47).decompress(b, want + 1),     # gzip or zlib (useZlib), by header
    "bzip2": lambda b, want: bz2.BZ2Decompressor().decompress(b, want + 1),
    "xz": lambda b, want: lzma.LZMADecompressor().decompress(b, want + 1),
    "zstd": lambda b, want: bytes(imagecodecs.zstd_decode(b)),
    "blosc": lambda b, want: bytes(imagecodecs.blosc_decode(b)),
}


class _Meta:
    """One dataset's `attributes.json`, with every per-dimension value turned from N5 order into presented order
    (reversed: the last N5 dimension first)."""

    def __init__(self, url: str, attrs: dict, axes: object = None):
        self.url = url
        where = f"{url}/attributes.json"
        dims, block = attrs.get("dimensions"), attrs.get("blockSize")
        if not _integers(dims) or not _integers(block) or len(block) != len(dims) or not dims:
            raise ValueError(f"{where}: dimensions {dims!r} with blockSize {block!r} are not two lists of positive "
                             "integers of one length")
        self.shape: tuple[int, ...] = tuple(dims[::-1])
        self.block: tuple[int, ...] = tuple(block[::-1])
        if attrs.get("dataType") not in DTYPES:
            raise ValueError(f"{where}: dataType {attrs.get('dataType')!r} is not one of {list(DTYPES)}")
        self.stored = np.dtype(attrs["dataType"]).newbyteorder(">")     # N5 blocks are big-endian
        compression = attrs.get("compression")
        kind = compression.get("type") if isinstance(compression, dict) else attrs.get("compressionType")
        if kind not in DECODERS:
            raise ValueError(f"{where}: compression {compression if compression is not None else kind!r} is not "
                             f"one of {sorted(DECODERS)}")
        self.compression: str = kind
        self.decode = DECODERS[kind]
        self.axes = _axes(where, attrs, len(self.shape), axes)
        self.voxel_nm = _voxel_nm(attrs, self.axes)

    def describe(self) -> str:
        voxel = f"voxel size {self.voxel_nm} nm" if self.voxel_nm else "no voxel size"
        return f"{self.axes} {self.shape} {self.stored.name}, {voxel}"


class _N5Array:
    def __init__(self, io: IO, meta: _Meta):
        self._io, self._m = io, meta
        self.axes = meta.axes
        self.shape: tuple[int, ...] = meta.shape
        self.dtype = meta.stored.newbyteorder("=")
        self.access = "chunk"
        self.voxel_size_nm: dict[str, float] | None = meta.voxel_nm
        self._missing: set[str] = set()             # block keys the server answered 404 for
        self._cache: dict[str, np.ndarray] = {}     # decoded blocks, oldest first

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
        """Voxels [lo, hi) in presented order; a block that was never written is 0, as is whatever a block that
        is stored smaller than blockSize does not hold."""
        m = self._m
        out = np.zeros([h - l for l, h in zip(lo, hi)], self.dtype)
        spans = [range(l // c, (h - 1) // c + 1) for l, h, c in zip(lo, hi, m.block)]
        for at in np.ndindex(*[len(s) for s in spans]):
            cidx = [s[i] for s, i in zip(spans, at)]
            block = self._block(cidx)
            if block is None:
                continue
            src, dst = [], []
            for k, c, n, l, h in zip(cidx, m.block, block.shape, lo, hi):
                start, stop = max(l, k * c), min(h, k * c + n)
                src.append(slice(start - k * c, stop - k * c))
                dst.append(slice(start - l, stop - l))
            if all(s.stop > s.start for s in src):
                out[tuple(dst)] = block[tuple(src)]
        return out

    def _block(self, cidx: list[int]) -> np.ndarray | None:
        """One decoded block in presented order, with the shape its header states, or None when it was never
        written. Its object is `<dataset>/<i0>/<i1>/...`, the block's index in N5 order."""
        m = self._m
        key = "/".join(str(k) for k in cidx[::-1])
        if key in self._missing:
            return None
        if key in self._cache:
            self._cache[key] = self._cache.pop(key)     # most recently used last
            return self._cache[key]
        body = _body(self._io, f"{m.url}/{key}")
        if body is None:
            self._missing.add(key)
            return None
        block = _decode(body, m, f"{m.url}/{key}")
        self._cache[key] = block
        while len(self._cache) > 1 and sum(b.nbytes for b in self._cache.values()) > CACHE_BYTES:
            del self._cache[next(iter(self._cache))]
        return block


def _decode(body: bytes, m: _Meta, url: str) -> np.ndarray:
    """An N5 block object as an array in presented order.

    The object is a big-endian header, uint16 mode (0: a plain block), uint16 number of dimensions and one uint32
    per dimension, the size the block holds in N5 order (a block at the array's edge may be stored cut there),
    followed by the compressed data: the block's values, big-endian, the first N5 dimension varying fastest."""
    rank = len(m.block)
    head = np.frombuffer(body[:4], ">u2")
    if len(head) < 2:
        raise ValueError(f"{url}: {len(body)} bytes are not an N5 block")
    mode, ndim = int(head[0]), int(head[1])
    if mode != 0:
        kind = {1: "varlength", 2: "object"}.get(mode, "unknown")
        raise ValueError(f"{url}: N5 block mode {mode} ({kind}); this snippet reads plain blocks (mode 0)")
    if ndim != rank or len(body) < 4 + 4 * ndim:
        raise ValueError(f"{url}: the block header states {ndim} dimensions in {len(body)} bytes, the dataset "
                         f"has {rank}")
    held = tuple(int(n) for n in np.frombuffer(body, ">u4", ndim, 4))[::-1]
    if any(not 1 <= n <= b for n, b in zip(held, m.block)):
        raise ValueError(f"{url}: the block header states a size of {list(held[::-1])}, blockSize is "
                         f"{list(m.block[::-1])}")
    want = int(np.prod(held)) * m.stored.itemsize
    data = m.decode(body[4 + 4 * ndim:], want)
    if len(data) != want:
        raise ValueError(f"{url}: {'more than ' if len(data) > want else ''}{min(len(data), want)} bytes decoded "
                         f"({m.compression}), a {m.stored.name} block of {list(held[::-1])} holds {want}")
    return np.frombuffer(data, m.stored).reshape(held)


def _dataset_url(url: str) -> str:
    """The dataset directory's url without a trailing slash, from the directory url or its `attributes.json` url."""
    url = url.rstrip("/")
    return url[:-len("/attributes.json")] if url.endswith("/attributes.json") else url


def _body(io: IO, url: str) -> bytes | None:
    """The whole object, or None when the server says 404 (in an N5 container: this key was never written)."""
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
    try:
        doc = json.loads(data)
    except ValueError:          # not JSON, or not text
        doc = None
    if not isinstance(doc, dict):
        raise ValueError(f"{url} is not a JSON object")
    return doc


def _integers(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(v, int) and not isinstance(v, bool) and v >= 1 for v in value)


def _numbers(value: object, count: int) -> bool:
    return isinstance(value, list) and len(value) == count and \
        all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value)


def _c_order(transform: dict, value: list) -> list:
    """A per-axis list of a `transform` in presented order. The transform lists its axes in C order (z, y, x: the
    presented order) unless its `order` is "F", which is N5's own."""
    return value[::-1] if transform.get("order") == "F" else value


def _axes(where: str, attrs: dict, rank: int, override: object) -> str:
    """The axis letters in presented order: `params.axes`; else the names the dataset states, `transform.axes`
    (in the transform's order) or `axes` (in N5 order); else N5's convention x, y(, z), which is yx or zyx."""
    def fit(axes: str) -> bool:
        return len(axes) == rank and set(axes) <= set("czyx") and len(set(axes)) == rank and {"y", "x"} <= set(axes)

    dims = attrs.get("dimensions")
    if override is not None:
        if not isinstance(override, str) or not fit(override):
            raise ValueError(f"params.axes {override!r} does not fit {where}: it must be {rank} distinct letters of "
                             f"c, z, y, x with y and x among them, one per dimension in reversed N5 order; the "
                             f"dataset's dimensions reversed are {dims[::-1]} (dimensions {dims})")
        return override
    transform = attrs.get("transform")
    if isinstance(transform, dict) and isinstance(transform.get("axes"), list):
        source, names = "transform.axes", _c_order(transform, transform["axes"])
    elif isinstance(attrs.get("axes"), list):
        source, names = "axes", attrs["axes"][::-1]
    elif rank in (2, 3):
        return "zyx"[-rank:]
    else:
        raise ValueError(f"{where} names no axes and has {rank} dimensions {dims}, where N5's convention x, y, z "
                         f"does not say which is which: set params.axes, one letter of c, z, y, x per dimension "
                         f"in reversed order (for {dims[::-1]})")
    axes = "".join(str(n).lower() for n in names)
    if not fit(axes):
        raise ValueError(f"{where}: {source} {names[::-1] if source == 'axes' else names!r} are not {rank} distinct "
                         f"axes named c, z, y, x with y and x among them, one per dimension of {dims}. The harness "
                         "has those four axes; if the names are wrong, params.axes overrides them (one letter per "
                         f"dimension in reversed order, for {dims[::-1]})")
    return axes


def _voxel_nm(attrs: dict, axes: str) -> dict[str, float] | None:
    """nm per voxel for each spatial axis, or None when the dataset does not state it in a unit read here.

    `transform` (`scale` with `units`, one per axis in the transform's order) comes first; else `pixelResolution`
    (`dimensions` with `unit`, in N5 order, over all dimensions or the spatial ones) times `downsamplingFactors`
    where the dataset has them (the N5 viewer's convention for a level)."""
    rank = len(axes)
    transform = attrs.get("transform")
    if isinstance(transform, dict) and _numbers(transform.get("scale"), rank) \
            and isinstance(transform.get("units"), list) and len(transform["units"]) == rank:
        voxel = _nm(axes, _c_order(transform, transform["scale"]), _c_order(transform, transform["units"]))
        if voxel:
            return voxel
    res = attrs.get("pixelResolution")
    if not isinstance(res, dict):
        return None
    spatial = [a for a in axes[::-1] if a in "zyx"]         # in N5 order
    for names in (list(axes[::-1]), spatial):
        if _numbers(res.get("dimensions"), len(names)):
            factors = attrs.get("downsamplingFactors")
            factors = factors if _numbers(factors, len(names)) else [1] * len(names)
            scale = [float(r) * float(f) for r, f in zip(res["dimensions"], factors)]
            return _nm("".join(names), scale, [res.get("unit")] * len(names))
    return None


def _nm(axes: str, scale: list, units: list) -> dict[str, float] | None:
    voxel = {a: float(s) * NM_PER_UNIT.get(str(u).strip().lower(), 0.0)
             for a, s, u in zip(axes, scale, units) if a in "zyx"}
    return {a: voxel[a] for a in "zyx" if a in voxel} if voxel and all(v > 0 for v in voxel.values()) else None


def _offers(io: IO, url: str, attrs: dict) -> str:
    """What the group at `url` says it holds, for an error: the datasets its attributes name (`multiscales`
    datasets, or `scales` as s0, s1, ...), each opened and described. A group cannot be listed over plain HTTP."""
    paths: list[str] = []
    multiscales = attrs.get("multiscales")
    for ms in multiscales if isinstance(multiscales, list) else []:
        for ds in ms.get("datasets") or [] if isinstance(ms, dict) else []:
            path = ds.get("path") if isinstance(ds, dict) else ds
            if isinstance(path, str) and path.strip("/") and path.strip("/") not in paths:
                paths.append(path.strip("/"))
    if not paths and isinstance(attrs.get("scales"), list):
        paths = [f"s{i}" for i in range(len(attrs["scales"]))]
    if not paths:
        return (f"its attributes.json names no datasets (keys {sorted(attrs)}), and an N5 group cannot be listed "
                f"over plain HTTP: give the url of a dataset inside it, <group>/<dataset>/attributes.json")
    found = []
    for path in paths[:OFFERED]:
        try:
            child = _json(io, f"{url}/{path}/attributes.json")
            found.append(f"{url}/{path}/attributes.json: " + ("not found (HTTP 404)" if child is None else
                                                              _Meta(f"{url}/{path}", child).describe()))
        except ValueError as e:
            found.append(str(e))
    more = f"; and {len(paths) - OFFERED} more" if len(paths) > OFFERED else ""
    return "it names these datasets, any of which is a url to give: " + "; ".join(found) + more


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one N5 dataset, got {len(src.urls)} urls")
    url = _dataset_url(src.urls[0])
    attrs = _json(io, f"{url}/attributes.json")
    if attrs is None:
        raise FileNotFoundError(f"{url}/attributes.json not found (HTTP 404): the url must be an N5 dataset's "
                                "directory or its attributes.json (<container>.n5/<group>/<dataset>, for a "
                                "multiscale one level of it, e.g. .../s0), not a Zarr array (.zarray, zarr.json)")
    if "dimensions" not in attrs:
        raise ValueError(f"{url} is an N5 group, not a dataset (its attributes.json has no dimensions): "
                         + _offers(io, url, attrs))
    return _N5Array(io, _Meta(url, attrs, src.params.get("axes")))
