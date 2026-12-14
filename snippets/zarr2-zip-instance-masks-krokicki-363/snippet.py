"""One plain Zarr v2 array (no NGFF metadata) whose store is a directory inside a zip; an axis of one mask per
object is folded into instance ids.

The url is `<zip url>::<array dir>/.zarray` (or `<zip url>::<array dir>`), e.g. a FISBe sample:
`…/fisbe_v1.0_completely.zip::completely/test/R54A09-20181019_64_H1.zarr/volumes/raw/.zarray` (czyx) and
`…/volumes/gt_instances/.zarray` (one mask per neuron, then zyx). The chunks are zip members
`<array dir>/<i>.<j>.<k>.<l>` (or `<i>/<j>/<k>/<l>`); a chunk member the zip does not hold is an unwritten chunk
and reads as `fill_value`.

A read gets the chunk members of its region together. Those that lie near each other in the zip, and every small
one, are read from the zip itself by range (`io.open(<zip url>)`): one request brings them all, and what it
brought stays in the job's block cache for the members beside them. A host that limits requests (Zenodo) counts
each one, and FISBe's label chunks are a few hundred bytes each, a whole label array within 0.5 MB of the zip. For
that the snippet reads the zip's directory itself (offsets, sizes, CRCs), inflates those members and checks each
one's length and CRC-32. A large member with no needed neighbour is still one `io.fetch`.

Nothing in such a store names the axes, so the binding does (`axes`, one letter per stored dimension). The
letter `i` marks an axis that counts objects, each index the mask of one (any nonzero value is inside it; FISBe
writes k + 1 into mask k): it is not an axis of the array this snippet presents, which holds, per voxel, the
1-based index of the first mask that is nonzero there and 0 where none is. Where masks overlap, the lowest index
wins.
"""
import bisect
import json
import struct
import weakref
import zipfile
import zlib
from typing import BinaryIO, Callable, NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "zarr2-zip-instance-masks-krokicki-363"
AXES = "czyx"                                    # the axis names the harness knows
MASKS = "i"                                      # the axis of one mask per object, folded into ids
CACHE_BYTES = 128 << 20                          # decoded chunks kept per array (most recently used)
LISTED = 20                                      # arrays or attribute keys named in an error
GAP_BYTES = 256 << 10                            # members of one read this near in the zip are one range read of it
SMALL_BYTES = 64 << 10                           # a member shorter than this is read by range even on its own
RUN_BYTES = 64 << 20                             # the most one range read spans
DECODERS: dict[str, Callable[[bytes], bytes]] = {
    "zlib": zlib.decompress,
    "gzip": lambda b: zlib.decompress(b, 31),
    "blosc": lambda b: bytes(imagecodecs.blosc_decode(b)),
    "zstd": lambda b: bytes(imagecodecs.zstd_decode(b)),
}


class _Member(NamedTuple):
    """A zip member as the zip's directory describes it."""
    name: str
    offset: int         # of its local header in the zip
    end: int            # where the next member's header, or the directory, starts
    method: int         # 0 stored, 8 deflated
    stored: int         # bytes in the zip
    size: int           # bytes of content
    crc: int
    encrypted: bool


