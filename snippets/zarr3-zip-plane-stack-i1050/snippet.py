"""One plain (non-OME) Zarr v3 array inside a zip whose last two axes are y and x, as a stack of yx planes.

The url is `<zip url>::<array dir>` or `<zip url>::<array dir>/zarr.json`, e.g.
`…_features.zarr.zip::…_features.zarr/raw_intensities/BF/zarr.json`. The array says nothing about its axes (no
`dimension_names`, no multiscales): the last two are taken as y and x, and every axis before them counts
independent planes (a field of view, a well, …). Those leading axes are presented as one z axis, in C order,
unless `params.index` fixes them. Each chunk is one zip member, taken whole (the zip may deflate it) and decoded
whole.
"""
import json
import zlib
from typing import Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "zarr3-zip-plane-stack-i1050"
DTYPES: dict[str, str] = {                       # Zarr v3 data_type -> numpy type code, without byte order
    "bool": "b1", "int8": "i1", "int16": "i2", "int32": "i4", "int64": "i8", "uint8": "u1", "uint16": "u2",
    "uint32": "u4", "uint64": "u8", "float16": "f2", "float32": "f4", "float64": "f8",
}
DECODERS: dict[str, Callable[[bytes], bytes]] = {   # the compressors of a chunk that are read
    "zstd": lambda b: bytes(imagecodecs.zstd_decode(b)),
    "gzip": lambda b: zlib.decompress(b, 31),
    "blosc": lambda b: bytes(imagecodecs.blosc_decode(b)),
}
FLOATS = {"NaN": float("nan"), "Infinity": float("inf"), "-Infinity": float("-inf")}
CACHE_BYTES = 128 << 20                          # decoded chunks kept per array (most recently used)
LISTED = 200                                     # array names an error lists at most


