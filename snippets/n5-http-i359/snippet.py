"""One N5 dataset (one array, e.g. one scale level) at a plain HTTP(S) URL, read block by block.

The URL is the dataset's directory or its `attributes.json` object. Everything comes from that document:
`dimensions`, `blockSize`, `dataType` and `compression`. N5 lists dimensions fastest first (x, y, z) and names a
block `<dataset>/<x>/<y>/<z>` by its grid position, so no directory listing is needed (an S3 bucket over https);
the array is presented with the dimensions reversed (z, y, x), which is how the same volume reads as Zarr. A block
object starts with N5's block header (mode, rank, the block's own size), followed by the compressed big-endian
voxels; a block at the array's edge may be stored clipped, and its header says so. A block the server answers 404
for was never written and reads as 0. Voxel size comes from the dataset's `transform` or `pixelResolution`, and
from the parent group's attributes when the dataset has neither.
"""
import bz2
import json
import lzma
import struct
import zlib
from typing import Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "n5-http-i359"
DTYPES = ("uint8", "uint16", "uint32", "uint64", "int8", "int16", "int32", "int64", "float32", "float64")
DEFAULT_AXES = {2: "yx", 3: "zyx"}      # by rank, in presented order (N5's x, y, z reversed)
CACHE_BYTES = 128 << 20                 # decoded blocks kept per array (most recently used)
OFFERED = 12                            # datasets of a group whose attributes an error looks up, at most
NM = {"nm": 1.0, "nanometer": 1.0, "nanometers": 1.0, "nanometre": 1.0, "nanometres": 1.0,
      "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "microns": 1e3, "micrometer": 1e3, "micrometers": 1e3,
      "micrometre": 1e3, "micrometres": 1e3,
      "mm": 1e6, "millimeter": 1e6, "millimeters": 1e6, "millimetre": 1e6, "millimetres": 1e6,
      "angstrom": 0.1, "angstroms": 0.1, "å": 0.1, "pm": 1e-3, "picometer": 1e-3, "picometers": 1e-3,
      "m": 1e9, "meter": 1e9, "meters": 1e9, "metre": 1e9, "metres": 1e9}


def _lz4(body: bytes) -> bytes:
    """N5's lz4: the block stream of lz4-java. Each part is `LZ4Block`, a token (0x10 stored, 0x20 lz4, plus the
    level), the compressed and the original length (little-endian int32), a checksum (not verified here) and the
    data; a part of original length 0 ends the stream."""
    out, at = [], 0
    while at < len(body):
        if body[at:at + 8] != b"LZ4Block" or at + 21 > len(body):
            raise ValueError(f"not an lz4-java block stream at byte {at}")
        method = body[at + 8] & 0xF0
        packed, size = struct.unpack_from("<ii", body, at + 9)
        data = body[at + 21:at + 21 + packed]
        if packed < 0 or size < 0 or len(data) != packed or method not in (0x10, 0x20):
            raise ValueError(f"bad lz4-java block header at byte {at}")
        if size == 0:
            break
        out.append(data if method == 0x10 else bytes(imagecodecs.lz4_decode(data, header=False, out=size)))
        if len(out[-1]) != size:
            raise ValueError(f"lz4-java block at byte {at} decodes to {len(out[-1])} bytes, its header says {size}")
        at += 21 + packed
    return b"".join(out)


DECODERS: dict[str, Callable[[bytes], bytes]] = {
    "raw": lambda b: b,
    "gzip": lambda b: zlib.decompress(b, 47),       # gzip or, with useZlib, zlib: told by the stream's header
    "bzip2": bz2.decompress,
    "xz": lzma.decompress,
    "lz4": _lz4,
    "blosc": lambda b: bytes(imagecodecs.blosc_decode(b)),
    "zstd": lambda b: bytes(imagecodecs.zstd_decode(b)),
    "zstandard": lambda b: bytes(imagecodecs.zstd_decode(b)),
}


