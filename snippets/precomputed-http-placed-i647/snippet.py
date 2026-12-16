"""One scale of an unsharded Neuroglancer precomputed layer at a plain HTTP(S) URL, read chunk by chunk.

The URL is the layer's directory or its `info` object. Everything comes from `info`: the scale's `key`, `size`,
`voxel_offset`, `resolution`, `chunk_sizes` and `encoding`. Chunk objects are named
`<key>/<x0>-<x1>_<y0>-<y1>_<z0>-<z1>` in voxel coordinates (voxel_offset included, the last chunk clipped to the
volume), so no directory listing is needed; an object the server answers 404 for is a chunk that was never
written and reads as 0. Encodings: `raw` and `compressed_segmentation`. A body stored content-coded (brotli in
BossDB's bucket, gzip as CloudVolume writes by default) is decoded here, because `io` hands on the stored bytes.
With `params.grid` the array is presented on another layer's voxel grid: a label that covers part of its raw then
has the raw's shape. Its voxel 0 sits at the index the two `voxel_offset`s put it, or at `params.grid_index`
(z, y, x) where the two layers' `voxel_offset`s are not in one frame (BossDB's nguyen_thomas2022 cb2: seg at
voxel_offset z -1280 on an em that starts at z 0).
"""
import json
import zlib
from typing import Iterator

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "precomputed-http-placed-i647"
DTYPES = ("uint8", "int8", "uint16", "int16", "uint32", "int32", "uint64", "float32")
ENCODINGS = ("raw", "compressed_segmentation")
BITS = (0, 1, 2, 4, 8, 16, 32)      # bits per voxel a compressed_segmentation block may use
CACHE_BYTES = 128 << 20             # chunks kept per array (most recently used), as decoded from their objects


class _Scale:
    """One scale of a layer: its `info` entry, with the three spatial axes turned from x, y, z into z, y, x."""

    def __init__(self, io: IO, url: str, pick: object, resolution: tuple[float, ...] | None = None):
        self.root = _layer_url(url)
        info = _json(io, f"{self.root}/info")
        if info is None:
            raise FileNotFoundError(f"{self.root}/info not found (HTTP 404): the url must be a Neuroglancer "
                                    "precomputed layer's directory or its info object")
        if info.get("type") not in ("image", "segmentation") or not isinstance(info.get("scales"), list) \
                or not info["scales"]:
            raise ValueError(f"{self.root}/info is not an image or segmentation layer with scales: type "
                             f"{info.get('type')!r}, @type {info.get('@type')!r}")
        if info.get("data_type") not in DTYPES:
            raise ValueError(f"{self.root}/info: data_type {info.get('data_type')!r} is not one of {list(DTYPES)}")
        self.dtype = np.dtype(info["data_type"])
        self.channels = info.get("num_channels", 1)
        if not isinstance(self.channels, int) or self.channels < 1:
            raise ValueError(f"{self.root}/info: num_channels {self.channels!r}")
        scales = info["scales"]
        scale = _pick(self.root, scales, pick, resolution)
        self.key: str = scale["key"]
        self.encoding = scale.get("encoding")
        if self.encoding not in ENCODINGS:
            raise ValueError(f"{self.root} scale {self.key!r}: encoding {self.encoding!r} is not one of "
                             f"{list(ENCODINGS)}; the layer offers {_offers(scales)}")
        if scale.get("sharding") is not None:
            raise ValueError(f"{self.root} scale {self.key!r} is sharded; this snippet reads one object per chunk")
        sizes = scale.get("chunk_sizes")
        self.size = _zyx(self.root, "size", scale.get("size"))
        self.offset = _zyx(self.root, "voxel_offset", scale.get("voxel_offset", [0, 0, 0]), low=None)
        self.chunk = _zyx(self.root, "chunk_sizes[0]", sizes[0] if isinstance(sizes, list) and sizes else None)
        self.resolution = _resolution(scale)
        self.block = (1, 1, 1)
        if self.encoding == "compressed_segmentation":
            if self.dtype.name not in ("uint32", "uint64"):
                raise ValueError(f"{self.root} scale {self.key!r}: compressed_segmentation of {self.dtype}; the "
                                 "encoding holds uint32 or uint64")
            self.block = _zyx(self.root, "compressed_segmentation_block_size",
                              scale.get("compressed_segmentation_block_size"))


