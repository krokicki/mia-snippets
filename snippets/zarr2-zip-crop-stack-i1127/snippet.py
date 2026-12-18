"""Plain Zarr v2 arrays of picture crops stored as members of a zip, presented as one stack of planes.

Each array has no NGFF metadata (no `.zattrs`, no multiscales) and more dimensions than a picture has: the
dimensions before the picture count independent pictures (a droplet, a chip), then come the channels, y and x,

    <experiment>/day1/BF_TRITC_aligned.crops.zarr/.zarray     shape (500, 6, 2, 300, 300), chunks (62, 6, 2, 300, 300)
    <experiment>/day1/BF_TRITC_aligned.crops.zarr/0.0.0.0.0   one chunk: 62 x 6 pictures of 2 channels, blosc

The counting dimensions are flattened in C order into z, so the array above is `zcyx` (3000, 2, 300, 300) with
z = droplet * 6 + chip, and the arrays of several urls (a glob over the zip's `.zarray` members) follow one another
along z in the order of the urls. z counts pictures here, it is not depth.

A blosc chunk is not decoded whole: blosc compresses a chunk in blocks (256 KiB of the tested arrays' 134 MB chunks)
and its header says where each block starts, so a read takes the header and the blocks under its region by range
and decodes those alone.
"""
import json
import struct
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import BinaryIO, Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "zarr2-zip-crop-stack-i1127"
CACHE_BYTES = 256 << 20         # decoded bytes kept per opened stack, most recently used (a chunk decoded whole fits)
OPEN_CHUNKS = 8                 # chunk members kept open, each with its block table
JSON_MAX = 4 << 20              # a .zarray is a few hundred bytes
FETCHES = 4                     # .zarray members staged at once
LISTED = 40                     # arrays that an error lists at most
GLOB = "*?["
WHOLE: dict[str, Callable[[bytes], bytes]] = {      # codecs whose chunk has no part that can be decoded alone
    "zlib": zlib.decompress,
    "gzip": lambda b: zlib.decompress(b, 31),
    "zstd": lambda b: bytes(imagecodecs.zstd_decode(b)),
}
CODECS = sorted([*WHOLE, "blosc"])
BLOSC_HEAD = 16                 # version, versionlz, flags, typesize, then nbytes, blocksize, cbytes as uint32
BLOSC_MEMCPYED, BLOSC_DONT_SPLIT = 0x02, 0x10
URLS = ("each url is <zip url>::<array dir>/.zarray (or <zip url>::<array dir>), a Zarr v2 array inside a zip, or "
        "a glob over such members, e.g. <zip url>::*/BF_TRITC_aligned.crops.zarr/.zarray")
AXES = ("params.axes is one letter for each dimension of the arrays, in stored order: i for a dimension that "
        "counts independent pictures (flattened into z, or fixed by params.index), c for the channels (at most "
        "one), y and x (one each); e.g. iicyx")
Index = int | slice


def _some(names: list[str]) -> str:
    return ", ".join(names[:LISTED]) + (f", … ({len(names)} in all)" if len(names) > LISTED else "") or "none"


def _open(io: IO, url: str) -> BinaryIO:
    """A zip member as a file: read by range when the zip stores it, staged whole when the zip deflates it."""
    try:
        return io.open(url)
    except NeedsFetch:
        return open(io.fetch(url), "rb")


def _exactly(fh: BinaryIO, start: int, size: int, url: str) -> bytes:
    fh.seek(start)
    data = fh.read(size)
    if len(data) != size:
        raise ValueError(f"{url}: {len(data)} bytes at {start} where {size} were expected: the member is cut short")
    return data


class _Cache:
    """Decoded bytes by (chunk url, block), most recently used last; the last entry is always kept."""

    def __init__(self) -> None:
        self._kept: dict[tuple[str, int], bytes] = {}
        self._size = 0

    def get(self, key: tuple[str, int]) -> bytes | None:
        data = self._kept.pop(key, None)
        if data is not None:
            self._kept[key] = data
        return data

    def put(self, key: tuple[str, int], data: bytes) -> None:
        self._size += len(data) - len(self._kept.pop(key, b""))
        self._kept[key] = data
        while len(self._kept) > 1 and self._size > CACHE_BYTES:
            self._size -= len(self._kept.pop(next(iter(self._kept))))


