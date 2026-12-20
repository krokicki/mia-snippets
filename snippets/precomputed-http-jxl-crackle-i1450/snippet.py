"""One scale of a Neuroglancer precomputed volume (image or segmentation) at a plain HTTP(S) URL.

The URL is the layer's root or its `info` object. `info` gives the scales (x, y, z in the file; the array is
presented z, y, x), and one of them is opened: the first, or the one `params.scale` names by index or by key. Chunks are read where the scale keeps
them: in `neuroglancer_uint64_sharded_v1` shard files, by range (the shard index, one minishard index and the
chunk's bytes, found through the chunk's compressed Morton code), or as one object per chunk. Encodings `raw`,
`jpeg`, `jxl`, `compressed_segmentation` and `crackle` are decoded: a `jxl` chunk is one JPEG XL image, and a
`crackle` chunk (seung-lab/crackle: per plane a crack code that draws the borders between regions, and a table
that names each region's id) is decoded here with numpy, one plane at a time, only the planes a read asks for.
A chunk object the store keeps content-coded, brotli or gzip
(`Content-Encoding: br` / `gzip`, which `io` hands on as stored and does not name), is told from a plain one by
its bytes and decoded first. A chunk the store does not hold reads as 0. With `params.grid` the scale is presented
on another layer's voxel grid, at the index the two `voxel_offset`s put it: a segmentation that covers a sub-box
of its image then has the image's shape.

The opened array offers the coarser scales the layer stores on the same grid (`scales`, SPEC §2), each opened by
`params.scale`, and the chunks under a box are fetched together (`io.read_many`) where the harness has that.
"""
import json
import zlib

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

CACHE_BYTES = 128 << 20      # decoded chunks kept per array (most recently used)
INDEX_CACHE = 256            # shard indexes and minishard indexes kept per array, each
DTYPES = ("uint8", "int8", "uint16", "int16", "uint32", "int32", "uint64", "float32")
ENCODINGS = ("raw", "jpeg", "jxl", "compressed_segmentation", "crackle")
GZIP = b"\x1f\x8b"
JPEG = b"\xff\xd8"
JXL = (b"\xff\x0a", b"\x00\x00\x00\x0cJXL \r\n\x87\n")      # a bare JPEG XL codestream, or one in its container
CRKL = b"crkl"
BITS = (0, 1, 2, 4, 8, 16, 32)       # bits per voxel a compressed_segmentation block may have