class _PrecomputedArray:
    def __init__(self, io: IO, scale: _Scale, grid: _Scale | None, shift: tuple[int, ...] = (0, 0, 0)):
        self._io, self._s = io, scale
        self.axes = "zyx" if scale.channels == 1 else "czyx"
        self.dtype = scale.dtype
        self.access = "chunk"
        self._shift = shift                         # index of this scale's voxel 0 on the presented grid, z y x
        spatial = scale.size if grid is None else grid.size
        self.shape: tuple[int, ...] = spatial if scale.channels == 1 else (scale.channels, *spatial)
        res = scale.resolution
        self.voxel_size_nm = dict(zip("zyx", res)) if res is not None and min(res) > 0 else None
        self._missing: set[str] = set()             # chunk names the server answered 404 for
        self._cache: dict[str, tuple[np.ndarray, tuple[int, ...], str]] = {}    # chunks by name, oldest first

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
                block = self._box(lo, hi, [0])[0]
            else:
                block = self._box(lo[1:], hi[1:], list(range(lo[0], hi[0])))
            for i, p in enumerate(picks):
                if p.step != 1:
                    block = np.take(block, np.asarray(p) - lo[i], axis=i)
        return block[tuple(slice(None) if isinstance(s, slice) else 0 for s in sels)]

    def _box(self, lo: list[int], hi: list[int], channels: list[int]) -> np.ndarray:
        """Voxels [lo, hi) (z, y, x) of the presented grid for `channels`, as (channel, z, y, x); whatever lies
        outside the scale's own extent, or in a chunk that was never written, is 0."""
        s = self._s
        out = np.zeros([len(channels)] + [h - l for l, h in zip(lo, hi)], self.dtype)
        # the same box in the scale's own index, clipped to its extent
        a_lo = [max(l - d, 0) for l, d in zip(lo, self._shift)]
        a_hi = [min(h - d, n) for h, d, n in zip(hi, self._shift, s.size)]
        if any(h <= l for l, h in zip(a_lo, a_hi)):
            return out
        spans = [range(l // c, (h - 1) // c + 1) for l, h, c in zip(a_lo, a_hi, s.chunk)]
        for at in np.ndindex(*[len(span) for span in spans]):
            cidx = [span[i] for span, i in zip(spans, at)]
            found = self._chunk(cidx)
            if found is None:
                continue
            data, held, name = found                # `held`: the voxels the object holds along z, y, x
            src_lo, src_hi, dst = [], [], [slice(None)]
            for k, c, n, l, h, d, o in zip(cidx, s.chunk, held, a_lo, a_hi, self._shift, lo):
                start, stop = max(l, k * c), min(h, k * c + n)      # in the scale's own index
                src_lo.append(start - k * c)
                src_hi.append(stop - k * c)
                dst.append(slice(start + d - o, stop + d - o))
            if any(b <= a for a, b in zip(src_lo, src_hi)):
                continue
            if s.encoding == "raw":
                part = data[(channels, *[slice(a, b) for a, b in zip(src_lo, src_hi)])]
            else:
                part = np.stack([_segmentation(data, held, s.block, s.channels, c, src_lo, src_hi, self.dtype,
                                               f"{s.root}/{name}") for c in channels])
            out[tuple(dst)] = part
        return out

    def _names(self, cidx: list[int]) -> list[tuple[str, tuple[int, ...]]]:
        """The object names chunk `cidx` (z, y, x) may have, each with the voxels it then holds per axis.

        The first is the format's: `<key>/<x0>-<x1>_<y0>-<y1>_<z0>-<z1>`, from voxel_offset + index * chunk size to
        the next chunk or the volume's end (voxel_offset + size), whichever is first. The second exists for a
        volume written with `size` as its stop coordinate where voxel_offset is not 0 (BossDB's kharris15
        spine/em: voxel_offset z 16, size z 81, objects named `..._80-81` where the format names `..._80-96`): a
        chunk that the coordinate `size` cuts is then stored clipped there. It is asked for only when the first
        name is 404."""
        s = self._s
        begin = [o + k * c for o, k, c in zip(s.offset, cidx, s.chunk)]
        end = [min(b + c, o + n) for b, c, o, n in zip(begin, s.chunk, s.offset, s.size)]
        cut = [n if o > 0 and b < n < e else e for b, e, o, n in zip(begin, end, s.offset, s.size)]
        ends = [end] if cut == end else [end, cut]
        return [(s.key + "/" + "_".join(f"{b}-{e}" for b, e in list(zip(begin, e3))[::-1]),
                 tuple(e - b for b, e in zip(begin, e3))) for e3 in ends]

    def _chunk(self, cidx: list[int]) -> tuple[np.ndarray, tuple[int, ...], str] | None:
        """One chunk as its object holds it, the voxels it holds along z, y, x and its name, or None when it was never
        written. A raw chunk is the decoded (channel, z, y, x) array; a compressed_segmentation chunk is its
        stream of little-endian uint32 words, of which `read` decodes only the voxels asked for."""
        s = self._s
        names = self._names(cidx)
        key = names[0][0]
        if key in self._missing:
            return None
        if key in self._cache:
            self._cache[key] = self._cache.pop(key)     # most recently used last
            return self._cache[key]
        for name, held in names:
            url = f"{s.root}/{name}"
            body = _body(self._io, url)
            if body is None:
                continue
            if s.encoding == "raw":
                want = s.channels * int(np.prod(held)) * s.dtype.itemsize
                data = next((d for d in _readings(body) if len(d) == want), None)
                if data is None:
                    raise ValueError(f"{url}: neither the body ({len(body)} bytes) nor its gzip or brotli decoding "
                                     f"has the {want} bytes of a raw {s.dtype} chunk of {held[::-1]} voxels "
                                     f"(x, y, z) and {s.channels} channel(s)")
                chunk = np.frombuffer(data, s.dtype.newbyteorder("<")).reshape(s.channels, *held)
                chunk = chunk.astype(s.dtype, copy=False)
            else:
                first = s.channels.to_bytes(4, "little")    # the first channel's data follows the channel offsets
                data = next((d for d in _readings(body) if d[:4] == first and len(d) % 4 == 0), None)
                if data is None:
                    raise ValueError(f"{url}: neither the body ({len(body)} bytes) nor its gzip or brotli decoding "
                                     f"is a compressed_segmentation stream: 32-bit words, the first of them "
                                     f"{s.channels}, the offset of the first channel's data")
                chunk = np.frombuffer(data, "<u4")
            self._cache[key] = (chunk, held, name)
            while len(self._cache) > 1 and sum(c[0].nbytes for c in self._cache.values()) > CACHE_BYTES:
                del self._cache[next(iter(self._cache))]
            return self._cache[key]
        self._missing.add(key)
        return None


def _segmentation(words: np.ndarray, held: tuple[int, ...], block: tuple[int, ...], channels: int, channel: int,
                  lo: list[int], hi: list[int], dtype: np.dtype, url: str) -> np.ndarray:
    """Voxels [lo, hi) (z, y, x, inside the chunk) of one channel of a compressed_segmentation chunk.

    The stream is uint32 words: one offset per channel to that channel's data, which starts with a 64-bit header
    per block (x fastest): the block's lookup table offset (24 bits), its bits per voxel (8 bits) and its values
    offset, all offsets in words from the channel's start. A voxel's value is `bits` wide at bit
    bits * (x + bx * (y + by * z)) of the block's values and indexes the block's table of labels. Only the words
    of the voxels asked for are touched."""
    def corrupt(what: str) -> ValueError:
        return ValueError(f"{url}: not a compressed_segmentation chunk of {held[::-1]} voxels (x, y, z) in blocks "
                          f"of {block[::-1]}: {what}")

    if len(words) < channels:
        raise corrupt(f"{len(words)} words, {channels} channel offsets expected")
    start = int(words[channel])
    stop = int(words[channel + 1]) if channel + 1 < channels else len(words)
    grid = [-(-n // b) for n, b in zip(held, block)]
    blocks = grid[0] * grid[1] * grid[2]
    if not channels <= start <= stop <= len(words) or stop - start < 2 * blocks:
        raise corrupt(f"channel {channel} is words {start} to {stop} of {len(words)}, {blocks} block headers "
                      f"need {2 * blocks}")
    data = words[start:stop]
    head = data[:2 * blocks].reshape(grid[0], grid[1], grid[2], 2)
    by, yi = np.divmod(np.arange(lo[1], hi[1]), block[1])
    bx, xi = np.divmod(np.arange(lo[2], hi[2]), block[2])
    wide = dtype.itemsize == 8
    out = np.empty([h - l for l, h in zip(lo, hi)], dtype)
    for i, z in enumerate(range(lo[0], hi[0])):
        bz, zi = divmod(z, block[0])
        h = head[bz][np.ix_(by, bx)].astype(np.int64)               # this plane's block header per voxel
        bits, table, values = h[..., 0] >> 24, h[..., 0] & 0xFFFFFF, h[..., 1]
        if not np.isin(bits, BITS).all():
            raise corrupt(f"a block of {sorted(set(bits.ravel().tolist()) - set(BITS))} bits per voxel")
        bit = bits * (xi[None, :] + block[2] * (yi[:, None] + block[1] * zi))
        at = np.where(bits == 0, 0, values + (bit >> 5))            # a block of one label has no values
        if at.max() >= len(data):
            raise corrupt("a block's values end past the channel's data")
        mask = (np.uint64(1) << bits.astype(np.uint64)) - np.uint64(1)
        index = ((data[at].astype(np.uint64) >> (bit & 31).astype(np.uint64)) & mask).astype(np.int64)
        index = table + index * (2 if wide else 1)
        if index.max() + wide >= len(data):
            raise corrupt("a block's lookup table ends past the channel's data")
        out[i] = data[index]
        if wide:
            out[i] |= data[index + 1].astype(np.uint64) << np.uint64(32)
    return out


def _readings(body: bytes) -> Iterator[bytes]:
    """What an object's body may be, likeliest first: its gzip decoding, its brotli decoding, the body itself.

    Chunk objects are commonly stored content-coded and served with a Content-Encoding header whatever the request
    accepts (brotli on BossDB's bucket, gzip as CloudVolume writes by default); `io` hands on the stored bytes and
    not the header. Gzip has a magic number. Brotli has none, and its decoder takes some bytes that are no brotli
    stream for an empty one, so no reading is trusted by itself: the caller takes the first that is what it
    expects (a raw chunk's length, a compressed_segmentation stream's first word, a JSON object)."""
    if body[:2] == b"\x1f\x8b":
        try:
            yield zlib.decompress(body, 31)
        except zlib.error:
            pass
    try:
        yield bytes(imagecodecs.brotli_decode(body))
    except Exception:       # imagecodecs raises its own BrotliError for a body that is not brotli
        pass
    yield body


def _layer_url(url: str) -> str:
    """The layer directory's url without a trailing slash, from the directory url or its `info` url."""
    url = url.rstrip("/")
    return url[:-len("/info")] if url.endswith("/info") else url


def _body(io: IO, url: str) -> bytes | None:
    """The whole object, or None when the server says 404 (in a precomputed layer: this chunk was never written)."""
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
    for reading in _readings(body):
        try:
            doc = json.loads(reading)
        except ValueError:      # not JSON, or not text
            continue
        if isinstance(doc, dict):
            return doc
    raise ValueError(f"{url} is not a JSON object")


def _resolution(scale: dict) -> tuple[float, ...] | None:
    """A scale's `resolution` (nm per voxel along x, y, z) as z, y, x, or None when it is not three numbers."""
    res = scale.get("resolution")
    if not isinstance(res, list) or len(res) != 3 or \
            not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in res):
        return None
    return tuple(float(v) for v in res[::-1])


def _zyx(root: str, what: str, value: object, low: int | None = 1) -> tuple[int, ...]:
    """An `info` list of three integers along x, y, z (each at least `low`), as z, y, x."""
    if not isinstance(value, list) or len(value) != 3 or \
            not all(isinstance(v, int) and not isinstance(v, bool) and (low is None or v >= low) for v in value):
        raise ValueError(f"{root}/info: {what} {value!r} is not three integers [x, y, z]"
                         + ("" if low is None else f" of at least {low}"))
    return tuple(value[::-1])


def _offers(scales: list) -> str:
    """What a layer's scales are, for an error: index, key, resolution, size, voxel_offset and encoding of each."""
    return "; ".join(f"{i}: key {s.get('key')!r} resolution {s.get('resolution')} nm, size {s.get('size')} at "
                     f"voxel_offset {s.get('voxel_offset', [0, 0, 0])} (x, y, z), encoding {s.get('encoding')!r}"
                     for i, s in enumerate(scales) if isinstance(s, dict))


def _pick(root: str, scales: list, pick: object, resolution: tuple[float, ...] | None) -> dict:
    """The scale `pick` names: None the first (full resolution), an integer by position, a string by `key`. With
    `resolution` (z, y, x) and no pick, the scale of that resolution instead: the grid layer's."""
    if not all(isinstance(s, dict) and isinstance(s.get("key"), str) for s in scales):
        raise ValueError(f"{root}/info: every scale needs a string 'key'")
    if pick is None and resolution is not None:
        same = [s for s in scales if _resolution(s) == resolution]
        if not same:
            raise ValueError(f"{root} has no scale of resolution {list(resolution[::-1])} nm (x, y, z), the "
                             f"resolution of the array to place on it; it offers {_offers(scales)}")
        return same[0]
    if pick is None:
        return scales[0]
    if isinstance(pick, int) and not isinstance(pick, bool) and 0 <= pick < len(scales):
        return scales[pick]
    named = [s for s in scales if s["key"] == pick]
    if isinstance(pick, str) and named:
        return named[0]
    raise ValueError(f"params.scale {pick!r} is not a scale of {root}: give its position (an integer from 0) or "
                     f"its key (a string). The layer offers {_offers(scales)}")


def _extent(s: _Scale) -> str:
    """A scale's key, size and voxel_offset in the order this snippet presents them (z, y, x), for an error."""
    return f"scale {s.key!r} of {s.root}: size {list(s.size)} at voxel_offset {list(s.offset)} (z, y, x)"


def _placement(scale: _Scale, grid: _Scale, index: object) -> tuple[int, ...]:
    """The index (z, y, x) on `grid` of `scale`'s voxel 0: `index` (params.grid_index) when it is given, else the
    difference of the two voxel_offsets. A placement that leaves no voxel of the array on the grid raises: every
    read of it would be 0, which says nothing about where the array belongs."""
    by_offset = tuple(o - g for o, g in zip(scale.offset, grid.offset))
    offers = (f"The array is {_extent(scale)}; the grid is {_extent(grid)}. Their voxel_offsets alone put the "
              f"array's voxel 0 at grid index {list(by_offset)}. Some of the array lies on the grid for a z from "
              f"{1 - scale.size[0]} to {grid.size[0] - 1}, a y from {1 - scale.size[1]} to {grid.size[1] - 1} and "
              f"an x from {1 - scale.size[2]} to {grid.size[2] - 1}")
    if index is None:
        shift, what = by_offset, "The voxel_offsets of the two layers place"
    else:
        if not isinstance(index, (list, tuple)) or len(index) != 3 or \
                not all(isinstance(v, int) and not isinstance(v, bool) for v in index):
            raise ValueError(f"params.grid_index {index!r} is not three integers [z, y, x], the index on the grid "
                             f"at which the array's voxel 0 sits (negative where the array starts before the "
                             f"grid). {offers}")
        shift, what = tuple(index), f"params.grid_index {list(index)} places"
    if any(d + n <= 0 or d >= g for d, n, g in zip(shift, scale.size, grid.size)):
        raise ValueError(f"{what} the array wholly outside the grid, where every read of it is 0: the two layers "
                         "are not in one frame, or they do not overlap. Where the layer's own documents or an "
                         "overlay of the two say which grid voxel the array's voxel 0 lies on, give it as "
                         f"params.grid_index [z, y, x]. {offers}")
    return shift


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one precomputed layer, got {len(src.urls)} urls")
    scale = _Scale(io, src.urls[0], src.params.get("scale"))
    grid_url = src.params.get("grid")
    index = src.params.get("grid_index")
    if grid_url is None:
        if index is not None:
            raise ValueError(f"params.grid_index {index!r} is an index on the layer params.grid names, and "
                             f"params.grid is not set: set grid to the url of the layer to place this array on "
                             f"(normally the raw a label pairs with). The array is {_extent(scale)}")
        return _PrecomputedArray(io, scale, None)
    if not isinstance(grid_url, str):
        raise ValueError(f"params.grid must be the url of a precomputed layer, got {grid_url!r}")
    if scale.resolution is None:
        raise ValueError(f"params.grid needs a 'resolution' of three numbers on scale {scale.key!r} of "
                         f"{scale.root}, to find the grid layer's scale of the same voxel size")
    grid = _Scale(io, grid_url, None, scale.resolution)
    return _PrecomputedArray(io, scale, grid, _placement(scale, grid, index))
