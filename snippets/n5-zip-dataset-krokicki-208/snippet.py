"""One dataset of an N5 container that is a directory inside a zip.

The url names the container, `<zip url>::<root>.n5/attributes.json` (or the directory, `<zip url>::<root>.n5`), and
`params.dataset` the dataset under it, e.g. `volumes/raw/s1`. A dataset is a directory holding `attributes.json`
(`dimensions`, `blockSize`, `dataType`, `compression`) and one zip member per block, `<x>/<y>/<z>`: a header (mode,
rank, the block's own size) followed by the block's values, big-endian, x fastest, compressed as a whole. N5 counts
its axes x, y, z; the array is presented reversed, as zyx (yx for two dimensions). A block the zip holds no member
for was never written and reads as 0.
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

NAME = "n5-zip-dataset-krokicki-208"
META = "attributes.json"
CACHE_BYTES = 128 << 20                          # decoded blocks kept per array (most recently used)
LISTED = 40                                      # datasets an error describes; the rest are named only
DTYPES = ("uint8", "uint16", "uint32", "uint64", "int8", "int16", "int32", "int64", "float32", "float64")
NM_PER_UNIT = {"nm": 1.0, "nanometer": 1.0, "nanometers": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3,
               "microns": 1e3, "micrometer": 1e3, "micrometers": 1e3, "mm": 1e6, "millimeter": 1e6,
               "millimeters": 1e6, "angstrom": 0.1, "angstroms": 0.1, "å": 0.1}
DECODERS: dict[str, Callable[[bytes], bytes]] = {
    "raw": bytes,
    "gzip": lambda b: zlib.decompress(b, 47),    # a gzip member, or a zlib stream (`useZlib`): the header says which
    "bzip2": bz2.decompress,
    "xz": lzma.decompress,
    "zstd": lambda b: bytes(imagecodecs.zstd_decode(b)),
    "blosc": lambda b: bytes(imagecodecs.blosc_decode(b)),
}


class _Meta:
    """`attributes.json` of one dataset inside a zip, and which of its block members exist. Sizes are kept in the
    order the array is presented in (zyx), the reverse of the file's."""

    def __init__(self, io: IO, url: str, dataset: object, background: object):
        zip_url, sep, inner = url.partition("::")
        inner = inner.strip("/")
        root = inner[:-len(META)].rstrip("/") if inner == META or inner.endswith("/" + META) else inner
        if not sep or "::" in inner:
            raise ValueError(f"{url}: the url must be <zip url>::<N5 root dir>/{META}, an N5 container that is a "
                             "directory of a zip")
        if dataset is not None and not isinstance(dataset, str):
            raise ValueError(f"params.dataset {dataset!r} must be the dataset's path under the N5 root, a string")
        names = set(io.list(zip_url))
        prefix = _join(root, (dataset or "").strip("/"))
        self.base = f"{zip_url}::{prefix}/" if prefix else f"{zip_url}::"      # what a member's key is appended to
        self.url = self.base.rstrip("/")
        doc = _json(io, self.base + META) if _join(prefix, META) in names else None
        if doc is None or "dimensions" not in doc:
            raise KeyError(_no_dataset(io, zip_url, names, root, dataset))
        self.attrs = doc
        try:
            dims = [int(n) for n in doc["dimensions"]]
            block = [int(n) for n in doc["blockSize"]]
            data_type = doc["dataType"]
            compression = doc["compression"]
            kind = compression["type"] if isinstance(compression, dict) else compression
        except (KeyError, TypeError, ValueError) as e:
            raise ValueError(f"{self.base}{META} is not an N5 dataset's ({type(e).__name__}: {e}): it needs "
                             "dimensions, blockSize, dataType and compression") from None
        if len(dims) not in (2, 3) or len(block) != len(dims) or min(dims) < 1 or min(block) < 1:
            raise ValueError(f"{self.url}: dimensions {dims} with blockSize {block}; this snippet reads datasets of "
                             "two or three dimensions (x, y[, z]), presented as yx or zyx")
        if data_type not in DTYPES:
            raise ValueError(f"{self.url}: dataType {data_type!r} is not one of {', '.join(DTYPES)}")
        if kind not in DECODERS:
            raise ValueError(f"{self.url}: compression {kind!r} is not one of {', '.join(DECODERS)}")
        self.shape = tuple(reversed(dims))
        self.block = tuple(reversed(block))
        self.axes = "zyx"[-len(dims):]
        self.stored = np.dtype(data_type).newbyteorder(">")     # N5 blocks are big-endian
        self.decode = DECODERS[kind]
        head = prefix + "/" if prefix else ""
        self.members = {n[len(head):] for n in names if n.startswith(head) and not n.endswith("/")}
        self.voxel_nm = _voxel_nm(doc.get("pixelResolution"), self.axes)
        self.background = _background(background, self.stored.newbyteorder("="), self.url)