class _Chunk:
    """One chunk member, opened: any byte range of its decoded content, taking no more of the member than the codec
    makes it. Uncompressed: the range itself. blosc: the blocks under the range. Otherwise the whole chunk."""

    def __init__(self, io: IO, url: str, codec: str | None, size: int, cache: _Cache) -> None:
        self.url, self.size, self._codec, self._cache = url, size, codec, cache
        self._fh = _open(io, url)
        self._block = size              # decoded bytes per block; one block is the whole chunk
        self._starts: list[int] = []    # blosc: where each block starts in the member, and where it ends
        self._ends: list[int] = []
        self._head = b""
        self._raw_from: int | None = 0 if codec is None else None      # where undecoded content starts, if it is
        if codec == "blosc":
            self._blosc()
        elif codec is None:
            end = self._fh.seek(0, 2)
            if end != size:
                raise ValueError(f"{url}: {end} bytes, an uncompressed chunk holds {size}")

    def close(self) -> None:
        self._fh.close()

    def _blosc(self) -> None:
        """Read the blosc header and its table of block starts. A frame this does not know block by block (not
        format version 2, or a table that does not fit the member) is left to be decoded whole."""
        head = _exactly(self._fh, 0, BLOSC_HEAD, self.url)
        version, _, flags, _, nbytes, blocksize, cbytes = struct.unpack("<BBBBIII", head)
        if nbytes != self.size:
            raise ValueError(f"{self.url}: the blosc header says {nbytes} bytes, a chunk holds {self.size}")
        if version != 2 or blocksize <= 0:
            return
        if flags & BLOSC_MEMCPYED:
            if cbytes == BLOSC_HEAD + nbytes:
                self._raw_from = BLOSC_HEAD
            return
        count = -(-nbytes // blocksize)
        first = BLOSC_HEAD + 4 * count
        starts = list(struct.unpack(f"<{count}i", _exactly(self._fh, BLOSC_HEAD, 4 * count, self.url)))
        bounds = sorted(set(starts)) + [cbytes]
        if len(bounds) != count + 1 or bounds[0] < first or bounds[-2] >= cbytes:
            return
        after = dict(zip(bounds, bounds[1:]))
        self._head, self._block, self._starts, self._ends = head, blocksize, starts, [after[s] for s in starts]

    def _decode_block(self, j: int, data: bytes) -> bytes:
        """Block j alone, as a blosc frame of that one block: the chunk's own header with the sizes of the block.
        blosc splits every block but a shorter last one into one stream per byte of the type, and decides it from
        the header, so the last block's header says not to split."""
        size = min(self._block, self.size - j * self._block)
        version, versionlz, flags, typesize = struct.unpack("<BBBB", self._head[:4])
        if size != self._block:
            flags |= BLOSC_DONT_SPLIT
        frame = struct.pack("<BBBBIIII", version, versionlz, flags, typesize, size, size,
                            BLOSC_HEAD + 4 + len(data), BLOSC_HEAD + 4) + data
        out = bytes(imagecodecs.blosc_decode(frame))
        if len(out) != size:
            raise ValueError(f"{self.url}: block {j} decoded to {len(out)} bytes, not {size}")
        return out

    def _whole(self) -> bytes:
        data = _exactly(self._fh, 0, self._fh.seek(0, 2), self.url)
        out = bytes(imagecodecs.blosc_decode(data)) if self._codec == "blosc" else WHOLE[self._codec or ""](data)
        if len(out) != self.size:
            raise ValueError(f"{self.url}: {len(out)} bytes decoded, a chunk holds {self.size}")
        return out

    def read(self, start: int, stop: int) -> bytes:
        """Bytes start to stop (end excluded) of the decoded chunk."""
        if self._raw_from is not None:
            return _exactly(self._fh, self._raw_from + start, stop - start, self.url)
        blocks = range(start // self._block, (stop - 1) // self._block + 1)
        have = {j: self._cache.get((self.url, j)) for j in blocks}
        missing = sorted((j for j in blocks if have[j] is None), key=lambda j: self._starts[j] if self._starts else 0)
        if missing and not self._starts:
            have[0] = self._whole()
            self._cache.put((self.url, 0), have[0])
        run: list[int] = []             # missing blocks that follow one another in the member: one read
        for j in missing if self._starts else []:
            if run and self._starts[j] != self._ends[run[-1]]:
                self._take(run, have)
                run = []
            run.append(j)
        if run:
            self._take(run, have)
        first = blocks[0] * self._block
        if len(blocks) == 1:
            return (have[blocks[0]] or b"")[start - first:stop - first]
        return b"".join(have[j] or b"" for j in blocks)[start - first:stop - first]

    def _take(self, run: list[int], have: dict[int, bytes | None]) -> None:
        at = self._starts[run[0]]
        data = _exactly(self._fh, at, self._ends[run[-1]] - at, self.url)
        for j in run:
            have[j] = self._decode_block(j, data[self._starts[j] - at:self._ends[j] - at])
            self._cache.put((self.url, j), have[j] or b"")


class _Zarray:
    """What the `.zarray` of one array inside a zip says, and which of its chunk members exist."""

    def __init__(self, io: IO, url: str, names: list[str]) -> None:
        zip_url, _, directory = url.partition("::")
        self.url = url
        self.prefix = f"{url}/" if directory else url
        inner = f"{directory}/" if directory else ""
        self.keys = {n[len(inner):] for n in names if n.startswith(inner)}      # the members of the array directory
        data = Path(io.fetch(f"{self.prefix}.zarray")).read_bytes()[:JSON_MAX + 1]
        try:
            meta = json.loads(data) if len(data) <= JSON_MAX else None
        except ValueError:
            meta = None
        if not isinstance(meta, dict):
            raise ValueError(f"{self.prefix}.zarray is not a JSON object: starts {data[:16]!r}")
        if meta.get("zarr_format") != 2:
            raise ValueError(f"{url}: zarr_format {meta.get('zarr_format')!r}, this snippet reads Zarr v2")
        shape, chunks = meta.get("shape"), meta.get("chunks")
        if not (isinstance(shape, list) and isinstance(chunks, list) and len(shape) >= 2 and len(shape) == len(chunks)
                and all(isinstance(n, int) and not isinstance(n, bool) and n >= 1 for n in shape + chunks)):
            raise ValueError(f"{url}: shape {shape!r} with chunks {chunks!r} is not an array of two or more "
                             "dimensions of positive size")
        self.shape: tuple[int, ...] = tuple(shape)
        self.chunks: tuple[int, ...] = tuple(chunks)
        try:
            self.stored = np.dtype(meta.get("dtype"))           # as in the chunks, byte order included
        except TypeError:
            raise ValueError(f"{url}: dtype {meta.get('dtype')!r} is not a numpy type") from None
        if self.stored.kind not in "biuf":
            raise ValueError(f"{url}: dtype {meta.get('dtype')!r} is not a plain bool, integer or float type")
        self.dtype = self.stored.newbyteorder("=")
        if meta.get("filters"):
            raise ValueError(f"{url}: filters {meta['filters']!r} are not read (this snippet reads arrays whose "
                             "filters are null)")
        compressor = meta.get("compressor")
        self.codec: str | None = compressor.get("id") if isinstance(compressor, dict) else compressor
        if self.codec is not None and self.codec not in CODECS:
            raise ValueError(f"{url}: compressor {self.codec!r}, this snippet reads {CODECS} and null")
        self.order = meta.get("order", "C")
        if self.order not in ("C", "F"):
            raise ValueError(f"{url}: order {self.order!r} is neither C nor F")
        self.separator = meta.get("dimension_separator") or "."
        if self.separator not in (".", "/"):
            raise ValueError(f"{url}: dimension_separator {self.separator!r} is neither . nor /")
        fill = meta.get("fill_value")
        try:
            self.fill = np.array(0 if fill is None else float(fill) if isinstance(fill, str) else fill
                                 ).astype(self.dtype)[()]
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"{url}: fill_value {fill!r} is not a value of {self.stored}") from None
        self.chunk_bytes = int(np.prod(self.chunks)) * self.stored.itemsize


class _Stack:
    """The pictures of one or more arrays as planes along z, each array's counting dimensions flattened in C order."""

    def __init__(self, io: IO, arrays: list[_Zarray], layout: str, fixed: list[int | None]) -> None:
        self._io, self._arrays, self._cache = io, arrays, _Cache()
        self._open: dict[str, _Chunk] = {}                      # chunk url -> the opened member, oldest first
        self._counting = [d for d, a in enumerate(layout) if a == "i"]
        self._fixed = dict(zip(self._counting, fixed))          # counting dimension -> its index, or None when kept
        self._kept = [d for d in self._counting if self._fixed[d] is None]
        self._dim = {a: layout.index(a) for a in "cyx" if a in layout}
        self._inner = "".join(a for a in "cyx" if a in layout)  # the axes of one plane, as presented
        first = arrays[0]
        counts = [int(np.prod([m.shape[d] for d in self._kept])) for m in arrays]
        self._ends = np.cumsum(counts)                          # the plane after the last of each array
        stacked = bool(self._kept) or len(arrays) > 1
        self.axes: str = ("z" if stacked else "") + self._inner
        self.shape: tuple[int, ...] = ((int(self._ends[-1]),) if stacked else ()) + tuple(
            first.shape[self._dim[a]] for a in self._inner)
        self.dtype: np.dtype = first.dtype
        self.voxel_size_nm: dict[str, float] | None = None      # a plain Zarr v2 array states none
        whole = all(m.chunks[self._dim[a]] >= m.shape[self._dim[a]] for m in arrays for a in "yx")
        self.access: str = "plane" if whole else "chunk"

    def plane_index(self, z: int) -> tuple[str, tuple[int, ...]]:
        """The array a plane is read from and its index on that array's counting dimensions, fixed ones included.
        Not part of the Array contract."""
        k = int(np.searchsorted(self._ends, z, side="right"))
        m = self._arrays[k]
        kept = np.unravel_index(z - (int(self._ends[k - 1]) if k else 0), [m.shape[d] for d in self._kept]) \
            if self._kept else ()
        at = dict(zip(self._kept, (int(i) for i in kept)))
        return m.url, tuple(at[d] if self._fixed[d] is None else int(self._fixed[d] or 0) for d in self._counting)

    def read(self, region: dict[str, Index]) -> np.ndarray:
        sels = {a: region.get(a, slice(None)) for a in self.axes}
        picks = {a: range(n)[s] if isinstance(s, slice) else range(range(n)[s], range(n)[s] + 1)
                 for (a, s), n in zip(sels.items(), self.shape)}    # an int out of range raises IndexError, like numpy
        planes = picks.get("z", range(1))
        inner = [picks[a] for a in self._inner]
        out = np.empty([len(planes)] + [len(p) for p in inner], self.dtype)
        if out.size:
            lo = [min(p[0], p[-1]) for p in inner]
            hi = [max(p[0], p[-1]) + 1 for p in inner]
            for n, z in enumerate(planes):
                block = self._plane(z, lo, hi)
                for i, p in enumerate(inner):
                    if p.step != 1:
                        block = np.take(block, np.asarray(p) - lo[i], axis=i)
                out[n] = block
        if "z" not in self.axes:
            out = out[0]
        return out[tuple(slice(None) if isinstance(s, slice) else 0 for s in sels.values())]

    def _plane(self, z: int, lo: list[int], hi: list[int]) -> np.ndarray:
        """Voxels lo to hi (ends excluded, in the order of the plane's axes) of plane z; a chunk that was never
        written is fill_value."""
        _, at = self.plane_index(z)
        m = self._arrays[int(np.searchsorted(self._ends, z, side="right"))]
        a, b = list(m.shape), list(m.shape)                     # the box in stored order
        for d, i in zip(self._counting, at):
            a[d], b[d] = i, i + 1
        for axis, l, h in zip(self._inner, lo, hi):
            a[self._dim[axis]], b[self._dim[axis]] = l, h
        out = np.full([h - l for l, h in zip(a, b)], m.fill, self.dtype)
        spans = [range(l // c, (h - 1) // c + 1) for l, h, c in zip(a, b, m.chunks)]
        for idx in np.ndindex(*[len(s) for s in spans]):
            cidx = [s[i] for s, i in zip(spans, idx)]
            key = m.separator.join(str(k) for k in cidx)
            if key not in m.keys:
                continue
            src, dst = [], []
            for k, c, l, h in zip(cidx, m.chunks, a, b):
                start, stop = max(l, k * c), min(h, (k + 1) * c)
                src.append((start - k * c, stop - k * c))
                dst.append(slice(start - l, stop - l))
            out[tuple(dst)] = self._cut(m, key, src)
        out = out.reshape([n for d, n in enumerate(out.shape) if d not in self._counting])
        stored = [axis for _, axis in sorted((self._dim[axis], axis) for axis in self._inner)]
        return out.transpose([stored.index(axis) for axis in self._inner])

    def _chunk(self, m: _Zarray, key: str) -> _Chunk:
        url = f"{m.prefix}{key}"
        chunk = self._open.pop(url, None) or _Chunk(self._io, url, m.codec, m.chunk_bytes, self._cache)
        self._open[url] = chunk                                 # most recently used last
        while len(self._open) > OPEN_CHUNKS:
            self._open.pop(next(iter(self._open))).close()
        return chunk

    def _cut(self, m: _Zarray, key: str, box: list[tuple[int, int]]) -> np.ndarray:
        """The box (start and stop on each dimension) of one chunk, which is always of the full chunk shape as
        Zarr v2 stores it also at the array's far faces. Of a C-ordered chunk only whole rows of the last two
        dimensions under the box are taken; an F-ordered chunk is taken whole."""
        chunk, item = self._chunk(m, key), m.stored.itemsize
        cut = tuple(slice(a, b) for a, b in box)
        if m.order == "F":
            whole = np.frombuffer(chunk.read(0, chunk.size), m.stored).reshape(m.chunks, order="F")
            return whole[cut].astype(self.dtype, copy=False)
        out = np.empty([b - a for a, b in box], self.dtype)
        (r0, r1), (c0, c1) = box[-2], box[-1]
        columns = m.chunks[-1]
        rows = np.ravel_multi_index([a for a, _ in box[:-2]] + [0], m.chunks[:-1])     # of the chunk's first row
        strides = [int(np.prod(m.chunks[d + 1:-1])) for d in range(len(m.chunks) - 2)]
        for idx in np.ndindex(*out.shape[:-2]):
            row = int(rows) + sum(i * s for i, s in zip(idx, strides)) + r0
            data = chunk.read(row * columns * item, (row + r1 - r0) * columns * item)
            out[idx] = np.frombuffer(data, m.stored).reshape(r1 - r0, columns)[:, c0:c1]
        return out


def _layout(param: object, arrays: list[_Zarray]) -> str:
    """One letter per stored dimension. The arrays name none: a plain array has no multiscales, and the tested ones
    have no `.zattrs` at all."""
    rank = len(arrays[0].shape)
    said = f"{arrays[0].url} is {list(arrays[0].shape)} and its store names no axes"
    if param is None:
        return "i" * (rank - 3) + "cyx"[-min(rank, 3):]
    if (not isinstance(param, str) or len(param) != rank or not set(param) <= set("icyx")
            or param.count("y") != 1 or param.count("x") != 1 or param.count("c") > 1):
        raise ValueError(f"params.axes {param!r} does not name the {rank} dimensions of the arrays; {said}. {AXES}. "
                         "Without it the last two dimensions are y and x, the one before them c and every "
                         f"dimension before that i: {'i' * (rank - 3) + 'cyx'[-min(rank, 3):]}")
    return param


def _fixed(param: object, layout: str, arrays: list[_Zarray]) -> list[int | None]:
    """params.index as one entry per counting dimension: an index that fixes it, or None to keep it."""
    counting = [d for d, a in enumerate(layout) if a == "i"]
    if param is None:
        return [None] * len(counting)
    sizes = [sorted({m.shape[d] for m in arrays}) for d in counting]
    ranges = "; ".join(
        f"dimension {d} has {n[0]} entries (0..{n[0] - 1})" if len(n) == 1 else
        f"dimension {d} has {n[0]} to {n[-1]} entries, differing between the arrays (0..{n[0] - 1} is in all)"
        for d, n in zip(counting, sizes)) or "none"
    said = (f"the arrays are stored as {layout} (first: {list(arrays[0].shape)}) and their counting dimensions "
            f"are: {ranges}")
    if (not isinstance(param, list) or len(param) != len(counting)
            or not all(i is None or (isinstance(i, int) and not isinstance(i, bool)) for i in param)):
        raise ValueError(f"params.index {param!r} is not a list of {len(counting)} entries, one for each counting "
                         f"dimension in stored order, each a 0-based index that fixes it or null to keep it; {said}")
    for i, d, n in zip(param, counting, sizes):
        if i is not None and not 0 <= i < n[0]:
            short = [m.url for m in arrays if m.shape[d] <= i]
            where = f"in {len(short)} of the {len(arrays)} arrays ({_some(short)})" if short else "(it is negative)"
            raise IndexError(f"params.index {param!r}: {i} is not an index of dimension {d} {where}; {said}")
    return list(param)


def _directories(io: IO, urls: tuple[str, ...]) -> tuple[list[str], dict[str, list[str]]]:
    """The array directory urls the urls stand for, in their order, and the members of each zip."""
    if not urls:
        raise ValueError(f"{NAME}: no urls; {URLS}")
    listings: dict[str, list[str]] = {}
    found: list[str] = []
    for given in urls:
        zip_url, sep, member = given.partition("::")
        if not sep:
            raise ValueError(f"{NAME}: {given} is not a member of a zip; {URLS}. A store that is not a zip is not read")
        if zip_url not in listings:
            listings[zip_url] = io.list(zip_url)
        names = listings[zip_url]
        arrays = sorted(n[:-len(".zarray")].rstrip("/") for n in names if n == ".zarray" or n.endswith("/.zarray"))
        offered = _some([f"{a}/.zarray".lstrip("/") for a in arrays]) if arrays else \
            "none (the zip has no .zarray member: not a Zarr v2 store" + (
                ", but it has zarr.json members: Zarr v3, which this snippet does not read" if any(
                    n == "zarr.json" or n.endswith("/zarr.json") for n in names) else "") + ")"
        if any(ch in member for ch in GLOB):
            try:
                matched = [u.partition("::")[2] for u in io.expand(given)]
            except ValueError:
                raise ValueError(f"{given} matches no member of the zip. The .zarray members of this zip: "
                                 f"{offered}") from None
            other = [n for n in matched if n != ".zarray" and not n.endswith("/.zarray")]
            if other:
                raise ValueError(f"{given} matches {len(other)} member(s) that are not a .zarray, the first "
                                 f"{other[0]}: a glob must match .zarray members only (end it with /.zarray). "
                                 f"The .zarray members of this zip: {offered}")
        else:
            matched = [member]
        for name in matched:
            directory = name.strip("/")
            if directory == ".zarray" or directory.endswith("/.zarray"):
                directory = directory[:-len(".zarray")].rstrip("/")
            if directory not in arrays:
                below = [a for a in arrays if a.startswith(f"{directory}/")] if directory else []
                raise FileNotFoundError(
                    f"{zip_url}::{directory}/.zarray is not a member of the zip: a url names a Zarr v2 array "
                    f"directory (or its .zarray), not a group. Arrays {'below it' if below else 'of this zip'}: "
                    + (_some([f"{a}/.zarray" for a in below]) if below else offered))
            found.append(f"{zip_url}::{directory}")
    twice = sorted({u for u in found if found.count(u) > 1})
    if twice:
        raise ValueError(f"{NAME}: {len(twice)} array(s) are named by more than one url, the first {twice[0]}: its "
                         "planes would be in the stack twice")
    return found, listings


def open_array(src: Source, io: IO) -> Array:
    found, listings = _directories(io, src.urls)
    if len(found) > 1:                                          # each .zarray is a request of its own
        with ThreadPoolExecutor(min(FETCHES, len(found))) as pool:
            list(pool.map(io.fetch, [f"{u}/.zarray" if u.partition("::")[2] else f"{u}.zarray" for u in found]))
    arrays = [_Zarray(io, u, listings[u.partition("::")[0]]) for u in found]
    ranks = sorted({len(m.shape) for m in arrays})
    if len(ranks) > 1:
        odd = [f"{m.url} {list(m.shape)}" for m in arrays if len(m.shape) != len(arrays[0].shape)]
        raise ValueError(f"{NAME}: the arrays do not have one number of dimensions ({ranks}); {arrays[0].url} is "
                         f"{list(arrays[0].shape)} and {len(odd)} differ: {_some(odd)}. Bind them in separate entries")
    layout = _layout(src.params.get("axes"), arrays)
    plane = [d for d, a in enumerate(layout) if a != "i"]

    def kind(m: _Zarray) -> str:
        return ", ".join(f"{layout[d]} {m.shape[d]}" for d in plane) + f", {m.dtype}"

    kinds: dict[str, list[str]] = {}
    for m in arrays:
        kinds.setdefault(kind(m), []).append(m.url)
    if len(kinds) > 1:
        raise ValueError(f"{NAME}: the arrays' planes differ, read as {layout}, and one stack has one plane size "
                         "and type: " + "; ".join(f"{k}: {len(v)} array(s), {_some(v[:3])}" for k, v in kinds.items())
                         + ". Bind each kind in an entry of its own")
    return _Stack(io, arrays, layout, _fixed(src.params.get("index"), layout, arrays))