class _Scale:
    """One scale of the layer at `url`, from its `info`: chosen by `scale` (its index) or by `resolution`."""

    def __init__(self, io: IO, url: str, scale: object = None, resolution: tuple[float, ...] | None = None,
                 asked_by: str = ""):
        self.root = _root(url)
        info = _json(io, f"{self.root}/info")
        if info is None:
            raise FileNotFoundError(f"{self.root}/info not found (HTTP 404): the url must be the root of a "
                                    "Neuroglancer precomputed layer (the directory that holds `info`) or its info")
        scales = info.get("scales")
        if info.get("type") not in ("image", "segmentation") or not isinstance(scales, list) or not scales:
            raise ValueError(f"{self.root}/info is not a precomputed volume: type {info.get('type')!r} with "
                             f"{len(scales) if isinstance(scales, list) else 'no'} scales (image and segmentation "
                             "layers are read; meshes, skeletons and annotations are not)")
        if info.get("data_type") not in DTYPES:
            raise ValueError(f"{self.root}/info: data_type {info.get('data_type')!r} is not one of {list(DTYPES)}")
        self.dtype = np.dtype(info["data_type"])
        self.channels = int(info.get("num_channels", 1))
        if self.channels < 1:
            raise ValueError(f"{self.root}/info: num_channels {info.get('num_channels')!r}")
        s = self._choose(scales, scale, resolution, asked_by)
        self.listed: list = scales                                                   # every scale of the layer's info
        self.index: int = scales.index(s)
        self.key: str = str(s["key"])
        self.resolution = tuple(float(r) for r in s["resolution"])                  # nm, x y z
        self.size = tuple(int(n) for n in s["size"])                               # voxels, x y z
        self.offset = tuple(int(n) for n in s.get("voxel_offset") or (0, 0, 0))    # voxels, x y z
        self.chunk = tuple(int(n) for n in s["chunk_sizes"][0])                    # voxels, x y z
        if not (len(self.resolution) == len(self.size) == len(self.offset) == len(self.chunk) == 3) \
                or min(self.size) < 1 or min(self.chunk) < 1:
            raise ValueError(f"{self.root}/info scale {self.key!r}: size {s.get('size')}, voxel_offset "
                             f"{s.get('voxel_offset')}, chunk_sizes {s.get('chunk_sizes')}, resolution "
                             f"{s.get('resolution')}")
        self.grid = tuple(-(-n // c) for n, c in zip(self.size, self.chunk))        # chunks, x y z
        self.encoding: str = s.get("encoding")
        if self.encoding not in ENCODINGS:
            raise ValueError(f"{self.root}/info scale {self.key!r}: encoding {self.encoding!r} is not one of "
                             f"{list(ENCODINGS)}")
        if self.encoding == "jpeg" and (self.dtype != np.uint8 or self.channels not in (1, 3)):
            raise ValueError(f"{self.root}/info scale {self.key!r}: jpeg with data_type {self.dtype} and "
                             f"{self.channels} channels (uint8 with 1 or 3 is what the format allows)")
        if self.encoding == "jxl" and (self.dtype != np.uint8 or self.channels not in (1, 3, 4)):
            raise ValueError(f"{self.root}/info scale {self.key!r}: jxl with data_type {self.dtype} and "
                             f"{self.channels} channels (uint8 with 1, 3 or 4 is what this snippet reads)")
        if self.encoding == "crackle" and (self.dtype.kind != "u" or self.channels != 1):
            raise ValueError(f"{self.root}/info scale {self.key!r}: crackle with data_type {self.dtype} and "
                             f"{self.channels} channels (one channel of unsigned ids is what this snippet reads)")
        self.block: tuple[int, ...] = ()
        if self.encoding == "compressed_segmentation":
            self.block = tuple(int(n) for n in s.get("compressed_segmentation_block_size") or ())
            if self.dtype not in (np.uint32, np.uint64) or len(self.block) != 3 or min(self.block) < 1:
                raise ValueError(f"{self.root}/info scale {self.key!r}: compressed_segmentation with data_type "
                                 f"{self.dtype} and block size {s.get('compressed_segmentation_block_size')}")
        self.sharding: dict | None = s.get("sharding")
        if self.sharding is not None:
            sh = self.sharding
            if sh.get("@type") != "neuroglancer_uint64_sharded_v1" or sh.get("hash") != "identity" \
                    or sh.get("minishard_index_encoding", "raw") not in ("raw", "gzip") \
                    or sh.get("data_encoding", "raw") not in ("raw", "gzip"):
                raise ValueError(f"{self.root}/info scale {self.key!r}: sharding {sh!r}; this snippet reads "
                                 "neuroglancer_uint64_sharded_v1 with hash identity and raw or gzip encodings")
            self.preshift, self.minishard_bits, self.shard_bits = (
                int(sh["preshift_bits"]), int(sh["minishard_bits"]), int(sh["shard_bits"]))

    def _choose(self, scales: list, scale: object, resolution: tuple[float, ...] | None, asked_by: str) -> dict:
        offered = "; ".join(f"{i}: key {s.get('key')!r}, resolution {s.get('resolution')} nm, size {s.get('size')} "
                            f"(x, y, z), {s.get('encoding')}" for i, s in enumerate(scales))
        if resolution is not None:      # the grid layer's scale is the one with the placed layer's voxel size
            for s in scales:
                if tuple(float(r) for r in s.get("resolution") or ()) == resolution:
                    return s
            raise ValueError(f"params.grid {self.root} has no scale of resolution {list(resolution)} nm, the "
                             f"resolution of {asked_by}; an array is only placed on a grid of its own voxel size. "
                             f"Its scales are {offered}")
        if scale is None:
            return scales[0]
        if isinstance(scale, int) and not isinstance(scale, bool) and 0 <= scale < len(scales):
            return scales[scale]
        for s in scales if isinstance(scale, str) else ():
            if s.get("key") == scale:
                return s
        raise ValueError(f"params.scale {scale!r} is not a scale of {self.root}: give the index or the key of one "
                         f"of {offered}")


class _Precomputed:
    def __init__(self, io: IO, scale: _Scale, grid: _Scale | None):
        self._io, self._s = io, scale
        self.axes = "zyx" if scale.channels == 1 else "czyx"
        self.dtype = scale.dtype
        self.access = "chunk"
        self.voxel_size_nm = dict(zip("zyx", scale.resolution[::-1])) if min(scale.resolution) > 0 else None
        placed = grid or scale
        # index of this scale's voxel 0 on the presented grid, and that grid's extent, both z y x
        self._shift = tuple(o - g for o, g in zip(scale.offset[::-1], placed.offset[::-1]))
        self._extent = placed.size[::-1]
        self.shape: tuple[int, ...] = self._extent if scale.channels == 1 else (scale.channels, *self._extent)
        # decoded chunks (c, z, y, x), oldest first; ids in the narrowest unsigned type that holds them
        self._chunks: dict[tuple[int, ...], np.ndarray] = {}
        self._absent: set[tuple[int, ...]] = set()                # chunks the store does not hold
        self._shards: dict[str, np.ndarray | None] = {}           # shard file -> its index, None when not there
        self._minishards: dict[tuple[str, int], dict[int, tuple[int, int]]] = {}   # chunk id -> (offset, length)
        self.scales = _offered(io, scale, placed)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sels = [region.get(a, slice(None)) for a in self.axes]
        picks = [range(n)[s] if isinstance(s, slice) else range(range(n)[s], range(n)[s] + 1)
                 for s, n in zip(sels, self.shape)]     # an int out of range raises IndexError, like numpy
        if any(len(p) == 0 for p in picks):
            block = np.empty([len(p) for p in picks], self.dtype)
        else:
            lo = [min(p[0], p[-1]) for p in picks]
            hi = [max(p[0], p[-1]) + 1 for p in picks]
            if self.axes == "zyx":
                block = self._box(lo, hi, 0, 1)[0]
            else:
                block = self._box(lo[1:], hi[1:], lo[0], hi[0])
            for i, p in enumerate(picks):
                if p.step != 1:
                    block = np.take(block, np.asarray(p) - lo[i], axis=i)
        return block[tuple(slice(None) if isinstance(s, slice) else 0 for s in sels)]

    def _box(self, lo: list[int], hi: list[int], c_lo: int, c_hi: int) -> np.ndarray:
        """Channels [c_lo, c_hi) of voxels [lo, hi) (z, y, x) of the presented grid; 0 outside the stored scale."""
        s = self._s
        out = np.zeros([c_hi - c_lo] + [h - l for l, h in zip(lo, hi)], self.dtype)
        size, chunk = s.size[::-1], s.chunk[::-1]
        # the same box in the stored scale's own index, clipped to its extent
        a_lo = [max(l - sh, 0) for l, sh in zip(lo, self._shift)]
        a_hi = [min(h - sh, n) for h, sh, n in zip(hi, self._shift, size)]
        if any(h <= l for l, h in zip(a_lo, a_hi)):
            return out
        spans = [range(l // c, (h - 1) // c + 1) for l, h, c in zip(a_lo, a_hi, chunk)]
        under = [tuple(sp[i] for sp, i in zip(spans, idx)) for idx in np.ndindex(*[len(sp) for sp in spans])]   # z y x
        # the stored bytes of every chunk under the box that is not held decoded, fetched together
        stored = self._stored([cidx for cidx in under if cidx not in self._chunks and cidx not in self._absent])
        for cidx in under:
            data = self._chunk(cidx, stored)
            if data is None:
                continue
            src, dst = [slice(c_lo, c_hi)], [slice(None)]
            for k, c, l, h, sh, o in zip(cidx, chunk, a_lo, a_hi, self._shift, lo):
                start, stop = max(l, k * c), min(h, (k + 1) * c)        # in the stored scale's index
                src.append(slice(start - k * c, stop - k * c))
                dst.append(slice(start + sh - o, stop + sh - o))
            try:
                out[tuple(dst)] = data[tuple(src)]
            except ValueError as e:     # a crackle plane is decoded here, when it is first read
                if not isinstance(data, _Crackle):
                    raise
                raise ValueError(f"{s.root}/{s.key}: chunk {list(cidx[::-1])} (x, y, z) does not decode as "
                                 f"crackle: {e}") from e
        return out

    def _chunk(self, cidx: tuple[int, ...],
               stored: dict[tuple[int, ...], tuple[str, bytes | None]]) -> "np.ndarray | _Crackle | None":
        """The decoded chunk at grid index `cidx` (z, y, x) as (c, z, y, x), clipped to the scale's extent as the
        format stores it; None when the store does not hold it. A crackle chunk is its opened stream, which is
        indexed like the array and decodes the planes it is asked for. `stored` holds the bytes fetched for the box; a
        chunk that is neither there nor held decoded is fetched by itself."""
        if cidx in self._absent:
            return None
        if cidx in self._chunks:
            self._chunks[cidx] = self._chunks.pop(cidx)     # most recently used last
            return self._chunks[cidx]
        s = self._s
        name, data = stored[cidx] if cidx in stored else self._stored([cidx])[cidx]
        shape = self._extent_of(cidx)
        if data is None:
            self._absent.add(cidx)
            return None
        length = len(data)
        try:
            if s.sharding is None:
                data = _uncoded(data, s, shape)     # a body stored content-coded is handed on as stored
            chunk = _Crackle(data, shape, s.dtype) if s.encoding == "crackle" else _narrow(_decode(data, s, shape))
        except Exception as e:
            raise ValueError(f"{s.root}/{s.key}/{name}: chunk {list(cidx[::-1])} (x, y, z) of {length} bytes "
                             f"does not decode as {s.encoding}: {type(e).__name__}: {e}") from e
        self._chunks[cidx] = chunk
        while len(self._chunks) > 1 and sum(c.nbytes for c in self._chunks.values()) > CACHE_BYTES:
            del self._chunks[next(iter(self._chunks))]
        return chunk

    def _extent_of(self, cidx: tuple[int, ...]) -> list[int]:
        """The voxels (x, y, z) of the chunk at grid index `cidx` (z, y, x): the last of an axis is clipped."""
        s = self._s
        return [min(c, n - k * c) for c, n, k in zip(s.chunk, s.size, cidx[::-1])]

    def _stored(self, cidxs: list[tuple[int, ...]]) -> dict[tuple[int, ...], tuple[str, bytes | None]]:
        """Per chunk (grid index z, y, x): (the object or shard file it is in, its bytes as stored, or None when
        the store does not hold it). The chunks are fetched together: one object each, or from shard files in
        three rounds (the shard indexes, the minishard indexes, the chunks' own bytes)."""
        s = self._s
        if not cidxs:
            return {}
        if s.sharding is None:
            names = []
            for cidx in cidxs:
                begin = [k * c for k, c in zip(cidx[::-1], s.chunk)]                 # x y z, in the scale's index
                names.append("_".join(f"{b + o}-{b + n + o}" for b, n, o in zip(begin, self._extent_of(cidx), s.offset)))
            bodies = self._many([f"{s.root}/{s.key}/{name}" for name in names])
            return dict(zip(cidxs, zip(names, bodies)))
        base = 16 << s.minishard_bits       # the shard index: a [start, end) pair per minishard, counted from its end
        places = {}                         # chunk -> (shard file, minishard, chunk id)
        for cidx in cidxs:
            code = _morton(cidx[::-1], s.grid)      # the chunk id; hash identity leaves it as it is
            shifted = code >> s.preshift
            shard = (shifted >> s.minishard_bits) & ((1 << s.shard_bits) - 1)
            places[cidx] = (f"{shard:0{-(-s.shard_bits // 4)}x}.shard", shifted & ((1 << s.minishard_bits) - 1), code)
        url = f"{s.root}/{s.key}/"
        # round 1: the index of each shard file not seen yet
        shards = {name: self._shards[name] for name, _, _ in places.values() if name in self._shards}
        unseen = sorted({name for name, _, _ in places.values()} - set(shards))
        for name, head in zip(unseen, self._many([(url + name, 0, base) for name in unseen])):
            shards[name] = None if head is None else np.frombuffer(head, "<u8").reshape(-1, 2)
        # round 2: each minishard index not seen yet, of the shards that are there
        minishards = {(name, mini): self._minishards[name, mini] for name, mini, _ in places.values()
                      if (name, mini) in self._minishards}
        unseen = sorted({(name, mini) for name, mini, _ in places.values() if shards[name] is not None} - set(minishards))
        spans = {key: tuple(int(v) for v in shards[key[0]][key[1]]) for key in unseen}
        filled = [key for key in unseen if spans[key][1] > spans[key][0]]
        bodies = self._many([(url + name, base + spans[name, mini][0], base + spans[name, mini][1]) for name, mini in filled])
        for key in unseen:
            minishards[key] = {}
        for key, body in zip(filled, bodies):
            if body is None:
                raise ValueError(f"{url}{key[0]}: the shard index names a minishard index and the file is not there")
            if s.sharding.get("minishard_index_encoding", "raw") == "gzip":
                body = zlib.decompress(body, 31)
            table = np.frombuffer(body, "<u8").reshape(3, -1)      # ids, offsets, lengths; the first two as deltas
            ids, lengths = np.cumsum(table[0]), table[2]
            # an offset counts from the end of the chunk before it, the first from the end of the shard index
            before = np.zeros_like(lengths)
            before[1:] = np.cumsum(lengths)[:-1]
            offsets = np.cumsum(table[1]) + before
            minishards[key] = {int(i): (int(o), int(n)) for i, o, n in zip(ids, offsets, lengths)}
        for cache, found in ((self._shards, shards), (self._minishards, minishards)):
            for key, value in found.items():
                if key not in cache:
                    _trim(cache)
                    cache[key] = value
        # round 3: the bytes of each chunk a minishard index lists
        listed = {cidx: found for cidx, (name, mini, code) in places.items()
                  if shards[name] is not None and (found := minishards[name, mini].get(code)) is not None}
        bodies = self._many([(url + places[cidx][0], base + offset, base + offset + length)
                             for cidx, (offset, length) in listed.items()])
        out: dict[tuple[int, ...], tuple[str, bytes | None]] = {cidx: (name, None) for cidx, (name, _, _) in places.items()}
        for cidx, data in zip(listed, bodies):
            if data is None:
                raise ValueError(f"{url}{places[cidx][0]}: a minishard index lists the chunk and the file is not there")
            if s.sharding.get("data_encoding", "raw") == "gzip":
                data = zlib.decompress(data, 31)
            out[cidx] = (places[cidx][0], data)
        return out

    def _many(self, reads: list) -> list[bytes | None]:
        """The bytes of each read, in order: a url (the whole object) or (url, start, end); None for an object the
        server says is not there. Together where the harness can (`io.read_many`); one at a time on a harness
        pinned before it, and where an object has to be staged whole (`NeedsFetch`)."""
        many = getattr(self._io, "read_many", None)
        bodies = None
        if many is not None:
            try:
                bodies = many(reads)
            except NeedsFetch:      # no Content-Length, or a server without Range
                pass
        if bodies is None:
            bodies = [_body(self._io, read) if isinstance(read, str) else self._range(*read) for read in reads]
        for read, data in zip(reads, bodies):
            if not isinstance(read, str) and data is not None and len(data) != read[2] - read[1]:
                raise ValueError(f"{read[0]}: bytes {read[1]}-{read[2]} asked for, {len(data)} read: the file is "
                                 "shorter than its shard index says")
        return bodies

    def _range(self, url: str, start: int, end: int) -> bytes | None:
        """Bytes [start, end) of a shard file, or None when the server says 404: a shard that was never written."""
        try:
            fh = self._io.open(url)
        except Exception as e:      # io raises its HTTP client's status error; 404 is the only status read as absence
            if getattr(getattr(e, "response", None), "status_code", None) == 404:
                return None
            raise
        with fh:
            fh.seek(start)
            return fh.read(end - start)


def _offered(io: IO, opened: _Scale, placed: _Scale) -> list[dict]:
    """The coarser scales of the layer that the harness may read in place of `opened` (SPEC §2), each as its
    whole-number factors per axis and the `scale` param that opens it. `placed` is the scale whose grid the array
    is presented on: `opened` itself, or the grid layer's scale of its resolution.

    A scale is offered only where the format says that its voxel i covers the presented array's voxels i·f to
    (i+1)·f: its resolution is a whole multiple of the opened one's, the same along x and y; the grid it is
    presented on (its own, or the grid layer's scale of its resolution, which must exist) starts where the
    presented one does (`voxel_offset` times the factor is the presented grid's `voxel_offset`, on every axis)
    and has the presented size over the factor, rounded up; the same holds of the scale's own grid against the
    opened scale's; and this snippet reads it. Any other is left out."""
    offered = []
    for index, listed in enumerate(opened.listed):
        try:
            resolution = tuple(float(r) for r in listed["resolution"])
            factors = [r / o for r, o in zip(resolution, opened.resolution)]       # x y z
            if index == opened.index or any(f < 1 or f != int(f) for f in factors) or max(factors) == 1 \
                    or factors[0] != factors[1]:
                continue
            factors = [int(f) for f in factors]
            scale = _Scale(io, opened.root, scale=index)        # raises for one this snippet does not read
            grid = scale if placed is opened else _Scale(io, placed.root, resolution=resolution)
        except Exception:
            continue
        if all(o * f == p and n == -(-m // f)
               for coarse, fine in ((grid, placed), (scale, opened))
               for o, n, f, p, m in zip(coarse.offset, coarse.size, factors, fine.offset, fine.size)):
            x, y, z = factors
            offered.append({"factors": {axis: f for axis, f in (("z", z), ("y", y), ("x", x)) if f > 1},
                            "params": {"scale": index}})
    return offered


class _Crackle:
    """One crackle chunk (seung-lab/crackle, stream versions 0 and 1), indexed (c, z, y, x) like a decoded chunk.

    The stream is a header, the length of each plane's crack code, the labels, and the crack codes; version 1
    adds checksums. A plane's crack code draws the borders in that plane, the regions they leave are numbered in
    the order a row-by-row scan meets them, and the labels give each region's id. So a plane is decoded by
    itself, when a read first asks for it, and kept as its regions and their ids."""

    def __init__(self, data: bytes, shape: list[int], dtype: np.dtype):
        version = data[4] if len(data) > 4 else None
        head = {0: 24, 1: 29}.get(version)
        if data[:4] != CRKL or head is None or len(data) < head:
            raise ValueError(f"the {len(data)} bytes (starting {data[:8].hex()}) do not start a crackle stream "
                             "of version 0 or 1 ('crkl', then the version)")
        if version == 1 and _crc8(data[5:28]) != data[28]:
            raise ValueError("the crackle header does not match its checksum (crc8)")
        field = int.from_bytes(data[5:7], "little")
        sx, sy, sz = size = [int.from_bytes(data[i:i + 4], "little") for i in (7, 11, 15)]
        if size != list(shape):
            raise ValueError(f"a crackle stream of {size} voxels (x, y, z) for a chunk of {list(shape)}")
        width, stored = 1 << (field & 3), 1 << (field >> 2 & 3)
        labels, signed, markov = field >> 5 & 3, field >> 8 & 1, field >> 9 & 15
        grid = min(1 << data[19], max(sx, sy))
        if labels or signed or markov or -(-sx // grid) * -(-sy // grid) != 1 or width > dtype.itemsize:
            raise ValueError(
                f"a crackle stream with labels {('flat', 'fixed width pins', 'pins', 'reserved')[labels]}, "
                f"{'signed' if signed else 'unsigned'} ids of {width} bytes, a Markov model of order {markov} and a "
                f"grid of 2^{data[19]} voxels; this snippet reads flat labels, unsigned ids no wider than the "
                f"layer's {dtype}, crack codes without a Markov model and one grid per plane")
        self.permissible = bool(field >> 4 & 1)     # the crack code draws where regions join, not where they part
        self.shape = (1, sz, sy, sx)
        self._data = data
        at = head + 4 * sz + (4 if version else 0)          # the labels, after the crack codes' lengths
        ends = at + int.from_bytes(data[20:head - version], "little")
        self._codes = ends + np.append(0, np.cumsum(np.frombuffer(data, "<u4", sz, head), dtype=np.int64))
        count = int.from_bytes(data[at:at + 8], "little")
        self._ids = np.frombuffer(data, f"<u{stored}", count, at + 8).astype(dtype)      # the chunk's ids
        at += 8 + stored * count
        self._regions = np.frombuffer(data, f"<u{_width(sx * sy)}", sz, at).astype(np.int64)     # per plane
        at += _width(sx * sy) * sz
        self._first = np.append(0, np.cumsum(self._regions))
        self._which = np.frombuffer(data[at:ends], f"<u{_width(count)}", (ends - at) // _width(count))
        if self._codes[-1] > len(data) or len(self._which) < self._first[-1] \
                or (len(self._which) and int(self._which.max()) >= count):
            raise ValueError(f"a crackle stream of {len(data)} bytes whose crack codes end at {self._codes[-1]} "
                             f"and whose labels name {len(self._which)} regions of {self._first[-1]} by {count} ids")
        self._planes: dict[int, tuple[np.ndarray, np.ndarray]] = {}      # z -> (region of each pixel, id of each region)

    @property
    def nbytes(self) -> int:
        return len(self._data) + sum(cc.nbytes + ids.nbytes for cc, ids in self._planes.values())

    def __getitem__(self, key: tuple[slice, ...]) -> np.ndarray:
        c, zs, ys, xs = key
        planes = []
        for z in range(*zs.indices(self.shape[1])):
            if z not in self._planes:
                code = self._data[self._codes[z]:self._codes[z + 1]]
                try:
                    cc, n = _components(code, self.shape[3], self.shape[2], self.permissible)
                except Exception as e:
                    raise ValueError(f"the crack code of plane {z}: {type(e).__name__}: {e}") from e
                if n != self._regions[z]:
                    raise ValueError(f"the crack code of plane {z} draws {n} regions and the labels name "
                                     f"{self._regions[z]}")
                self._planes[z] = (cc.astype(np.uint16 if n <= 1 << 16 else np.uint32),
                                   self._ids[self._which[self._first[z]:self._first[z] + n]])
            cc, ids = self._planes[z]
            planes.append(ids[cc[ys, xs]])
        return np.stack(planes)[None][c]


def _width(n: int) -> int:
    """The bytes crackle stores a number in that may be as large as `n`."""
    return 1 if n < 1 << 8 else 2 if n < 1 << 16 else 4 if n < 1 << 32 else 8


def _crc8(data: bytes) -> int:
    """crackle's header checksum: CRC-8 with the polynomial 0xE7 (bits reflected), started at 0xFF."""
    crc = 0xFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xE7 if crc & 1 else crc >> 1
    return crc


def _cracks(code: bytes, sx: int, sy: int) -> tuple[np.ndarray, np.ndarray]:
    """The cracks that one plane's crack code draws between its pixels: `down[y, x]` is the crack between pixels
    (x - 1, y) and (x, y), `across[y, x]` the one between (x, y - 1) and (x, y).

    The code is a list of start corners (the corners of the pixels form a grid of (sx + 1) by (sy + 1)) and a
    stream of moves, 2 bits each and each stored as the difference from the move before: up, right, down, left.
    From each start a chain of moves walks along cracks. A move followed by its opposite is no step: up-down or
    left-right marks a branch point ('b'), to which the walk returns at the matching down-up or right-left
    ('t'); the 't' that matches no 'b' ends the chain. The walk is followed here without a loop over its moves:
    the place before each step is the chain's start plus the steps so far, less those of the branches the walk
    has returned from."""
    wide = sx + 1                                           # a corner is x + wide * y
    down, across = np.zeros((sy, sx + 1), bool), np.zeros((sy + 1, sx), bool)
    if len(code) < 4:
        return down, across
    xw, yw = _width(sx + 1), _width(sy + 1)
    at, y, starts = 4 + yw, 0, []
    for _ in range(int.from_bytes(code[4:at], "little")):   # per row of corners that has starts: y, then its xs
        y += int.from_bytes(code[at:at + yw], "little")
        count = int.from_bytes(code[at + yw:at + yw + xw], "little")
        at += yw + xw
        starts.append(np.cumsum(np.frombuffer(code, f"<u{xw}", count, at), dtype=np.int64) + wide * y)
        at += xw * count
    if not starts:
        return down, across
    nodes = np.concatenate(starts)
    packed = np.frombuffer(code, np.uint8, offset=4 + int.from_bytes(code[:4], "little"))
    moves = np.cumsum((packed[:, None] >> np.arange(0, 8, 2, dtype=np.uint8)) & 3, dtype=np.uint8) & 3
    # a move and its opposite (they differ by 2) are one mark; of a run of such, the pairs are taken from the left
    place = np.arange(len(moves))
    turn = np.zeros(len(moves), bool)
    turn[1:] = (moves[1:] ^ moves[:-1]) == 2
    opens = turn.copy()
    opens[1:] &= ~turn[:-1]
    mark = turn & ((place - np.maximum.accumulate(np.where(opens, place, 0))) % 2 == 0)     # a pair's second move
    keep = ~np.append(mark[1:], False)
    moves, mark = moves[keep], mark[keep]
    back = mark & ((moves == 0) | (moves == 3))             # 't': down-up or right-left
    branch = mark & ~back                                   # 'b'
    depth = np.cumsum(branch.astype(np.int64) - back)
    last = np.flatnonzero(depth < np.minimum.accumulate(np.append(0, depth))[:-1])[:len(nodes)]    # each chain's end
    if len(last) < len(nodes):
        raise ValueError(f"{len(nodes)} chains start and the moves end {len(last)}")
    n = int(last[-1]) + 1                                   # what follows the last chain is padding
    moves, mark, back, branch, depth = moves[:n], mark[:n], back[:n], branch[:n], depth[:n]
    ending = np.zeros(n, bool)
    ending[last] = True
    chain = np.cumsum(ending) - ending
    first = np.append(0, last[:-1] + 1)                     # each chain's first symbol
    level = depth + chain + 1 + back        # of a 'b' and of the 't' that returns to it; 1 for a chain and its end
    step = np.where(mark, 0, np.array([-wide, 1, wide, -1])[moves])
    walked = np.cumsum(step)
    inner = np.flatnonzero(mark & ~ending)
    inner = inner[np.argsort(level[inner], kind="stable")]  # at one level 'b' and its 't' follow each other
    begun, done = inner[0::2], inner[1::2]
    if len(inner) % 2 or not (branch[begun].all() and back[done].all() and (level[begun] == level[done]).all()):
        raise ValueError("its branch points and returns do not pair")
    span = np.zeros(n, np.int64)                            # per 't': every step since the place it returns to
    span[done] = walked[done] - walked[begun]
    span[last] = walked[last] - walked[first] + step[first]
    backs = np.flatnonzero(back)
    key = level[backs] * (n + 1) + backs
    order = np.argsort(key)
    key, total = key[order], np.append(0, np.cumsum(span[backs][order]))

    def nested(lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
        """The steps inside the branches that the stretch from `lo` to its 't' at `hi` holds directly."""
        deeper = (level[hi] + 1) * (n + 1)
        return total[np.searchsorted(key, deeper + hi)] - total[np.searchsorted(key, deeper + lo)]

    jump = np.zeros(n, np.int64)                            # a 't' undoes the steps of its own stretch
    jump[done] = nested(begun, done) - span[done]
    jump[last] = nested(first, last) - span[last]
    walk = np.flatnonzero(~mark)
    if len(walk) == 0:
        return down, across
    move, before = moves[walk], (nodes[chain] + np.cumsum(step + jump) - step)[walk]
    y, x = np.divmod(before, wide)
    if before.min() < 0 or before.max() >= wide * (sy + 1) \
            or not np.choose(move, [y > 0, x < sx, y < sy, x > 0]).all():
        raise ValueError(f"it walks out of the plane's {sx} by {sy} pixels")
    up, right, lower, left = (move == m for m in range(4))
    down[y[up] - 1, x[up]] = True
    down[y[lower], x[lower]] = True
    across[y[left], x[left] - 1] = True
    across[y[right], x[right]] = True
    return down, across


def _components(code: bytes, sx: int, sy: int, permissible: bool) -> tuple[np.ndarray, int]:
    """The regions of one plane, (y, x), numbered from 0 in the order a scan along x, row after row, first meets
    them (the order crackle's labels name them in), and how many there are. Two pixels that share an edge are
    of one region where no crack parts them, or, in a `permissible` code, where a crack joins them."""
    down, across = _cracks(code, sx, sy)
    joined = across[1:sy] == permissible                    # pixel (x, y) with (x, y - 1), from y = 1
    starts = np.ones((sy, sx), bool)                        # the first pixel of each run of joined pixels in a row
    starts[:, 1:] = down[:, 1:sx] != permissible
    run = (np.cumsum(starts) - 1).reshape(sy, sx)
    count = int(run[-1, -1]) + 1
    pairs = np.unique(run[:-1][joined] * count + run[1:][joined])       # the runs that touch across rows
    a, b = pairs // count, pairs % count
    root = np.arange(count)                                 # of each run: the first run of its region
    while len(a):
        ra, rb = root[a], root[b]
        apart = ra != rb
        a, b, ra, rb = a[apart], b[apart], ra[apart], rb[apart]
        np.minimum.at(root, np.maximum(ra, rb), np.minimum(ra, rb))
        while True:
            onward = root[root]
            if np.array_equal(onward, root):
                break
            root = onward
    roots, region = np.unique(root, return_inverse=True)
    return region.reshape(-1)[run], len(roots)


def _trim(cache: dict) -> None:
    """Room for one more entry in a shard or minishard index cache: the oldest goes."""
    while len(cache) >= INDEX_CACHE:
        del cache[next(iter(cache))]


def _morton(xyz: tuple[int, ...], grid: tuple[int, ...]) -> int:
    """The compressed Morton code of a chunk's grid position: the bits of x, y and z interleaved from the lowest,
    x first, a dimension giving no further bit once the grid's extent in it is covered."""
    code, j = 0, 0
    for i in range(max(g - 1 for g in grid).bit_length()):
        for d in range(3):
            if (grid[d] - 1) >> i:
                code |= ((xyz[d] >> i) & 1) << j
                j += 1
    return code


def _blocks(shape: list[int], block: tuple[int, ...]) -> int:
    """How many compressed_segmentation blocks a chunk of `shape` (x, y, z) has; edge blocks count whole."""
    return int(np.prod([-(-n // b) for n, b in zip(shape, block)]))


def _is_chunk(data: bytes, s: _Scale, shape: list[int]) -> bool:
    """Whether `data` is a chunk of `shape` (x, y, z) in the scale's encoding as it stands. A content-coded body
    is not: it has another length than a raw chunk, does not start as a JPEG does, and is not laid out as a
    compressed_segmentation chunk (channel offsets, then a header per block whose top byte is a legal bit count)."""
    if s.encoding == "raw":
        return len(data) == int(np.prod(shape)) * s.channels * s.dtype.itemsize
    if s.encoding == "jpeg":
        return data[:2] == JPEG
    if s.encoding == "jxl":
        return data.startswith(JXL)
    if s.encoding == "crackle":
        return data[:4] == CRKL
    blocks = _blocks(shape, s.block)
    if len(data) % 4 or len(data) < 4 * s.channels * (1 + 2 * blocks):
        return False
    words = np.frombuffer(data, "<u4")
    for start in words[:s.channels].tolist():
        if not s.channels <= start <= len(words) - 2 * blocks:
            return False
        if not np.isin(words[start:start + 2 * blocks:2] >> 24, BITS).all():
            return False
    return True


def _uncoded(data: bytes, s: _Scale, shape: list[int]) -> bytes:
    """A chunk object's bytes without the content coding they are stored with. `io` hands a body on as its server
    stores it and does not say whether it is coded, so the bytes decide: a chunk in the scale's encoding as it
    stands is returned as it is; gzip starts with its magic; brotli has none, and is what is left to try."""
    if _is_chunk(data, s, shape):
        return data
    if data[:2] == GZIP:
        return bytes(imagecodecs.gzip_decode(data))
    try:
        return bytes(imagecodecs.brotli_decode(data))
    except Exception as e:
        raise ValueError(f"the stored bytes (starting {data[:8].hex()}) are neither a {s.encoding} chunk of "
                         f"{shape} (x, y, z) as they stand, nor gzip, nor brotli ({type(e).__name__})") from e


def _narrow(chunk: np.ndarray) -> np.ndarray:
    """An unsigned chunk in the narrowest unsigned type that holds its values: a 512x512x16 chunk of uint64 ids
    is 32 MiB as stored and 4 MiB when its ids are below 256, so the cache holds as many label chunks as raw."""
    if chunk.dtype.kind != "u" or chunk.dtype.itemsize == 1 or chunk.size == 0:
        return chunk
    top = int(chunk.max())
    for narrow in (np.uint8, np.uint16, np.uint32):
        if np.dtype(narrow).itemsize < chunk.dtype.itemsize and top <= np.iinfo(narrow).max:
            return chunk.astype(narrow)
    return chunk


def _decode(data: bytes, s: _Scale, shape: list[int]) -> np.ndarray:
    """A chunk's bytes as (c, z, y, x) in the native byte order; `shape` is the chunk's x, y, z."""
    x, y, z = shape
    if s.encoding == "raw":         # [x, y, z, c] in Fortran order, little-endian
        if len(data) != x * y * z * s.channels * s.dtype.itemsize:
            raise ValueError(f"a {s.dtype} chunk of {shape} with {s.channels} channels holds "
                             f"{x * y * z * s.channels * s.dtype.itemsize} bytes")
        return np.frombuffer(data, s.dtype.newbyteorder("<")).reshape(s.channels, z, y, x).astype(s.dtype, copy=False)
    if s.encoding == "jpeg":        # any width and height: the rows end to end are [x, y, z] in Fortran order
        image = np.asarray(imagecodecs.jpeg_decode(data))
        samples = 1 if image.ndim == 2 else image.shape[2]
        if image.dtype != np.uint8 or samples != s.channels or image.shape[0] * image.shape[1] != x * y * z:
            raise ValueError(f"a JPEG of shape {image.shape} {image.dtype} for a chunk of {shape} with "
                             f"{s.channels} channels")
        return np.ascontiguousarray(np.moveaxis(image.reshape(z, y, x, samples), 3, 0))
    if s.encoding == "jxl":         # one image, as jpeg is: its rows end to end are [x, y, z] in Fortran order
        image = np.asarray(imagecodecs.jpegxl_decode(data))
        if image.dtype != s.dtype or image.size != x * y * z * s.channels:
            raise ValueError(f"a JPEG XL image of shape {image.shape} {image.dtype} for a chunk of {shape} with "
                             f"{s.channels} channels of {s.dtype}")
        return np.ascontiguousarray(np.moveaxis(image.reshape(z, y, x, s.channels), 3, 0))
    if len(data) % 4:
        raise ValueError("its length is not a whole number of 32-bit words")
    words = np.frombuffer(data, "<u4")
    starts = [int(w) for w in words[:s.channels]] + [len(words)]       # each channel's data, in words
    out = np.empty((s.channels, z, y, x), s.dtype)
    for c in range(s.channels):
        out[c] = _segmentation(words[starts[c]:starts[c + 1]], shape, s.block, s.dtype)
    return out


def _segmentation(words: np.ndarray, shape: list[int], block: tuple[int, ...], dtype: np.dtype) -> np.ndarray:
    """One channel of a compressed_segmentation chunk as (z, y, x). `words` is the channel's data: a two-word
    header per block (table offset in the low 24 bits and bits per voxel in the high 8; offset of the packed
    values), then the tables of ids and the packed table indexes they point to, offsets in words from its start."""
    bx, by, bz = block
    gx, gy, gz = (-(-n // b) for n, b in zip(shape, block))
    blocks, voxels = gx * gy * gz, bx * by * bz
    head = words[:2 * blocks].reshape(blocks, 2)
    table = (head[:, 0] & 0xFFFFFF).astype(np.int64)
    bits = (head[:, 0] >> 24).astype(np.int64)
    values = head[:, 1].astype(np.int64)
    index = np.zeros((blocks, voxels), np.int64)        # each voxel's place in its block's table; 0 bits: all the first
    for b in np.unique(bits).tolist():
        if b == 0:
            continue
        if b not in (1, 2, 4, 8, 16, 32):
            raise ValueError(f"a block with {b} bits per voxel")
        which = np.flatnonzero(bits == b)
        per = 32 // b                                   # indexes in a word, from its lowest bits
        packed = words[values[which, None] + np.arange(-(-voxels // per))]
        fields = (packed[:, :, None] >> (np.arange(per, dtype=np.uint32) * np.uint32(b))) & np.uint32((1 << b) - 1)
        index[which] = fields.reshape(len(which), -1)[:, :voxels]
    at = table[:, None] + index * (dtype.itemsize // 4)
    ids = words[at].astype(dtype)
    if dtype.itemsize == 8:
        ids |= words[at + 1].astype(dtype) << np.uint64(32)
    # blocks and the voxels of a block both run x fastest, then y, then z; edge blocks are stored whole
    full = ids.reshape(gz, gy, gx, bz, by, bx).transpose(0, 3, 1, 4, 2, 5).reshape(gz * bz, gy * by, gx * bx)
    return full[:shape[2], :shape[1], :shape[0]]


def _root(url: str) -> str:
    """The layer's root url without a trailing slash, from the root, its `info` url or a `precomputed://` form."""
    url = url.removeprefix("precomputed://").rstrip("/")
    return url[:-len("/info")] if url.endswith("/info") else url


def _body(io: IO, url: str) -> bytes | None:
    """The whole object, or None when the server says 404 (a chunk that was never written)."""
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
    if data[:2] == GZIP:
        data = zlib.decompress(data, 31)
    elif data.lstrip()[:1] != b"{":     # stored brotli-coded (no magic): JSON as it stands starts an object
        try:
            data = bytes(imagecodecs.brotli_decode(data))
        except Exception as e:
            raise ValueError(f"{url} (starting {data[:8].hex()}) is neither JSON as it stands, nor gzip, nor "
                             f"brotli ({type(e).__name__})") from e
    doc = json.loads(data)
    if not isinstance(doc, dict):
        raise ValueError(f"{url} is not a JSON object")
    return doc


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"precomputed-http-jxl-crackle-i1450 reads one layer, got {len(src.urls)} urls")
    scale = _Scale(io, src.urls[0], scale=src.params.get("scale"))
    grid = src.params.get("grid")
    if grid is None:
        return _Precomputed(io, scale, None)
    if not isinstance(grid, str):
        raise ValueError(f"params.grid must be the url of a precomputed layer (its root or its info), got {grid!r}")
    return _Precomputed(io, scale, _Scale(io, grid, resolution=scale.resolution,
                                          asked_by=f"{scale.root} scale {scale.key!r}"))