class _Meta:
    """`zarr.json` of one array inside a zip and which of its chunk members the zip holds."""

    def __init__(self, io: IO, url: str):
        zip_url, _, member = url.rstrip("/").partition("::")
        member = member.strip("/")
        if member == "zarr.json" or member.endswith("/zarr.json"):
            member = member[:-len("zarr.json")].rstrip("/")
        self.url = f"{zip_url}::{member}"
        self.under = f"{self.url}/" if member else f"{zip_url}::"     # what the array's member names follow
        prefix = f"{member}/" if member else ""
        names = {n for n in io.list(zip_url) if not n.endswith("/")}  # a zip may list its directories too
        nodes = {n[:-len("zarr.json")].rstrip("/") for n in names if n == "zarr.json" or n.endswith("/zarr.json")}
        parents = {n[:i] for n in nodes for i, ch in enumerate(n) if ch == "/"} | ({""} if nodes - {""} else set())
        arrays = sorted(nodes - parents)             # the nodes with no node below them
        offered = (", ".join(arrays[:LISTED]) + (f", … ({len(arrays)} in all)" if len(arrays) > LISTED else "")
                   if arrays else "none (no <dir>/zarr.json member: not a Zarr v3 store"
                   + (", but it has .zarray members: Zarr v2" if any(n.endswith(".zarray") for n in names) else "")
                   + ")")
        if member not in nodes:
            raise FileNotFoundError(
                f"{url}: the url must be <zip url>::<array dir> (or its zarr.json member) of one Zarr v3 array, one "
                f"per binding entry; {prefix}zarr.json is not a member. Arrays in this zip: {offered}")
        meta = json.loads(_bytes(io, f"{self.under}zarr.json"))
        if not isinstance(meta, dict) or meta.get("zarr_format") != 3 or meta.get("node_type") != "array":
            kind = (meta.get("node_type"), meta.get("zarr_format")) if isinstance(meta, dict) else (None, None)
            below = [a for a in arrays if a.startswith(prefix)]
            raise ValueError(f"{self.under}zarr.json is a {kind[0]!r} of zarr_format {kind[1]!r}, not a Zarr v3 "
                             f"array. Arrays below it: {', '.join(below[:LISTED]) or 'none'}")
        self.shape = _shape(meta.get("shape"), None, f"{self.url}: shape")
        rank = len(self.shape)
        if rank < 2:
            raise ValueError(f"{self.url}: an array of shape {self.shape} has no yx plane")
        grid = meta.get("chunk_grid") or {}
        if grid.get("name") != "regular":
            raise ValueError(f"{self.url}: chunk_grid {grid.get('name')!r}, only 'regular' is read")
        self.chunks = _shape((grid.get("configuration") or {}).get("chunk_shape"), rank, f"{self.url}: chunk_shape")
        if str(meta.get("data_type")) not in DTYPES:
            raise ValueError(f"{self.url}: data_type {meta.get('data_type')!r} is not one of {sorted(DTYPES)}")
        if meta.get("storage_transformers"):
            raise ValueError(f"{self.url}: storage_transformers {meta['storage_transformers']!r} are not read")
        codecs = meta.get("codecs")
        if not isinstance(codecs, list) or not all(isinstance(c, (dict, str)) for c in codecs):
            raise ValueError(f"{self.url}: codecs {codecs!r} is not a list of codecs")
        codecs = [(c, {}) if isinstance(c, str) else (str(c.get("name")), c.get("configuration") or {})
                  for c in codecs]
        listed = [c[0] for c in codecs]
        if (not listed or listed[0] != "bytes" or listed[1:] not in
                [tail for z in ([], *([n] for n in DECODERS)) for tail in (z, z + ["crc32c"])]):
            raise ValueError(f"{self.url}: codecs {listed} are not bytes, then at most one of {sorted(DECODERS)}, "
                             "then at most crc32c (sharding_indexed, transpose and other codecs are not read)")
        order = {"little": "<", "big": ">"}.get(str(codecs[0][1].get("endian", "little")))
        if order is None:
            raise ValueError(f"{self.url}: bytes codec endian {codecs[0][1].get('endian')!r}")
        self.stored = np.dtype(DTYPES[str(meta["data_type"])]).newbyteorder(order)   # as in the chunks
        self.compressor: str | None = listed[1] if len(listed) > 1 and listed[1] != "crc32c" else None
        self.checksum = listed[-1] == "crc32c"      # 4 bytes after each encoded chunk; not checked
        fill = meta.get("fill_value")
        if isinstance(fill, str) and (fill not in FLOATS or self.stored.kind != "f"):
            raise ValueError(f"{self.url}: fill_value {fill!r} is not read")
        self.fill = np.array(0 if fill is None else FLOATS[fill] if isinstance(fill, str) else fill
                             ).astype(self.stored.newbyteorder("="))[()]
        encoding = meta.get("chunk_key_encoding") or {}
        style, conf = encoding.get("name", "default"), encoding.get("configuration") or {}
        if style not in ("default", "v2"):
            raise ValueError(f"{self.url}: chunk_key_encoding {style!r}")
        self.separator: str = conf.get("separator") or ("/" if style == "default" else ".")
        self.prefix = f"c{self.separator}" if style == "default" else ""
        self.members = {n[len(prefix):] for n in names if n.startswith(prefix)}
        # what the array calls its axes, for the errors; nothing is decided by a name but that y and x are last
        named = meta.get("dimension_names")
        named = named if isinstance(named, list) and len(named) == rank else [None] * rank
        self.names = [f"axis {i}" + (f" ({n})" if n is not None else "") for i, n in enumerate(named)]
        lower = [str(n).lower() for n in named]
        if {"y", "x"} & set(lower) and lower[-2:] != ["y", "x"]:
            raise ValueError(f"{self.url}: dimension_names {named} put y and x elsewhere than last; this snippet "
                             f"reads an array whose last two axes are y and x")

    def offered(self) -> str:
        """The axes before y and x and their indices, as a param error lists them."""
        lead = [f"{name} has {n} entries (0..{n - 1})" for name, n in zip(self.names, self.shape[:-2])]
        return "; ".join(lead) if lead else "none"