class _Zip:
    """A zip's directory, and the contents of several members at once, read from the zip by range."""

    def __init__(self, io: IO, url: str):
        self.url = url
        with _open(io, url) as fh, zipfile.ZipFile(fh) as z:    # the end record and the directory: the zip's tail
            infos = sorted(z.infolist(), key=lambda i: i.header_offset)
            bounds = sorted({i.header_offset for i in infos} | {z.start_dir})
        self.members: dict[str, _Member] = {
            i.filename: _Member(i.filename, i.header_offset, bounds[bisect.bisect_right(bounds, i.header_offset)],
                                i.compress_type, i.compress_size, i.file_size, i.CRC, bool(i.flag_bits & 1))
            for i in infos}

    def read(self, io: IO, names: list[str]) -> dict[str, bytes]:
        """The contents of the named members. Members at most GAP_BYTES apart in the zip are read as one run of
        it, at most RUN_BYTES long, and a member shorter than SMALL_BYTES is read so on its own too: `io` asks
        for a run in as few requests as its block cache leaves to ask. Any other member is one `io.fetch`."""
        wanted = sorted((self.members[n] for n in dict.fromkeys(names)), key=lambda m: m.offset)
        runs: list[list[_Member]] = []
        for m in wanted:
            if runs and m.offset - runs[-1][-1].end <= GAP_BYTES and m.end - runs[-1][0].offset <= RUN_BYTES:
                runs[-1].append(m)
            else:
                runs.append([m])
        ranged = [run for run in runs if len(run) > 1 or run[0].stored < SMALL_BYTES]
        out = {run[0].name: _member(io, f"{self.url}::{run[0].name}")
               for run in runs if len(run) == 1 and run[0].stored >= SMALL_BYTES}
        if ranged:
            with _open(io, self.url) as fh:
                for run in ranged:
                    fh.seek(run[0].offset)
                    data = fh.read(run[-1].end - run[0].offset)
                    for m in run:
                        out[m.name] = self._content(m, data, m.offset - run[0].offset)
        return out

    def _content(self, m: _Member, data: bytes, at: int) -> bytes:
        """One member's contents from bytes of the zip, its local header `at` their index: inflated, and its
        length and CRC-32 checked against the directory's."""
        where = f"{self.url}::{m.name}"
        head = data[at:at + 30]
        if len(head) != 30 or head[:4] != b"PK\x03\x04":
            raise zipfile.BadZipFile(f"{where}: no local file header at offset {m.offset} of the zip")
        if m.encrypted:
            raise zipfile.BadZipFile(f"{where} is encrypted")
        name_length, extra_length = struct.unpack("<2H", head[26:30])
        begin = at + 30 + name_length + extra_length
        stored = data[begin:begin + m.stored]
        if len(stored) != m.stored:
            raise zipfile.BadZipFile(f"{where}: {len(stored)} of its {m.stored} bytes are where the zip's "
                                     "directory says")
        if m.method == zipfile.ZIP_STORED:
            body = stored
        elif m.method == zipfile.ZIP_DEFLATED:
            body = zlib.decompressobj(-15).decompress(stored, m.size + 1)    # no more than it says it holds
        else:
            raise zipfile.BadZipFile(f"{where}: zip compression method {m.method}; this snippet reads stored and "
                                     "deflated members")
        if len(body) != m.size or zlib.crc32(body) != m.crc:
            raise zipfile.BadZipFile(f"{where}: its length or CRC-32 is not the zip directory's")
        return body


_ZIPS: "weakref.WeakKeyDictionary[IO, dict[str, _Zip]]" = weakref.WeakKeyDictionary()    # per job: the zips it read


def _zip(io: IO, url: str) -> _Zip:
    """The zip at `url`, its directory parsed once for all the arrays a job opens in it."""
    try:
        zips = _ZIPS.setdefault(io, {})
    except TypeError:                               # an io that cannot be a weak key: parsed again per array
        zips = {}
    if url not in zips:
        zips[url] = _Zip(io, url)
    return zips[url]


def _open(io: IO, url: str) -> BinaryIO:
    """The zip as a seekable file: by range, or staged whole where its server gives no ranges."""
    try:
        return io.open(url)
    except NeedsFetch:
        return io.fetch(url).open("rb")