class _Dataset:
    """`attributes.json` of one N5 dataset, with its per-dimension lists turned into the presented order."""

    def __init__(self, io: IO, url: str):
        self.url = _dataset_url(url)
        doc = f"{self.url}/attributes.json"
        attrs = _json(io, doc)
        if attrs is None:
            raise FileNotFoundError(f"{doc} not found (HTTP 404): the url must be an N5 dataset's directory or its "
                                    "attributes.json, not a Zarr array (.zarray, zarr.json)")
        self.attrs = attrs
        if not any(k in attrs for k in ("dimensions", "blockSize", "dataType")):
            raise ValueError(f"{self.url} is an N5 group, not a dataset: its attributes.json has no dimensions, "
                             "blockSize and dataType. Give the url of one dataset in it. "
                             + _offers(io, self.url, attrs))
        self.shape = _ints(doc, "dimensions", attrs.get("dimensions"), None)
        self.block = _ints(doc, "blockSize", attrs.get("blockSize"), len(self.shape))
        if attrs.get("dataType") not in DTYPES:
            raise ValueError(f"{doc}: dataType {attrs.get('dataType')!r} is not one of {list(DTYPES)}")
        self.dtype = np.dtype(attrs["dataType"])
        compression = attrs.get("compression")
        kind = compression.get("type") if isinstance(compression, dict) else attrs.get("compressionType")
        if kind not in DECODERS:        # `compressionType` is how N5 1.x named it
            raise ValueError(f"{doc}: compression {compression if compression is not None else kind!r} is not one "
                             f"of {sorted(DECODERS)}")
        self.compression: str = kind
        self.decode = DECODERS[kind]