class _PlaneStack:
    """The stored array with each axis before y and x either fixed at one index or kept; the kept ones, flattened
    in C order, are the z axis."""

    def __init__(self, io: IO, meta: _Meta, index: object):
        self._io, self._m = io, meta
        lead = meta.shape[:-2]
        what = (f"{meta.url} has shape {meta.shape}: before its yx plane ({meta.shape[-2]} x {meta.shape[-1]}) "
                f"{meta.offered()}")
        if index is None:
            index = [None] * len(lead)
        if not isinstance(index, list) or len(index) != len(lead):
            raise ValueError(f"params.index {index!r} must be a list with one entry per axis before y and x "
                             f"({len(lead)} here), each an index that fixes the axis or null to keep it. {what}")
        for i, (v, n) in enumerate(zip(index, lead)):
            if v is not None and (isinstance(v, bool) or not isinstance(v, int) or not 0 <= v < n):
                raise ValueError(f"params.index {index!r}: entry {i} ({v!r}) is not null or an index of "
                                 f"{meta.names[i]}, 0..{n - 1}. {what}")
        self._fixed: list[int | None] = list(index)
        self._kept: tuple[int, ...] = tuple(n for v, n in zip(index, lead) if v is None)   # lengths of the kept axes
        self.axes = "zyx" if self._kept else "yx"
        self.shape: tuple[int, ...] = (*([int(np.prod(self._kept))] if self._kept else []), *meta.shape[-2:])
        self.dtype = meta.stored.newbyteorder("=")
        self.voxel_size_nm: dict[str, float] | None = None      # a plain array states none
        # a chunk is decoded whole, so a box costs its chunks: its plane, when chunks do not divide the plane
        self.access = "plane" if all(c >= n for c, n in zip(meta.chunks[-2:], meta.shape[-2:])) else "chunk"
        self._decoded: dict[str, np.ndarray] = {}   # chunk key -> the chunk, oldest first

    def plane_index(self, z: int) -> tuple[int, ...]:
        """The stored index, on the axes before y and x, of plane `z` of this array (not part of `Array`)."""
        kept = iter(np.unravel_index(z, self._kept)) if self._kept else iter(())
        return tuple(int(next(kept)) if v is None else v for v in self._fixed)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        m = self._m
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"region keys {unknown} are not axes of this array ({self.axes})")
        picks = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]  # IndexError if out
        kept = [p.ndim == 1 for p in picks]
        picks = [p.reshape(-1) for p in picks]
        out = np.full([len(p) for p in picks], m.fill, self.dtype)
        planes = [self.plane_index(int(z)) for z in picks[0]] if self._kept else [self.plane_index(0)]
        yx = []                                     # per plane axis: (chunk index, positions in out, indices in it)
        for p, size in zip(picks[-2:], m.chunks[-2:]):
            ks = p // size
            yx.append([(int(k), np.flatnonzero(ks == k), p[ks == k] - k * size) for k in np.unique(ks)])
        if out.size:
            for at, lead in enumerate(planes):
                target = out[at] if self._kept else out
                for ky, rows, in_y in yx[0]:
                    for kx, cols, in_x in yx[1]:
                        chunk = self._chunk([i // c for i, c in zip(lead, m.chunks)] + [ky, kx])
                        if chunk is not None:       # a chunk never written stays fill_value
                            inside = tuple(i % c for i, c in zip(lead, m.chunks))
                            target[np.ix_(rows, cols)] = chunk[inside][np.ix_(in_y, in_x)]
        return out.reshape([len(p) for p, keep in zip(picks, kept) if keep])

    def _chunk(self, k: list[int]) -> np.ndarray | None:
        """Chunk `k` decoded, or None when the zip has no member for it. Up to CACHE_BYTES are kept, and always
        the last."""
        m = self._m
        key = m.prefix + m.separator.join(str(i) for i in k)
        if key not in m.members:
            return None
        if key in self._decoded:
            self._decoded[key] = self._decoded.pop(key)          # most recently used last
            return self._decoded[key]
        where = f"{m.under}{key}"
        data = _bytes(self._io, where)
        if m.checksum:
            data = data[:-4]
        if m.compressor is not None:
            data = DECODERS[m.compressor](data)
        size = int(np.prod(m.chunks)) * m.stored.itemsize
        if len(data) != size:
            raise ValueError(f"{where}: {len(data)} bytes decoded, a {m.stored} chunk of {m.chunks} holds {size}")
        chunk = np.frombuffer(data, m.stored).reshape(m.chunks)
        self._decoded[key] = chunk
        while len(self._decoded) > 1 and sum(c.nbytes for c in self._decoded.values()) > CACHE_BYTES:
            del self._decoded[next(iter(self._decoded))]
        return chunk


def _bytes(io: IO, url: str) -> bytes:
    """A zip member whole: by range when the zip stores it, staged (inflated and CRC-checked) when it is deflated."""
    try:
        with io.open(url) as fh:
            return fh.read()
    except NeedsFetch:
        return io.fetch(url).read_bytes()


def _shape(listed: object, rank: int | None, what: str) -> tuple[int, ...]:
    if (not isinstance(listed, list) or rank is not None and len(listed) != rank
            or not all(isinstance(n, int) and not isinstance(n, bool) and n >= 1 for n in listed)):
        raise ValueError(f"{what} {listed!r} is not {'a list of' if rank is None else rank} positive integers")
    return tuple(listed)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one array, got {len(src.urls)} urls")
    return _PlaneStack(io, _Meta(io, src.urls[0]), src.params.get("index"))
