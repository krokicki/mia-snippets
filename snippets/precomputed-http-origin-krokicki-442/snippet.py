"""One scale of a Neuroglancer precomputed volume (image or segmentation) at a plain HTTP(S) URL.

The URL is the layer's root or its `info` object. `info` gives the scales (x, y, z in the file; the array is
presented z, y, x), and one of them is opened: the first, or `params.scale`. Chunks are read where the scale keeps
them: in `neuroglancer_uint64_sharded_v1` shard files, by range (the shard index, one minishard index and the
chunk's bytes, found through the chunk's compressed Morton code), or as one object per chunk. Encodings `raw`,
`jpeg` and `compressed_segmentation` are decoded. A chunk object the store keeps content-coded, brotli or gzip
(`Content-Encoding: br` / `gzip`, which `io` hands on as stored and does not name), is told from a plain one by
its bytes and decoded first. A chunk the store does not hold reads as 0. With `params.grid` the scale is presented
on another layer's voxel grid, at the index the two `voxel_offset`s put it: a segmentation that covers a sub-box
of its image then has the image's shape. Where a layer's `voxel_offset` is not its registration to the grid layer,
`params.origin` states the index of its voxel 0 on the grid instead, and `params.flip_z` reverses its z first.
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
ENCODINGS = ("raw", "jpeg", "compressed_segmentation")
GZIP = b"\x1f\x8b"
JPEG = b"\xff\xd8"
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
        raise ValueError(f"params.scale {scale!r} is not a scale of {self.root}: give the index of one of {offered}")


class _Precomputed:
    def __init__(self, io: IO, scale: _Scale, grid: _Scale | None, origin: tuple[int | None, ...] | None = None,
                 flip_z: bool = False):
        self._io, self._s, self._flip_z = io, scale, flip_z
        self.axes = "zyx" if scale.channels == 1 else "czyx"
        self.dtype = scale.dtype
        self.access = "chunk"
        self.voxel_size_nm = dict(zip("zyx", scale.resolution[::-1])) if min(scale.resolution) > 0 else None
        placed = grid or scale
        # index of this scale's voxel 0 on the presented grid, and that grid's extent, both z y x. With flip_z
        # "this scale" is the stored one reversed in z: its plane k is the stored plane size z - 1 - k.
        self._shift = tuple(o - g for o, g in zip(scale.offset[::-1], placed.offset[::-1]))
        if origin is not None:      # stated by the binding; an axis left null stays where voxel_offset puts it
            self._shift = tuple(sh if o is None else o for o, sh in zip(origin, self._shift))
        self._extent = placed.size[::-1]
        self.shape: tuple[int, ...] = self._extent if scale.channels == 1 else (scale.channels, *self._extent)
        # decoded chunks (c, z, y, x), oldest first; ids in the narrowest unsigned type that holds them
        self._chunks: dict[tuple[int, ...], np.ndarray] = {}
        self._absent: set[tuple[int, ...]] = set()                # chunks the store does not hold
        self._shards: dict[str, np.ndarray | None] = {}           # shard file -> its index, None when not there
        self._minishards: dict[tuple[str, int], dict[int, tuple[int, int]]] = {}   # chunk id -> (offset, length)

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
        size = s.size[::-1]
        # the same box in the scale's own index, clipped to its extent
        a_lo = [max(l - sh, 0) for l, sh in zip(lo, self._shift)]
        a_hi = [min(h - sh, n) for h, sh, n in zip(hi, self._shift, size)]
        if any(h <= l for l, h in zip(a_lo, a_hi)):
            return out
        part = out[(slice(None), *[slice(l + sh - o, h + sh - o)
                                   for l, h, sh, o in zip(a_lo, a_hi, self._shift, lo)])]
        if self._flip_z:        # planes [l, h) of the reversed scale are the stored planes [n - h, n - l), backwards
            a_lo[0], a_hi[0] = size[0] - a_hi[0], size[0] - a_lo[0]
            part = part[:, ::-1]
        self._stored(a_lo, a_hi, c_lo, c_hi, part)
        return out

    def _stored(self, a_lo: list[int], a_hi: list[int], c_lo: int, c_hi: int, out: np.ndarray) -> None:
        """Channels [c_lo, c_hi) of voxels [a_lo, a_hi) (z, y, x) of the stored scale, a box inside its extent,
        written into `out`, which has that shape and is 0; a chunk the store does not hold leaves it 0."""
        chunk = self._s.chunk[::-1]
        spans = [range(l // c, (h - 1) // c + 1) for l, h, c in zip(a_lo, a_hi, chunk)]
        for idx in np.ndindex(*[len(sp) for sp in spans]):
            cidx = tuple(sp[i] for sp, i in zip(spans, idx))      # z y x
            data = self._chunk(cidx)
            if data is None:
                continue
            src, dst = [slice(c_lo, c_hi)], [slice(None)]
            for k, c, l, h in zip(cidx, chunk, a_lo, a_hi):
                start, stop = max(l, k * c), min(h, (k + 1) * c)        # in the stored scale's index
                src.append(slice(start - k * c, stop - k * c))
                dst.append(slice(start - l, stop - l))
            out[tuple(dst)] = data[tuple(src)]

    def _chunk(self, cidx: tuple[int, ...]) -> np.ndarray | None:
        """The decoded chunk at grid index `cidx` (z, y, x) as (c, z, y, x), clipped to the scale's extent as the
        format stores it; None when the store does not hold it."""
        if cidx in self._absent:
            return None
        if cidx in self._chunks:
            self._chunks[cidx] = self._chunks.pop(cidx)     # most recently used last
            return self._chunks[cidx]
        s = self._s
        begin = [k * c for k, c in zip(cidx[::-1], s.chunk)]                     # x y z, in the scale's index
        shape = [min(c, n - b) for c, n, b in zip(s.chunk, s.size, begin)]       # x y z
        if s.sharding is not None:
            name, data = self._from_shard(cidx[::-1])
        else:
            name = "_".join(f"{b + o}-{b + n + o}" for b, n, o in zip(begin, shape, s.offset))
            data = _body(self._io, f"{s.root}/{s.key}/{name}")
        if data is None:
            self._absent.add(cidx)
            return None
        stored = len(data)
        try:
            if s.sharding is None:
                data = _uncoded(data, s, shape)     # a body stored content-coded is handed on as stored
            chunk = _narrow(_decode(data, s, shape))
        except Exception as e:
            raise ValueError(f"{s.root}/{s.key}/{name}: chunk {list(cidx[::-1])} (x, y, z) of {stored} bytes "
                             f"does not decode as {s.encoding}: {type(e).__name__}: {e}") from e
        self._chunks[cidx] = chunk
        while len(self._chunks) > 1 and sum(c.nbytes for c in self._chunks.values()) > CACHE_BYTES:
            del self._chunks[next(iter(self._chunks))]
        return chunk

    def _from_shard(self, xyz: tuple[int, ...]) -> tuple[str, bytes | None]:
        """(shard file name, the chunk's bytes as its encoding wrote them or None when the shard has no such chunk)."""
        s = self._s
        code = _morton(xyz, s.grid)         # the chunk id; hash identity leaves it as it is
        shifted = code >> s.preshift
        minishard = shifted & ((1 << s.minishard_bits) - 1)
        shard = (shifted >> s.minishard_bits) & ((1 << s.shard_bits) - 1)
        name = f"{shard:0{-(-s.shard_bits // 4)}x}.shard"
        url = f"{s.root}/{s.key}/{name}"
        base = 16 << s.minishard_bits       # the shard index: a [start, end) pair per minishard, counted from its end
        if name not in self._shards:
            _trim(self._shards)
            head = self._range(url, 0, base)
            self._shards[name] = None if head is None else np.frombuffer(head, "<u8").reshape(-1, 2)
        index = self._shards[name]
        if index is None:
            return name, None
        if (name, minishard) not in self._minishards:
            _trim(self._minishards)
            start, end = (int(v) for v in index[minishard])
            entries: dict[int, tuple[int, int]] = {}
            if end > start:
                body = self._range(url, base + start, base + end)
                if s.sharding.get("minishard_index_encoding", "raw") == "gzip":
                    body = zlib.decompress(body, 31)
                table = np.frombuffer(body, "<u8").reshape(3, -1)      # ids, offsets, lengths; the first two as deltas
                ids, lengths = np.cumsum(table[0]), table[2]
                # an offset counts from the end of the chunk before it, the first from the end of the shard index
                before = np.zeros_like(lengths)
                before[1:] = np.cumsum(lengths)[:-1]
                offsets = np.cumsum(table[1]) + before
                entries = {int(i): (int(o), int(n)) for i, o, n in zip(ids, offsets, lengths)}
            self._minishards[name, minishard] = entries
        found = self._minishards[name, minishard].get(code)
        if found is None:
            return name, None
        data = self._range(url, base + found[0], base + found[0] + found[1])
        if s.sharding.get("data_encoding", "raw") == "gzip":
            data = zlib.decompress(data, 31)
        return name, data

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
            data = fh.read(end - start)
        if len(data) != end - start:
            raise ValueError(f"{url}: bytes {start}-{end} asked for, {len(data)} read: the file is shorter than "
                             "its shard index says")
        return data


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
        return zlib.decompress(data, 31)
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


def _origin(origin: object, flip_z: bool, scale: _Scale, grid: _Scale | None) -> tuple[int | None, ...]:
    """`params.origin` as (z, y, x), each an index on the grid or None; an origin that is not one, or that leaves
    the layer wholly outside the grid, raises with the two layers' extents and the origin voxel_offset gives."""
    size = scale.size[::-1]
    layer = (f"{scale.root} scale {scale.key!r} has size {list(size)} and voxel_offset {list(scale.offset[::-1])}"
             f"{', its z reversed by flip_z' if flip_z else ''}")
    if grid is None:
        raise ValueError(f"params.origin {origin!r} needs params.grid: it is the index (z, y, x) of this layer's "
                         "voxel 0 on the grid layer's scale of the same resolution, and without a grid the array "
                         f"is the layer's own extent. {layer} (z, y, x)")
    extent, by_offset = grid.size[::-1], [o - g for o, g in zip(scale.offset[::-1], grid.offset[::-1])]
    offered = (f"{layer}; the grid {grid.root} scale {grid.key!r} has size {list(extent)} and voxel_offset "
               f"{list(grid.offset[::-1])} (all z, y, x); without origin the voxel_offsets put the layer's voxel 0 "
               f"at {by_offset}, its voxels at " + ", ".join(
                   f"{a} {sh}..{sh + n - 1} of 0..{e - 1}" for a, sh, n, e in zip("zyx", by_offset, size, extent)))
    if not isinstance(origin, (list, tuple)) or len(origin) != 3 or not all(
            o is None or (isinstance(o, int) and not isinstance(o, bool)) for o in origin):
        raise ValueError(f"params.origin {origin!r} is not [z, y, x]: three whole numbers, the index on the grid "
                         "of this layer's voxel 0 (negative where the layer starts before the grid), or null for "
                         f"an axis to stay where voxel_offset puts it. {offered}")
    placed = [sh if o is None else o for o, sh in zip(origin, by_offset)]
    outside = [f"{a} {p}..{p + n - 1}" for a, p, n, e in zip("zyx", placed, size, extent) if p >= e or p + n <= 0]
    if outside:
        raise ValueError(f"params.origin {list(origin)} puts the layer's voxels at {', '.join(outside)}, wholly "
                         f"outside the grid: every voxel would read 0. {offered}")
    return tuple(origin)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"precomputed-http-origin-krokicki-442 reads one layer, got {len(src.urls)} urls")
    scale = _Scale(io, src.urls[0], scale=src.params.get("scale"))
    grid, origin, flip_z = src.params.get("grid"), src.params.get("origin"), src.params.get("flip_z", False)
    if not isinstance(flip_z, bool):
        raise ValueError(f"params.flip_z must be true or false, got {flip_z!r}: true presents the layer with its "
                         f"z reversed (plane k is the stored plane {scale.size[2] - 1} - k of {scale.root} scale "
                         f"{scale.key!r}, which has {scale.size[2]} planes)")
    if grid is not None and not isinstance(grid, str):
        raise ValueError(f"params.grid must be the url of a precomputed layer (its root or its info), got {grid!r}")
    on = None if grid is None else _Scale(io, grid, resolution=scale.resolution,
                                          asked_by=f"{scale.root} scale {scale.key!r}")
    if origin is not None:
        origin = _origin(origin, flip_z, scale, on)
    return _Precomputed(io, scale, on, origin, flip_z)