class _Meta:
    """`.zarray` of one array inside a zip and which of its chunk members exist."""

    def __init__(self, io: IO, url: str):
        self._io = io
        url = url.rstrip("/")
        self.url = url[:-len("/.zarray")] if url.endswith("/.zarray") else url
        zip_url, sep, prefix = self.url.partition("::")
        self._zip_url, self._prefix = zip_url, prefix
        if not sep or not prefix:
            raise ValueError(f"{url}: the url must be <zip url>::<array dir>/.zarray, a Zarr v2 array that is a "
                             "directory of the zip")
        names = set(io.list(zip_url))
        if f"{prefix}/.zarray" not in names:
            raise FileNotFoundError(f"{self.url}/.zarray is not a member of the zip: the url must name a Zarr v2 "
                                    "array, not a group and not a Zarr v3 array (zarr.json). "
                                    + _offered(names, prefix))
        self.members = {n[len(prefix) + 1:] for n in names if n.startswith(prefix + "/")}
        meta = _json(io, f"{self.url}/.zarray")
        if meta.get("zarr_format") != 2:
            raise ValueError(f"{self.url}: zarr_format {meta.get('zarr_format')!r}, this snippet reads Zarr v2")
        self.shape = tuple(int(n) for n in meta["shape"])
        self.chunks = tuple(int(n) for n in meta["chunks"])
        if not self.shape or len(self.chunks) != len(self.shape) or min(self.chunks) < 1 or min(self.shape) < 0:
            raise ValueError(f"{self.url}: shape {self.shape} with chunks {self.chunks}")
        self.stored = np.dtype(meta["dtype"])       # as in the chunks, byte order included
        if self.stored.kind not in "biuf":
            raise ValueError(f"{self.url}: dtype {meta['dtype']!r} is not a plain bool, integer or float type")
        if meta.get("filters"):
            raise ValueError(f"{self.url}: filters {meta['filters']!r} are not supported")
        compressor = meta.get("compressor")
        if compressor is not None and compressor.get("id") not in DECODERS:
            raise ValueError(f"{self.url}: compressor {compressor.get('id')!r} is not one of {sorted(DECODERS)}")
        self.decode: Callable[[bytes], bytes] | None = DECODERS[compressor["id"]] if compressor else None
        self.order: str = meta.get("order", "C")
        if self.order not in ("C", "F"):
            raise ValueError(f"{self.url}: order {self.order!r}")
        self.separator: str = meta.get("dimension_separator") or "."
        fill = meta.get("fill_value")
        self.fill = np.zeros((), self.stored.newbyteorder("="))[()] if fill is None else \
            np.array(float(fill) if isinstance(fill, str) else fill).astype(self.stored.newbyteorder("="))[()]

    def read(self, keys: list[str]) -> dict[str, bytes]:
        """The stored bytes of the chunks with these keys, all of them members of the zip."""
        found = _zip(self._io, self._zip_url).read(self._io, [f"{self._prefix}/{k}" for k in keys])
        return {k: found[f"{self._prefix}/{k}"] for k in keys}

    def describe(self) -> str:
        """What the array says about itself, for the error that asks for `axes`. Its `.zattrs` is read here only:
        no key of it is an axis name this snippet knows, so an array that opens costs one member, `.zarray`."""
        keys = sorted(str(k) for k in _json(self._io, f"{self.url}/.zattrs")) if ".zattrs" in self.members else []
        attrs = f"keys {keys[:LISTED]}{' …' if len(keys) > LISTED else ''}" if keys else "none"
        return (f"shape {list(self.shape)}, chunks {list(self.chunks)}, dtype {self.stored.name}, .zattrs {attrs}. "
                f"The store names no axes: `axes` is one letter per stored dimension ({len(self.shape)} here), "
                f"from {', '.join(AXES)}, with y and x among them, and at most one `{MASKS}` for an axis that "
                f"counts objects, one mask each (folded into instance ids, index + 1; not together with c), e.g. "
                f"{_examples(len(self.shape))}")