class _N5Array:
    def __init__(self, io: IO, ds: _Dataset, axes: str):
        self._io, self._d = io, ds
        self.axes = axes
        self.shape: tuple[int, ...] = ds.shape
        self.dtype = ds.dtype
        self.access = "chunk"
        self.voxel_size_nm = _voxel_size(io, ds, axes)
        self._missing: set[str] = set()             # block names the server answered 404 for
        self._cache: dict[str, np.ndarray] = {}     # decoded blocks by name, oldest first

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
        """Voxels [lo, hi) in presented order; what no block holds is 0."""
        d = self._d
        out = np.zeros([h - l for l, h in zip(lo, hi)], self.dtype)
        spans = [range(l // b, (h - 1) // b + 1) for l, h, b in zip(lo, hi, d.block)]
        for at in np.ndindex(*[len(span) for span in spans]):
            grid = [span[i] for span, i in zip(spans, at)]
            block = self._block(grid)
            if block is None:
                continue
            src, dst = [], []
            for k, b, n, l, h in zip(grid, d.block, block.shape, lo, hi):
                start, stop = max(l, k * b), min(h, k * b + n)      # `n`: the voxels this block holds on the axis
                src.append(slice(start - k * b, stop - k * b))
                dst.append(slice(start - l, stop - l))
            if all(s.stop > s.start for s in src):
                out[tuple(dst)] = block[tuple(src)]
        return out

    def _block(self, grid: list[int]) -> np.ndarray | None:
        """One decoded block at grid position `grid` (presented order), shaped as its own header says, or None
        when it was never written."""
        d = self._d
        name = "/".join(str(k) for k in grid[::-1])     # N5 names a block by its position along x, then y, then z
        if name in self._missing:
            return None
        if name in self._cache:
            self._cache[name] = self._cache.pop(name)   # most recently used last
            return self._cache[name]
        url = f"{d.url}/{name}"
        body = _body(self._io, url)
        if body is None:
            self._missing.add(name)
            return None
        rank = len(d.shape)
        if len(body) < 4 + 4 * rank:
            raise ValueError(f"{url}: {len(body)} bytes, shorter than the N5 block header of a rank {rank} dataset")
        mode, ndim = struct.unpack_from(">HH", body)
        if mode != 0 or ndim != rank:
            raise ValueError(f"{url}: N5 block header mode {mode}, rank {ndim}; this snippet reads default mode "
                             f"(0) blocks of the dataset's rank {rank}, not varlength (1) or object (2) blocks")
        held = struct.unpack_from(f">{rank}I", body, 4)[::-1]       # the block's own size, in presented order
        if any(n < 1 or n > b for n, b in zip(held, d.block)):
            raise ValueError(f"{url}: block header size {list(held[::-1])} does not fit blockSize "
                             f"{list(d.block[::-1])} (N5 order)")
        try:
            data = d.decode(body[4 + 4 * rank:])
        except Exception as e:      # each codec raises its own error type
            raise ValueError(f"{url}: the block's body does not decode as {d.compression}: {e}") from e
        want = int(np.prod(held)) * d.dtype.itemsize
        if len(data) != want:
            raise ValueError(f"{url}: {len(data)} bytes decoded, a {d.dtype} block of {list(held[::-1])} (N5 "
                             f"order) holds {want}")
        block = np.frombuffer(data, d.dtype.newbyteorder(">")).reshape(held).astype(d.dtype, copy=False)
        self._cache[name] = block
        while len(self._cache) > 1 and sum(b.nbytes for b in self._cache.values()) > CACHE_BYTES:
            del self._cache[next(iter(self._cache))]
        return block


def _dataset_url(url: str) -> str:
    """The dataset directory's url without a trailing slash, from the directory url or its `attributes.json` url."""
    url = url.rstrip("/")
    return url[:-len("/attributes.json")] if url.endswith("/attributes.json") else url


def _body(io: IO, url: str) -> bytes | None:
    """The whole object, or None when the server says 404 (in an N5 dataset: this block was never written)."""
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
    body = _body(io, url)
    if body is None:
        return None
    try:
        doc = json.loads(body)
    except ValueError as e:
        raise ValueError(f"{url} is not JSON: {e}") from e
    if not isinstance(doc, dict):
        raise ValueError(f"{url} is not a JSON object")
    return doc


def _ints(doc: str, what: str, value: object, rank: int | None) -> tuple[int, ...]:
    """An `attributes.json` list of positive integers, one per dimension in N5 order, reversed into presented order."""
    if not isinstance(value, list) or not value or (rank is not None and len(value) != rank) or \
            not all(isinstance(v, int) and not isinstance(v, bool) and v >= 1 for v in value):
        raise ValueError(f"{doc}: {what} {value!r} is not a list of positive integers"
                         + ("" if rank is None else f", one for each of the {rank} dimensions"))
    return tuple(value[::-1])


def _numbers(value: object) -> list[float] | None:
    if not isinstance(value, list) or not value or \
            not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value):
        return None
    return [float(v) for v in value]


def _nm(unit: object) -> float | None:
    """Nanometres per `unit`, or None for a unit that is missing or not a length this snippet knows."""
    return NM.get(unit.strip().lower()) if isinstance(unit, str) else None


def _from_transform(transform: object, axes: str) -> dict[str, float] | None:
    """Voxel size from a `transform` as COSEM writes it: `axes` (names), `scale` and `units`, one entry per
    dimension. The axes are looked up by name, so the order the lists are in does not matter."""
    if not isinstance(transform, dict):
        return None
    names, scale, units = transform.get("axes"), _numbers(transform.get("scale")), transform.get("units")
    if not isinstance(names, list) or scale is None or not isinstance(units, list) or \
            not len(names) == len(scale) == len(units):
        return None
    found = {str(n).lower(): s * f for n, s, u in zip(names, scale, units) if (f := _nm(u)) is not None}
    return _sizes({a: found.get(a) for a in axes if a in "zyx"})


def _from_resolution(resolution: object, factors: object, axes: str) -> dict[str, float] | None:
    """Voxel size from `pixelResolution` as the N5 viewer reads it: `{dimensions, unit}` in N5 order (x, y, z),
    times `factors` (the dataset's `downsamplingFactors`, same order) when there are any. A bare list has no
    unit and is not taken."""
    if not isinstance(resolution, dict):
        return None
    dims, per_nm = _numbers(resolution.get("dimensions")), _nm(resolution.get("unit"))
    if dims is None or per_nm is None or len(dims) > len(axes):
        return None
    by = _numbers(factors) if factors is not None else [1.0] * len(dims)
    if by is None or len(by) < len(dims):
        return None
    presented = axes[::-1]      # N5 dimension i is presented axis rank - 1 - i
    return _sizes({a: dict(zip(presented, [d * f * per_nm for d, f in zip(dims, by)])).get(a)
                   for a in axes if a in "zyx"})


def _sizes(sizes: dict[str, float | None]) -> dict[str, float] | None:
    """A voxel size only when every spatial axis of the array has a positive one."""
    if not sizes or any(v is None or not v > 0 for v in sizes.values()):
        return None
    return {a: float(v) for a, v in sizes.items() if v is not None}


def _voxel_size(io: IO, ds: _Dataset, axes: str) -> dict[str, float] | None:
    """nm per voxel for the spatial axes, from the first of these that states it with a known unit: the dataset's
    `transform`; the dataset's `pixelResolution` (times its `downsamplingFactors`); and, in the parent group's
    attributes, which are read only when the dataset says neither, the `transform` its `multiscales` gives this
    dataset, then its `pixelResolution` times this dataset's `downsamplingFactors` or the entry of the group's
    `scales` for a dataset named `s<i>`."""
    a = ds.attrs
    size = _from_transform(a.get("transform"), axes) or \
        _from_resolution(a.get("pixelResolution"), a.get("downsamplingFactors"), axes)
    if size is not None or "/" not in ds.url:
        return size
    parent, name = ds.url.rsplit("/", 1)
    group = _json(io, f"{parent}/attributes.json")
    if group is None:
        return None
    for entry in _multiscale_datasets(group):
        if entry.get("path") == name:
            size = _from_transform(entry.get("transform"), axes)
            if size is not None:
                return size
    factors = a.get("downsamplingFactors")
    scales = group.get("scales")
    if factors is None and isinstance(scales, list) and name[:1] == "s" and name[1:].isdigit() \
            and int(name[1:]) < len(scales):
        factors = scales[int(name[1:])]
    if factors is None:
        return None
    return _from_resolution(group.get("pixelResolution"), factors, axes)


def _multiscale_datasets(group: dict) -> list[dict]:
    """The dataset entries of a group's `multiscales` (COSEM's N5 layout), in the order given."""
    out = []
    scales = group.get("multiscales")
    for multiscale in scales if isinstance(scales, list) else []:
        datasets = multiscale.get("datasets") if isinstance(multiscale, dict) else None
        out += [d for d in datasets if isinstance(d, dict)] if isinstance(datasets, list) else []
    return out


def _offers(io: IO, url: str, group: dict) -> str:
    """What an N5 group says its datasets are, for an error. A store without a directory index cannot be listed,
    so the names come from the group's attributes: the paths of `multiscales`, else `s0`, `s1`, … for each entry
    of `scales` (the N5 viewer's layout). Each one's own attributes.json is looked up for its shape."""
    paths = [d["path"] for d in _multiscale_datasets(group) if isinstance(d.get("path"), str)]
    if not paths and isinstance(group.get("scales"), list):
        paths = [f"s{i}" for i in range(len(group["scales"]))]
    if not paths:
        return (f"Its attributes (keys {sorted(group)}) name no datasets, and a store over https has no listing: "
                "take the dataset's path from the record.")
    lines = []
    for path in paths[:OFFERED]:
        try:
            attrs = _json(io, f"{url}/{path}/attributes.json")
        except ValueError:
            attrs = None
        if attrs is None or not isinstance(attrs.get("dimensions"), list):
            lines.append(f"{path}: no dataset attributes found")
            continue
        dims = attrs["dimensions"]
        axes = DEFAULT_AXES.get(len(dims), "")
        size = _from_transform(attrs.get("transform"), axes) or \
            _from_resolution(attrs.get("pixelResolution"), attrs.get("downsamplingFactors"), axes) if axes else None
        lines.append(f"{path}: shape {dims[::-1]}, {attrs.get('dataType')}"
                     + (f", voxel size {size} nm" if size else ""))
    more = f"; and {len(paths) - OFFERED} more: {paths[OFFERED:]}" if len(paths) > OFFERED else ""
    return (f"The group names these datasets (append the name to {url}/; shapes are attributes.json dimensions "
            "reversed, as presented): " + "; ".join(lines) + more)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one N5 dataset, got {len(src.urls)} urls")
    ds = _Dataset(io, src.urls[0])
    axes = src.params.get("axes")
    if axes is None:
        axes = DEFAULT_AXES.get(len(ds.shape))
        if axes is None:
            raise ValueError(f"{ds.url} has {len(ds.shape)} dimensions, {list(ds.shape[::-1])} in attributes.json "
                             f"and presented reversed as {list(ds.shape)}: set params.axes, one letter of czyx for "
                             "each presented dimension (with a reason in the binding)")
    if not isinstance(axes, str) or len(axes) != len(ds.shape) or len(set(axes)) != len(axes) \
            or not set(axes) <= set("czyx") or not {"y", "x"} <= set(axes):
        raise ValueError(f"params.axes {axes!r} must give one distinct letter of czyx, y and x among them, for "
                         f"each dimension of {ds.url}, presented as {list(ds.shape)} (attributes.json dimensions "
                         f"{list(ds.shape[::-1])} reversed)")
    return _N5Array(io, ds, axes)