class _N5Array:
    def __init__(self, io: IO, meta: _Meta):
        self._io, self._m = io, meta
        self.axes = meta.axes
        self.shape: tuple[int, ...] = meta.shape
        self.dtype = meta.stored.newbyteorder("=")
        self.voxel_size_nm: dict[str, float] | None = meta.voxel_nm
        self.access = "plane" if all(b >= n for b, n in zip(meta.block[-2:], meta.shape[-2:])) else "chunk"
        self.attributes: dict = meta.attrs          # the dataset's attributes.json as stored (offset, ...)
        self._cache: dict[str, np.ndarray] = {}     # decoded blocks, oldest first

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sels = [region.get(a, slice(None)) for a in self.axes]
        picks = [range(n)[s] if isinstance(s, slice) else range(range(n)[s], range(n)[s] + 1)
                 for s, n in zip(sels, self.shape)]     # an int out of range raises IndexError, like numpy
        if any(len(p) == 0 for p in picks):
            out = np.empty([len(p) for p in picks], self.dtype)
        else:
            lo = [min(p[0], p[-1]) for p in picks]
            hi = [max(p[0], p[-1]) + 1 for p in picks]
            out = self._box(lo, hi)
            if self._m.background:
                self._zero_background(out)
            for i, p in enumerate(picks):
                if p.step != 1:
                    out = np.take(out, np.asarray(p) - lo[i], axis=i)
        return out[tuple(slice(None) if isinstance(s, slice) else 0 for s in sels)]

    def _zero_background(self, box: np.ndarray) -> None:
        """Every stored background value of `box` as 0, in place. A stored 0 that is not named as background would
        become background by this, so it is refused."""
        named = self._m.background
        if not any(v == 0 for v in named) and not box.all():
            listed = ", ".join(str(v) for v in named)
            raise ValueError(f"{self._m.url} stores 0 as well as the background {listed} in the region read "
                             f"({int(box.size - np.count_nonzero(box))} of {box.size} values; a block the zip does "
                             "not hold reads as 0 too): returning the background as 0 would merge the two. If 0 "
                             f"means no object too, name both: params.background [{listed}, 0]; if 0 is an "
                             "object's id this snippet cannot keep it apart from the background")
        for v in named:
            box[box == v] = 0

    def _box(self, lo: list[int], hi: list[int]) -> np.ndarray:
        """Voxels [lo, hi) of the array; where no block was written they are 0."""
        m = self._m
        out = np.zeros([h - l for l, h in zip(lo, hi)], self.dtype)
        spans = [range(l // b, (h - 1) // b + 1) for l, h, b in zip(lo, hi, m.block)]
        for idx in np.ndindex(*[len(s) for s in spans]):
            grid = [s[i] for s, i in zip(spans, idx)]
            block = self._block(grid)
            if block is None:
                continue
            src, dst = [], []
            for k, b, n, l, h in zip(grid, m.block, block.shape, lo, hi):
                start, stop = max(l, k * b), min(h, k * b + n)      # a block may hold less than blockSize
                src.append(slice(start - k * b, max(start, stop) - k * b))
                dst.append(slice(start - l, max(start, stop) - l))
            out[tuple(dst)] = block[tuple(src)]
        return out

    def _block(self, grid: list[int]) -> np.ndarray | None:
        """One decoded block in the presented order, of the size its own header gives (a block at the array's far
        edge is usually cut there), or None when the zip holds no member for it."""
        m = self._m
        key = "/".join(str(k) for k in reversed(grid))      # the file's order: x/y/z
        if key not in m.members:
            return None
        if key in self._cache:
            self._cache[key] = self._cache.pop(key)         # most recently used last
            return self._cache[key]
        url = m.base + key
        data = _member(self._io, url)
        rank = len(m.shape)
        if len(data) < 4 + 4 * rank:
            raise ValueError(f"{url}: {len(data)} bytes are too few for an N5 block header")
        mode, n = struct.unpack(">HH", data[:4])
        if mode != 0 or n != rank:
            raise ValueError(f"{url}: block header mode {mode} with {n} dimensions; this snippet reads default-mode "
                             f"(0) blocks of a {rank}-dimensional dataset, not varlength or object blocks")
        size = tuple(reversed(struct.unpack(f">{rank}I", data[4:4 + 4 * rank])))
        if min(size) < 1 or any(s > b for s, b in zip(size, m.block)):
            raise ValueError(f"{url}: block of size {list(size[::-1])} (x, y, z) in a dataset with blockSize {list(m.block[::-1])}")
        values = m.decode(data[4 + 4 * rank:])
        if len(values) != int(np.prod(size)) * m.stored.itemsize:
            raise ValueError(f"{url}: {len(values)} bytes decoded, a {m.stored.name} block of {list(size[::-1])} holds "
                             f"{int(np.prod(size)) * m.stored.itemsize}")
        block = np.frombuffer(values, m.stored).reshape(size).astype(self.dtype, copy=False)
        self._cache[key] = block
        while len(self._cache) > 1 and sum(b.nbytes for b in self._cache.values()) > CACHE_BYTES:
            del self._cache[next(iter(self._cache))]
        return block


def _join(*parts: str) -> str:
    return "/".join(p for p in parts if p)


def _member(io: IO, url: str) -> bytes:
    """The whole member: by range when the zip stores it, staged when it is deflated."""
    try:
        with io.open(url) as fh:
            return fh.read()
    except NeedsFetch:
        return io.fetch(url).read_bytes()


def _json(io: IO, url: str) -> dict:
    try:
        doc = json.loads(_member(io, url))
    except ValueError as e:
        raise ValueError(f"{url} is not JSON ({e})") from None
    if not isinstance(doc, dict):
        raise ValueError(f"{url} is not a JSON object")
    return doc


def _no_dataset(io: IO, zip_url: str, names: set[str], root: str, dataset: object) -> str:
    """Why `dataset` under `root` cannot be opened, with what the zip offers instead: the root's datasets (data
    type, zyx shape, and the offset attributes where they have them), or the zip's N5 roots when `root` is none."""
    asked = "params.dataset is missing: no dataset" if dataset is None else f"params.dataset {dataset!r} is not a dataset"
    if _join(root, META) not in names:
        metas = sorted(n[:-len(META)].rstrip("/") for n in names if n == META or n.endswith("/" + META))
        roots = [d for d in metas if not any(o != d and (o == "" or d.startswith(o + "/")) for o in metas)]
        shown = ", ".join(f"{zip_url}::{_join(r, META)}" for r in roots[:LISTED]) or "none"
        more = f", and {len(roots) - LISTED} more" if len(roots) > LISTED else ""
        return (f"{zip_url}::{_join(root, META)} is not a member of the zip: the url must name an N5 container "
                f"(the directory that holds its {META}). N5 roots in the zip: {shown}{more}")
    head = root + "/" if root else ""
    paths = sorted(n[len(head):-len(META)].rstrip("/") for n in names
                   if n.startswith(head) and (n == head + META or n.endswith("/" + META)))
    found, unread = [], 0
    for path in paths:
        if len(found) >= LISTED:
            unread += 1
            continue
        doc = _json(io, f"{zip_url}::{_join(root, path, META)}")
        if "dimensions" not in doc:
            continue                                # a group
        dims = doc["dimensions"]
        shape = f"{'zyx'[-len(dims):]} {dims[::-1]}" if isinstance(dims, list) and len(dims) in (2, 3) else \
            f"dimensions {dims!r} as stored"
        line = f"{path or '(the root itself)'} ({doc.get('dataType')}, {shape}"
        extra = [f"{k} {doc[k]}" for k in ("offset", "global_offset", "pixelResolution", "resolution") if k in doc]
        found.append(line + "".join(f", {e}" for e in extra) + ")")
    more = f", and {unread} more attributes.json not read" if unread else ""
    return (f"{asked} of {zip_url}::{root}; datasets (data type, shape as presented, attributes as stored): "
            f"{'; '.join(found) or 'none'}{more}")


def _background(value: object, dtype: np.dtype, url: str) -> list[np.generic]:
    """params.background as values of the dataset's dtype: one whole number or a list of them, `max` standing for
    the dtype's largest value. A value the dtype cannot hold is refused, with what it can."""
    if value is None:
        return []
    if dtype.kind not in "iu":
        raise ValueError(f"params.background {value!r} does not fit {url} of dataType {dtype.name}: a background "
                         "is a stored integer id, and this dataset is not of an integer type")
    info = np.iinfo(dtype)
    values = []
    for v in value if isinstance(value, list) else [value]:
        if isinstance(v, str) and v.strip().lower() == "max":
            v = int(info.max)
        if isinstance(v, bool) or not isinstance(v, int) or not info.min <= v <= info.max:
            raise ValueError(f"params.background {value!r} does not fit {url} of dataType {dtype.name}: it takes "
                             f"whole numbers {info.min}..{info.max}, or 'max' for {info.max}, one or a list of them")
        values.append(dtype.type(v))
    return values


def _voxel_nm(res: object, axes: str) -> dict[str, float] | None:
    """`pixelResolution` ({"dimensions": [x, y, z], "unit": ...}, the N5 viewers' attribute) in nm per axis; None
    when the dataset has none, or one this snippet cannot read."""
    if not isinstance(res, dict):
        return None
    dims, unit = res.get("dimensions"), NM_PER_UNIT.get(str(res.get("unit")).strip().lower())
    if (unit is None or not isinstance(dims, list) or len(dims) != len(axes)
            or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 for v in dims)):
        return None
    return {a: float(v) * unit for a, v in zip(axes, reversed(dims))}


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one dataset of one N5 container, got {len(src.urls)} urls")
    return _N5Array(io, _Meta(io, src.urls[0], src.params.get("dataset"), src.params.get("background")))