class _ZipZarrArray:
    """The stored array, axis for axis."""

    def __init__(self, io: IO, meta: _Meta, axes: str):
        self._io, self._m = io, meta
        self.axes = axes
        self.shape: tuple[int, ...] = meta.shape
        self.dtype = meta.stored.newbyteorder("=")
        size, chunk = dict(zip(axes, meta.shape)), dict(zip(axes, meta.chunks))
        self.access = "plane" if all(chunk[a] >= size[a] for a in "yx") else "chunk"
        self.voxel_size_nm: dict[str, float] | None = None      # nothing in the store says it
        self._cache: dict[str, np.ndarray] = {}     # decoded chunks, oldest first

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
        """Voxels [lo, hi) of the array; chunks that were never written are fill_value."""
        m = self._m
        out = np.full([h - l for l, h in zip(lo, hi)], m.fill, self.dtype)
        spans = [range(l // c, (h - 1) // c + 1) for l, h, c in zip(lo, hi, m.chunks)]
        grid = [[s[i] for s, i in zip(spans, idx)] for idx in np.ndindex(*[len(s) for s in spans])]
        keys = [m.separator.join(str(k) for k in cidx) for cidx in grid]
        # the region's chunks that are written and not held decoded, read from the zip together
        stored = m.read([k for k in keys if k in m.members and k not in self._cache])
        for cidx, key in zip(grid, keys):
            chunk = self._chunk(key, stored.pop(key, None))
            if chunk is None:
                continue
            src, dst = [], []
            for k, c, l, h in zip(cidx, m.chunks, lo, hi):
                start, stop = max(l, k * c), min(h, (k + 1) * c)
                src.append(slice(start - k * c, stop - k * c))
                dst.append(slice(start - l, stop - l))
            out[tuple(dst)] = chunk[tuple(src)]
        return out

    def _chunk(self, key: str, data: bytes | None) -> np.ndarray | None:
        """One decoded chunk (always the full chunk shape, as Zarr v2 stores it), or None when it was never
        written. `data` is its member's bytes where the caller read them."""
        m = self._m
        if key not in m.members:
            return None
        if key in self._cache:
            self._cache[key] = self._cache.pop(key)     # most recently used last
            return self._cache[key]
        if data is None:                                # held decoded when the region was read, dropped since
            data = m.read([key])[key]
        if m.decode is not None:
            data = m.decode(data)
        if len(data) != int(np.prod(m.chunks)) * m.stored.itemsize:
            raise ValueError(f"{m.url}/{key}: {len(data)} bytes decoded, a {m.stored} chunk of {m.chunks} holds "
                             f"{int(np.prod(m.chunks)) * m.stored.itemsize}")
        chunk = np.frombuffer(data, m.stored).reshape(m.chunks, order=m.order).astype(self.dtype, copy=False)
        self._cache[key] = chunk
        while len(self._cache) > 1 and sum(c.nbytes for c in self._cache.values()) > CACHE_BYTES:
            del self._cache[next(iter(self._cache))]
        return chunk


class _InstanceIds:
    """A stored array with an axis of masks, one per object, presented without that axis as instance ids: per
    voxel the 1-based index of the first mask that is nonzero there, 0 where none is."""

    def __init__(self, stored: _ZipZarrArray):
        self._stored = stored
        self._at = stored.axes.index(MASKS)
        self._count = stored.shape[self._at]
        self.axes = stored.axes.replace(MASKS, "")
        self.shape: tuple[int, ...] = tuple(n for a, n in zip(stored.axes, stored.shape) if a != MASKS)
        self.dtype = np.dtype(next(t for t in ("uint8", "uint16", "uint32", "uint64")
                                   if self._count <= np.iinfo(t).max))
        self.access = stored.access
        self.voxel_size_nm: dict[str, float] | None = stored.voxel_size_nm

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        region = {a: s for a, s in region.items() if a in self.axes}
        ids: np.ndarray | None = None
        for k in range(self._count):                    # one mask at a time: a region costs one mask of memory
            mask = self._stored.read({**region, MASKS: k}) != 0
            if ids is None:
                ids = np.zeros(mask.shape, self.dtype)
            ids[mask & (ids == 0)] = k + 1              # where masks overlap, the lowest index keeps the voxel
        if ids is None:                                 # no mask at all: the region's shape, all background
            picks = [range(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
            ids = np.zeros([len(p) for p in picks if isinstance(p, range)], self.dtype)
        return ids


def _member(io: IO, url: str) -> bytes:
    """The whole member: by range when the zip stores it, staged when it is deflated."""
    try:
        with io.open(url) as fh:
            return fh.read()
    except NeedsFetch:
        return io.fetch(url).read_bytes()


def _json(io: IO, url: str) -> dict:
    doc = json.loads(_member(io, url))
    if not isinstance(doc, dict):
        raise ValueError(f"{url} is not a JSON object")
    return doc


def _offered(names: set[str], prefix: str) -> str:
    """The Zarr v2 arrays of the zip nearest to `prefix`: those below it, else below the first directory above it
    that holds any."""
    arrays = sorted(n[:-len("/.zarray")] for n in names if n.endswith("/.zarray"))
    if not arrays:
        return "The zip holds no .zarray member at all."
    below = prefix
    while True:
        found = [a for a in arrays if not below or a.startswith(below + "/")]
        if found or not below:
            break
        below = below.rpartition("/")[0]
    where = f"below {below}/" if below else "in the zip"
    more = f" and {len(found) - LISTED} more" if len(found) > LISTED else ""
    return f"Arrays {where}: {', '.join(found[:LISTED])}{more}."


def _examples(rank: int) -> str:
    """Axes a binding might mean for an array of this rank."""
    return {2: "yx", 3: "zyx, cyx or iyx", 4: "czyx or izyx"}.get(rank, "none: this snippet reads 2 to 4 dimensions")


def _axes(meta: _Meta, axes: object) -> str:
    """The binding's `axes`, checked against the array."""
    if axes is None:
        raise ValueError(f"{meta.url}: param `axes` is missing. {meta.describe()}")
    text = str(axes)
    rank = len(meta.shape)
    if (len(text) != rank or any(a not in AXES + MASKS for a in text) or len(set(text)) != len(text)
            or not {"y", "x"} <= set(text) or {"c", MASKS} <= set(text)):
        raise ValueError(f"{meta.url}: axes {text!r} do not fit. {meta.describe()}")
    return text


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one array, got {len(src.urls)} urls")
    meta = _Meta(io, src.urls[0])
    stored = _ZipZarrArray(io, meta, _axes(meta, src.params.get("axes")))
    return _InstanceIds(stored) if MASKS in stored.axes else stored
