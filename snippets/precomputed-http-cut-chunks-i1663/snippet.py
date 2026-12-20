"""One scale of a Neuroglancer precomputed volume (image or segmentation) at a plain HTTP(S) URL, which may hold
chunk objects that were cut short when they were written.

It is `precomputed-http-layer` with two things added. The rest is that reader, unchanged: the URL is the layer's
root or its `info`; one scale is opened, the first or the one `params.scale` names by index or by key; chunks are
read from `neuroglancer_uint64_sharded_v1` shard files by range or as one object per chunk; encodings `raw`,
`jpeg` and `compressed_segmentation`; a chunk object stored brotli- or gzip-coded is told from a plain one by its
bytes; a chunk the store does not hold (404) reads as 0; `params.grid` presents the scale on another layer's voxel
grid; the coarser scales on the same grid are offered (`scales`, SPEC §2) and the chunks under a box are fetched
together (`io.read_many`).

Added:

- `params.unreadable_chunks`. A chunk object that is present and does not decode is first established for what it
  is: a gzip body is inflated by a decompressor that keeps what it has when the stream ends early, and the
  inflated length and whether the stream ends properly are reported. By default (`raise`) that report is the
  error. With `zero` the object is read as far as it holds and the rest reads as 0, the object named on stderr:
  a whole stream of another encoding (the bytes of a raw chunk in a compressed_segmentation scale) is decoded as
  that; of a gzip stream that ends early, the compressed_segmentation blocks (or the raw voxels) that the
  inflated part holds whole are decoded and the others read as 0; anything else reads as 0 whole. No id is ever
  made up: a block is decoded only when every word it refers to is in the part that inflated.
- `params.grid_index`, as `precomputed-http-placed-i647` has it: the index (z, y, x) on the grid at which the
  array's voxel 0 sits, in place of the difference of the two `voxel_offset`s.
"""
import json
import logging
import zlib

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "precomputed-http-cut-chunks-i1663"
LOG = logging.getLogger(NAME)           # with no handler set up, a warning goes to stderr as it is
UNREADABLE = ("raise", "zero")          # params.unreadable_chunks
PIECE = 1 << 12                         # a gzip body is inflated this many stored bytes at a time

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
    def __init__(self, io: IO, scale: _Scale, grid: _Scale | None, index: tuple[int, ...] | None = None,
                 zero: bool = False):
        self._io, self._s = io, scale
        self._zero = zero                   # params.unreadable_chunks 'zero'
        self.unreadable: dict[str, str] = {}        # each object read as 0, whole or in part: url -> what it is
        self.axes = "zyx" if scale.channels == 1 else "czyx"
        self.dtype = scale.dtype
        self.access = "chunk"
        self.voxel_size_nm = dict(zip("zyx", scale.resolution[::-1])) if min(scale.resolution) > 0 else None
        placed = grid or scale
        # index of this scale's voxel 0 on the presented grid, and that grid's extent, both z y x
        self._shift = _placement(scale, placed, index) if grid is not None else (0, 0, 0)
        self._extent = placed.size[::-1]
        self.shape: tuple[int, ...] = self._extent if scale.channels == 1 else (scale.channels, *self._extent)
        # decoded chunks (c, z, y, x), oldest first; ids in the narrowest unsigned type that holds them
        self._chunks: dict[tuple[int, ...], np.ndarray] = {}
        self._absent: set[tuple[int, ...]] = set()                # chunks the store does not hold
        self._shards: dict[str, np.ndarray | None] = {}           # shard file -> its index, None when not there
        self._minishards: dict[tuple[str, int], dict[int, tuple[int, int]]] = {}   # chunk id -> (offset, length)
        self.scales = _offered(io, scale, placed, index)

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
            out[tuple(dst)] = data[tuple(src)]
        return out

    def _chunk(self, cidx: tuple[int, ...], stored: dict[tuple[int, ...], tuple[str, bytes | None]]) -> np.ndarray | None:
        """The decoded chunk at grid index `cidx` (z, y, x) as (c, z, y, x), clipped to the scale's extent as the
        format stores it; None when the store does not hold it. `stored` holds the bytes fetched for the box; a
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
        try:
            payload = data
            if s.sharding is None:
                payload = _uncoded(data, s, shape)      # a body stored content-coded is handed on as stored
                if _raw_instead(payload, s, shape):
                    raise ValueError(f"its {len(payload)} bytes are those of a raw chunk and are not laid out as "
                                     "a compressed_segmentation one")
            chunk = _narrow(_decode(payload, s, shape))
        except MemoryError:         # the job's limit, not the object: never a reason to read 0
            raise
        except Exception as e:
            url = f"{s.root}/{s.key}/{name}"
            failed = (f"chunk {list(cidx[::-1])} (x, y, z) of {len(data)} bytes does not decode as {s.encoding}: "
                      f"{type(e).__name__}: {e}")
            if s.sharding is not None:      # a range of a shard file, coded as `sharding` says: not an object
                raise ValueError(f"{url}: {failed}") from e
            found, what, held, lost = _recovered(data, s, shape)
            reading = f"{lost} of {int(np.prod(shape)) * s.channels} voxels as 0"
            if not self._zero:      # what the object is comes first: a report may keep only an error's start
                raise ValueError(f"{url}: {what}; unreadable_chunks 'zero' reads {reading} ({held}). The object is "
                                 f"there, and its {failed}. params.unreadable_chunks 'raise', the default, is "
                                 "this error; 'zero' reads what the object holds whole and 0 for the rest of "
                                 "its chunk, and names it on stderr. Give the object as the reason in the "
                                 "binding") from e
            if url not in self.unreadable:      # said once, however often the chunk is decoded again
                self.unreadable[url] = f"{what}; {held}; {reading}"
                LOG.warning("%s: %s: %s; %s; read with %s (params.unreadable_chunks 'zero')", NAME, url, what, held, reading)
            if found is None:
                self._absent.add(cidx)
                return None
            chunk = _narrow(found)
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


def _offered(io: IO, opened: _Scale, placed: _Scale, index: tuple[int, ...] | None = None) -> list[dict]:
    """The coarser scales of the layer that the harness may read in place of `opened` (SPEC §2), each as its
    whole-number factors per axis and the `scale` param that opens it. `placed` is the scale whose grid the array
    is presented on: `opened` itself, or the grid layer's scale of its resolution.

    A scale is offered only where the format says that its voxel i covers the presented array's voxels i·f to
    (i+1)·f: its resolution is a whole multiple of the opened one's, the same along x and y; the grid it is
    presented on (its own, or the grid layer's scale of its resolution, which must exist) starts where the
    presented one does (`voxel_offset` times the factor is the presented grid's `voxel_offset`, on every axis)
    and has the presented size over the factor, rounded up; the same holds of the scale's own grid against the
    opened scale's; and this snippet reads it. Any other is left out. With `index` (params.grid_index, z y x) a
    scale is offered only where the index is a whole number of its voxels along every axis, and it is opened at
    that index over its factor."""
    offered = []
    for number, listed in enumerate(opened.listed):
        try:
            resolution = tuple(float(r) for r in listed["resolution"])
            factors = [r / o for r, o in zip(resolution, opened.resolution)]       # x y z
            if number == opened.index or any(f < 1 or f != int(f) for f in factors) or max(factors) == 1 \
                    or factors[0] != factors[1]:
                continue
            factors = [int(f) for f in factors]
            scale = _Scale(io, opened.root, scale=number)       # raises for one this snippet does not read
            grid = scale if placed is opened else _Scale(io, placed.root, resolution=resolution)
        except Exception:
            continue
        if all(o * f == p and n == -(-m // f)
               for coarse, fine in ((grid, placed), (scale, opened))
               for o, n, f, p, m in zip(coarse.offset, coarse.size, factors, fine.offset, fine.size)):
            x, y, z = factors
            params: dict = {"scale": number}
            if index is not None:
                if any(i % f for i, f in zip(index, (z, y, x))):
                    continue
                params["grid_index"] = [i // f for i, f in zip(index, (z, y, x))]
            offered.append({"factors": {axis: f for axis, f in (("z", z), ("y", y), ("x", x)) if f > 1},
                            "params": params})
    return offered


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


def _raw_instead(data: bytes, s: _Scale, shape: list[int]) -> bool:
    """Whether `data`, the bytes of a chunk object of a compressed_segmentation scale without their content
    coding, are a raw chunk of `shape` (x, y, z) instead: they have exactly a raw chunk's length and are not laid
    out as an encoder writes a compressed_segmentation chunk (the first channel's data straight after the channel
    offsets, every block's table after the block headers and inside its channel's data).

    The decoder alone does not tell: ids below 2^24 read as block headers of 0 bits per voxel whose table offset
    is the id, so the ids of a raw chunk decode, without an error, as other ids. A compressed_segmentation chunk
    of exactly the raw length is possible (a chunk of many ids is longer than raw), and one laid out as above is
    read as what the scale says."""
    if s.encoding != "compressed_segmentation" or len(data) != int(np.prod(shape)) * s.channels * s.dtype.itemsize:
        return False
    words = np.frombuffer(data, "<u4")
    blocks = _blocks(shape, s.block)
    starts = words[:s.channels].tolist() + [len(words)]
    if starts[0] != s.channels or any(b - a < 2 * blocks for a, b in zip(starts, starts[1:])):
        return True
    for start, end in zip(starts, starts[1:]):
        head = words[start:start + 2 * blocks:2]
        table = head & 0xFFFFFF
        if not np.isin(head >> 24, BITS).all() or table.min() < 2 * blocks or table.max() >= end - start:
            return True
    return False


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
    if len(data) % 4:
        raise ValueError("its length is not a whole number of 32-bit words")
    words = np.frombuffer(data, "<u4")
    starts = [int(w) for w in words[:s.channels]] + [len(words)]       # each channel's data, in words
    out = np.empty((s.channels, z, y, x), s.dtype)
    for c in range(s.channels):
        out[c] = _segmentation(words[starts[c]:starts[c + 1]], shape, s.block, s.dtype)
    return out


def _segmentation(words: np.ndarray, shape: list[int], block: tuple[int, ...], dtype: np.dtype,
                  cut: list[int] | None = None) -> np.ndarray:
    """One channel of a compressed_segmentation chunk as (z, y, x). `words` is the channel's data: a two-word
    header per block (table offset in the low 24 bits and bits per voxel in the high 8; offset of the packed
    values), then the tables of ids and the packed table indexes they point to, offsets in words from its start.

    With `cut` (a list, filled here) `words` is the start of a channel's data whose end is missing. A block is
    then decoded only when it is whole in `words`: its header, every word of its packed values and every table
    entry its voxels point to. The voxels of any other block are 0, and `cut` gets the number of blocks that
    are whole and the number of the chunk's voxels that are not in one."""
    bx, by, bz = block
    gx, gy, gz = (-(-n // b) for n, b in zip(shape, block))
    blocks, voxels = gx * gy * gz, bx * by * bz
    if cut is not None:
        return _segmentation_cut(words, shape, block, dtype, cut)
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


def _segmentation_cut(words: np.ndarray, shape: list[int], block: tuple[int, ...], dtype: np.dtype,
                      cut: list[int]) -> np.ndarray:
    """`_segmentation` of a channel's data whose end is missing: the blocks that are whole in `words`, 0 elsewhere."""
    bx, by, bz = block
    gx, gy, gz = (-(-n // b) for n, b in zip(shape, block))
    blocks, voxels, n = gx * gy * gz, bx * by * bz, len(words)
    held = min(blocks, n // 2)                          # block headers that are there
    head = np.zeros((blocks, 2), words.dtype)
    head[:held] = words[:2 * held].reshape(held, 2)
    whole = np.arange(blocks) < held
    table = (head[:, 0] & 0xFFFFFF).astype(np.int64)
    bits = (head[:, 0] >> 24).astype(np.int64)
    values = head[:, 1].astype(np.int64)
    if not np.isin(bits, BITS).all():
        raise ValueError(f"a block header with {sorted(set(bits.tolist()) - set(BITS))} bits per voxel: not the "
                         "start of a compressed_segmentation chunk")
    index = np.zeros((blocks, voxels), np.int64)
    for b in np.unique(bits[whole]).tolist():
        if b == 0:
            continue
        per = 32 // b
        count = -(-voxels // per)                       # words of packed values a block of b bits has
        which = np.flatnonzero((bits == b) & whole)
        inside = values[which] + count <= n
        whole[which[~inside]] = False
        which = which[inside]
        if not len(which):
            continue
        packed = words[values[which, None] + np.arange(count)]
        fields = (packed[:, :, None] >> (np.arange(per, dtype=np.uint32) * np.uint32(b))) & np.uint32((1 << b) - 1)
        index[which] = fields.reshape(len(which), -1)[:, :voxels]
    wide = dtype.itemsize // 4
    at = table[:, None] + index * wide
    whole &= at.max(axis=1) + wide <= n                # the highest table entry a block's voxels point to
    at[~whole] = 0
    ids = np.zeros((blocks, voxels), dtype)
    if whole.any():
        ids[whole] = words[at[whole]]
        if wide == 2:
            ids[whole] |= words[at[whole] + 1].astype(dtype) << np.uint64(32)

    def chunk(of_blocks: np.ndarray) -> np.ndarray:    # blocks and their voxels both run x fastest, then y, then z
        full = of_blocks.reshape(gz, gy, gx, bz, by, bx).transpose(0, 3, 1, 4, 2, 5).reshape(gz * bz, gy * by, gx * bx)
        return full[:shape[2], :shape[1], :shape[0]]

    cut[:] = [int(whole.sum()), int(chunk(np.broadcast_to(~whole[:, None], (blocks, voxels))).sum())]
    return chunk(ids)


def _inflated(body: bytes) -> tuple[bytes, str, str]:
    """What a stored object's bytes hold once their content coding is taken off: (the bytes, their state, what
    the object is, in a few words). The state is `whole` (a stream that ends as its coding says, or bytes that
    carry no coding), `cut` (a gzip stream that ends early: the bytes are the start of what it held, as far as
    the stored part gives them) or `damaged` (a gzip stream that fails before its end: nothing of it is trusted).

    A gzip body is inflated piece by piece by a decompressor that keeps what it has, so a stream that ends early
    still gives its start; zlib checks the CRC and the length of a stream that ends. Brotli has no magic number
    and its decoder gives nothing of a stream that does not end, so a body that is not gzip is a whole brotli
    stream or is taken as it stands."""
    if body[:2] == GZIP:
        stream, parts, fed = zlib.decompressobj(31), [], 0
        try:
            while fed < len(body) and not stream.eof:
                parts.append(stream.decompress(body[fed:fed + PIECE]))
                fed += PIECE
            parts.append(stream.flush())
        except zlib.error as e:
            return b"", "damaged", (f"gzip stream fails, damaged and not cut ({len(body)} bytes, "
                                    f"{sum(len(p) for p in parts)} or more inflated, then: {e})")
        data = b"".join(parts)
        if stream.eof:      # CRC and length hold
            after = len(stream.unused_data) + max(len(body) - fed, 0)
            return data, "whole", (f"whole gzip stream ({len(body) - after} bytes inflate to {len(data)}"
                                   + (f", {after} more bytes after its end)" if after else ")"))
        return data, "cut", f"gzip stream ends early ({len(body)} bytes inflate to {len(data)}, no end)"
    try:
        data = bytes(imagecodecs.brotli_decode(body))
        return data, "whole", f"whole brotli stream ({len(body)} bytes decode to {len(data)})"
    except Exception:
        return body, "whole", f"{len(body)} bytes, not gzip (they start {body[:8].hex()}) and not a whole brotli stream"


def _recovered(body: bytes, s: _Scale, shape: list[int]) -> tuple[np.ndarray | None, str, str, int]:
    """What can be read of a chunk object that is there and does not decode as the scale's encoding: (the chunk
    as (c, z, y, x), or None where nothing of it can be read; what the object is; what it holds of the chunk;
    how many of the chunk's voxels are 0 for want of their data). `shape` is the chunk's x, y, z.

    Nothing is made up. A whole stream is decoded as what it is: the scale's encoding, or, where it has exactly
    the bytes of a raw chunk of this shape and type in a scale of another encoding, raw. Of a gzip stream that
    ends early, the inflated part is the start of the chunk's bytes: of a raw chunk the voxels it holds, of a
    compressed_segmentation chunk the blocks that are whole in it (`_segmentation`). A JPEG that ends early, a
    stream that fails and bytes that are no chunk give nothing."""
    x, y, z = shape
    voxels = x * y * z * s.channels
    plain = voxels * s.dtype.itemsize
    kind = f"{s.dtype} chunk of {shape} (x, y, z)" + (f" and {s.channels} channels" if s.channels > 1 else "")
    data, state, what = _inflated(body)
    if state == "whole":
        try:
            if _is_chunk(data, s, shape) and not _raw_instead(data, s, shape):
                return _decode(data, s, shape), what, f"a {s.encoding} {kind}", 0
            if len(data) == plain:
                chunk = np.frombuffer(data, s.dtype.newbyteorder("<")).reshape(s.channels, z, y, x)
                return chunk.astype(s.dtype, copy=False), what, (f"exactly a raw {kind} in a scale whose encoding "
                                                                 f"is {s.encoding}, read as raw"), 0
        except MemoryError:
            raise
        except Exception as e:
            return None, what, f"laid out as a {s.encoding} {kind}, which does not decode ({type(e).__name__}: {e})", voxels
        return None, what, f"neither a {s.encoding} {kind} nor the {plain} bytes of a raw one", voxels
    if state == "cut" and s.encoding == "raw":
        if len(data) > plain:
            return None, what, f"more than the {plain} bytes of a raw {kind}, so not the start of one", voxels
        held = len(data) // s.dtype.itemsize        # [x, y, z, c] in Fortran order: the first voxels of the chunk
        flat = np.zeros(voxels, s.dtype)
        flat[:held] = np.frombuffer(data[:held * s.dtype.itemsize], s.dtype.newbyteorder("<"))
        return flat.reshape(s.channels, z, y, x), what, (f"the first {held} voxels (x fastest, then y, then z) of "
                                                         f"the raw {kind} are in the inflated part"), voxels - held
    if state == "cut" and s.encoding == "compressed_segmentation":
        words = np.frombuffer(data[:len(data) // 4 * 4], "<u4")
        blocks = _blocks(shape, s.block)
        out = np.zeros((s.channels, z, y, x), s.dtype)
        whole, lost = 0, 0
        try:
            if len(words) < s.channels:
                raise ValueError(f"{len(words)} words, fewer than the {s.channels} channel offsets a chunk starts with")
            starts = [int(w) for w in words[:s.channels]]
            if starts[0] != s.channels or any(b < a for a, b in zip(starts, starts[1:])):
                raise ValueError(f"channel offsets {starts}, where the first channel's data follows the "
                                 f"{s.channels} offset words: not the start of a compressed_segmentation chunk")
            for c, (start, end) in enumerate(zip(starts, starts[1:] + [len(words)])):
                cut: list[int] = []
                out[c] = _segmentation(words[min(start, len(words)):min(end, len(words))], shape, s.block, s.dtype, cut)
                whole, lost = whole + cut[0], lost + cut[1]
        except MemoryError:
            raise
        except Exception as e:
            return None, what, f"the inflated part is not the start of a compressed_segmentation {kind} ({type(e).__name__}: {e})", voxels
        return out, what, (f"{whole} of the {blocks * s.channels} blocks of {list(s.block)} voxels of the "
                           f"compressed_segmentation {kind} are whole in the inflated part"), lost
    if state == "cut":
        return None, what, f"a {s.encoding} chunk that ends early is not read in part", voxels
    return None, what, "nothing of it is read", voxels


def _placement(scale: _Scale, grid: _Scale, index: tuple[int, ...] | None) -> tuple[int, ...]:
    """The index (z, y, x) on `grid` of `scale`'s voxel 0: `index` (params.grid_index) when it is given, else the
    difference of the two voxel_offsets. A placement that leaves no voxel of the array on the grid raises: every
    read of it would be 0, which says nothing about where the array belongs."""
    by_offset = tuple(o - g for o, g in zip(scale.offset[::-1], grid.offset[::-1]))
    size, onto = scale.size[::-1], grid.size[::-1]
    shift = by_offset if index is None else index
    if any(d + n <= 0 or d >= g for d, n, g in zip(shift, size, onto)):
        what = "The voxel_offsets of the two layers place" if index is None else f"params.grid_index {list(index)} places"
        raise ValueError(f"{what} the array wholly outside the grid, where every read of it is 0: the two layers "
                         "are not in one frame, or they do not overlap. Where the layer's own documents or an "
                         "overlay of the two say which grid voxel the array's voxel 0 lies on, give it as "
                         f"params.grid_index [z, y, x]. {_extents(scale, grid)}")
    return shift


def _extents(scale: _Scale, grid: _Scale) -> str:
    """Where an array and its grid lie, for an error about params.grid_index: sizes and offsets as z, y, x."""
    by_offset = [o - g for o, g in zip(scale.offset[::-1], grid.offset[::-1])]
    size, onto = scale.size[::-1], grid.size[::-1]
    return (f"The array is scale {scale.key!r} of {scale.root}: size {list(size)} at voxel_offset "
            f"{list(scale.offset[::-1])} (z, y, x); the grid is scale {grid.key!r} of {grid.root}: size {list(onto)} "
            f"at voxel_offset {list(grid.offset[::-1])} (z, y, x). Their voxel_offsets alone put the array's voxel 0 "
            f"at grid index {by_offset}. Some of the array lies on the grid for a z from {1 - size[0]} to "
            f"{onto[0] - 1}, a y from {1 - size[1]} to {onto[1] - 1} and an x from {1 - size[2]} to {onto[2] - 1}")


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
        raise ValueError(f"{NAME} reads one layer, got {len(src.urls)} urls")
    unreadable = src.params.get("unreadable_chunks", "raise")
    if not isinstance(unreadable, str) or unreadable not in UNREADABLE:
        raise ValueError(f"params.unreadable_chunks {unreadable!r} is not one of {list(UNREADABLE)}: 'raise' (the "
                         "default) makes a chunk object that is there and does not decode an error that says what "
                         "the object is; 'zero' reads what such an object holds whole and 0 for the rest, and "
                         "names it on stderr")
    zero = unreadable == "zero"
    scale = _Scale(io, src.urls[0], scale=src.params.get("scale"))
    grid, index = src.params.get("grid"), src.params.get("grid_index")
    if grid is None:
        if index is not None:
            raise ValueError(f"params.grid_index {index!r} is an index on the layer params.grid names, and "
                             "params.grid is not set: set grid to the url of the layer to place this array on "
                             f"(normally the raw a label pairs with). The array is scale {scale.key!r} of "
                             f"{scale.root}: size {list(scale.size[::-1])} at voxel_offset "
                             f"{list(scale.offset[::-1])} (z, y, x)")
        return _Precomputed(io, scale, None, zero=zero)
    if not isinstance(grid, str):
        raise ValueError(f"params.grid must be the url of a precomputed layer (its root or its info), got {grid!r}")
    onto = _Scale(io, grid, resolution=scale.resolution, asked_by=f"{scale.root} scale {scale.key!r}")
    if index is not None:
        if not isinstance(index, (list, tuple)) or len(index) != 3 or \
                not all(isinstance(v, int) and not isinstance(v, bool) for v in index):
            raise ValueError(f"params.grid_index {index!r} is not three integers [z, y, x], the index on the grid "
                             "at which the array's voxel 0 sits (negative where the array starts before the "
                             f"grid). {_extents(scale, onto)}")
        index = tuple(index)
    return _Precomputed(io, scale, onto, index, zero)
