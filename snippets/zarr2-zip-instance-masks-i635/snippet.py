"""One plain (non-NGFF) Zarr v2 array whose store is a directory inside a zip, as stored or, with
`instance_masks`, a stack of per-object masks presented as one array of instance ids.

The url is `<zip url>::<array dir>` or `<zip url>::<array dir>/.zarray`, e.g. FISBe's
`fisbe_v1.0_completely.zip::completely/test/R54A09-20181019_64_H1.zarr/volumes/raw/.zarray` (czyx uint16) and
`…/volumes/gt_instances/.zarray` (one binary uint8 mask per neuron along the first axis). The array's chunks are
zip members `<array dir>/<i>.<j>.<k>` (or `<i>/<j>/<k>`); a chunk the zip has no member for was never written and
reads as `fill_value`. Nothing in such a store names its axes: they are czyx / zyx / yx by rank, or `params.axes`.

A request is what a host that limits them counts (Zenodo, per address), so a chunk is not always a request of its
own. A short member (SHORT) is cut out of a range read of the zip, which `io` keeps in blocks: the members beside
it come with it, and FISBe's whole `gt_instances` array (tens of KB of masks) is one or two requests. A longer
member (a raw chunk) is fetched alone, as its own bytes and no more, the members of one read side by side.
"""
import json
import struct
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from typing import BinaryIO, Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "zarr2-zip-instance-masks-i635"
AXES = "czyx"                                    # the axis names the harness knows
BY_RANK = {2: "yx", 3: "zyx", 4: "czyx"}         # the axes of an array that names none, in storage order
CACHE_BYTES = 256 << 20                          # decoded chunks kept, over every array this process has open
LISTED = 40                                      # arrays of the zip named in an error
SHORT = 128 << 10                                # a member of at most this many bytes is read from the zip by range
NEAR = 1 << 20                                   # short members this close in the zip are read in one request: the
                                                 # blocks `io` reads a range in, so nothing unneeded lies between
RUN = 64 << 20                                   # the longest such read, held in memory once
PARALLEL = 4                                     # long members fetched side by side: what `io` has in flight at once
BATCH = 16                                       # chunks of a read whose long members are held, stored, at once
SLACK = 256                                      # bytes allowed for a local header's extra field, not in the directory
Entry = tuple[int, int, int, int, int, int]      # header offset, stored size, size, CRC-32, method, flags of a member
DECODERS: dict[str, Callable[[bytes], bytes]] = {
    "zlib": zlib.decompress,
    "gzip": lambda b: zlib.decompress(b, 31),
    "blosc": lambda b: bytes(imagecodecs.blosc_decode(b)),
    "zstd": lambda b: bytes(imagecodecs.zstd_decode(b)),
}

_chunks: dict[tuple[str, str], np.ndarray] = {}  # (array url, chunk key) -> decoded chunk, least recently used first
_zips: dict[tuple[str, int], dict[str, Entry]] = {}     # (zip url, its size) -> its directory, read once a process


class _Meta:
    """`.zarray` of one array inside a zip, and its axes: the binding's, or the default of its rank."""

    def __init__(self, io: IO, url: str, axes: object):
        url = url.rstrip("/")
        self.url = url[:-len("/.zarray")] if url.endswith("/.zarray") else url
        self.zip_url, sep, self.prefix = self.url.partition("::")
        if not sep or not self.prefix:
            raise ValueError(f"{url}: the url must be <zip url>::<array dir> or <zip url>::<array dir>/.zarray, a "
                             "Zarr v2 array that is a directory of the zip")
        self.fh, self.directory = _directory(io, self.zip_url)
        if f"{self.prefix}/.zarray" not in self.directory:
            raise FileNotFoundError(f"{self.url}/.zarray is not a member of the zip: the url must name a Zarr v2 "
                                    f"array, not a group. {_offered(list(self.directory), self.prefix)}")
        meta = _json(io, f"{self.url}/.zarray")
        if meta.get("zarr_format") != 2:
            raise ValueError(f"{self.url}: zarr_format {meta.get('zarr_format')!r}, this snippet reads Zarr v2")
        self.shape = tuple(int(n) for n in meta["shape"])
        self.chunks = tuple(int(n) for n in meta["chunks"])
        if not self.shape or len(self.chunks) != len(self.shape) or min(self.chunks) < 1:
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
        self.axes = self._axes(axes)

    def _axes(self, given: object) -> str:
        what = f"{self.url}: shape {self.shape} with chunks {self.chunks}"
        how = (f"params.axes names them: one letter of c, z, y, x for each of the {len(self.shape)} dimensions, in "
               "storage order, each once, with y and x among them")
        if given is None:
            if len(self.shape) not in BY_RANK:
                raise ValueError(f"{what}: an array of {len(self.shape)} dimensions has no default axes "
                                 f"(2 is yx, 3 zyx, 4 czyx). {how}")
            return BY_RANK[len(self.shape)]
        axes = given.lower() if isinstance(given, str) else ""
        if (len(axes) != len(self.shape) or len(set(axes)) != len(axes) or not set(axes) <= set(AXES)
                or not {"y", "x"} <= set(axes)):
            raise ValueError(f"{what}: axes {given!r} do not fit. {how}")
        return axes


class _Stored:
    """The array as its chunks hold it: boxes of voxels, in storage order."""

    def __init__(self, io: IO, meta: _Meta):
        self._io, self._m = io, meta
        self._members: dict[str, Entry] | None = None    # the array's members in the zip, taken at the first chunk

    def _cells(self, lo: list[int], hi: list[int]) -> list[list[int]]:
        """The chunks under the voxels [lo, hi), as grid indexes."""
        spans = [range(l // c, (h - 1) // c + 1) for l, h, c in zip(lo, hi, self._m.chunks)]
        return [[s[i] for s, i in zip(spans, idx)] for idx in np.ndindex(*[len(s) for s in spans])]

    def _entry(self, cidx: list[int]) -> tuple[str, Entry | None]:
        """A chunk's key and its member of the zip, None when the zip has none."""
        if self._members is None:
            start = self._m.prefix + "/"
            self._members = {n[len(start):]: e for n, e in self._m.directory.items() if n.startswith(start)}
        key = self._m.separator.join(str(k) for k in cidx)
        return key, self._members.get(key)

    def _extent(self, key: str, entry: Entry) -> int:
        """Bytes from a member's local header that hold all of it, its extra field allowed for."""
        return 30 + len(f"{self._m.prefix}/{key}".encode()) + SLACK + entry[1]

    def gather(self, lo: list[int], hi: list[int]) -> None:
        """Have the short members under [lo, hi) that are not decoded yet read from the zip, those that lie within
        NEAR of each other in one read: `io` keeps what a range read brought, so each is then cut out of it with
        no request of its own. Nothing depends on this but the number of requests."""
        m, spans = self._m, []
        for cidx in self._cells(lo, hi):
            key, entry = self._entry(cidx)
            if entry is not None and _short(entry) and (m.url, key) not in _chunks:
                spans.append((entry[0], entry[0] + self._extent(key, entry)))
        spans.sort()
        run: list[tuple[int, int]] = []
        for span in spans + [None]:
            if run and (span is None or span[0] - run[-1][1] > NEAR or span[1] - run[0][0] > RUN):
                if len(run) > 1:                        # a member alone is read where it is decoded
                    m.fh.seek(run[0][0])
                    m.fh.read(max(end for _, end in run) - run[0][0])
                run = []
            if span is not None:
                run.append(span)

    def box(self, lo: list[int], hi: list[int], gather: bool = True) -> np.ndarray:
        """Voxels [lo, hi) of the array; chunks that were never written are fill_value."""
        m = self._m
        out = np.full([h - l for l, h in zip(lo, hi)], m.fill, m.stored.newbyteorder("="))
        if gather:
            self.gather(lo, hi)
        cells = self._cells(lo, hi)
        for at in range(0, len(cells), BATCH):
            staged = self._staged(cells[at:at + BATCH])
            for cidx in cells[at:at + BATCH]:
                self._place(out, cidx, self._chunk(cidx, staged), lo, hi)
        return out

    def _staged(self, cells: list[list[int]]) -> dict[str, bytes]:
        """The long members of `cells` that are not decoded yet, as the zip holds their bytes inflated: each a
        request of its own, PARALLEL of them at once."""
        keys = []
        for cidx in cells:
            key, entry = self._entry(cidx)
            if entry is not None and not _short(entry) and (self._m.url, key) not in _chunks:
                keys.append(key)
        if len(keys) < 2:
            return {}

        def member(key: str) -> bytes:
            return _member(self._io, f"{self._m.url}/{key}")

        with ThreadPoolExecutor(PARALLEL) as pool:
            return dict(zip(keys, pool.map(member, keys)))

    def _place(self, out: np.ndarray, cidx: list[int], chunk: np.ndarray | None, lo: list[int], hi: list[int]) -> None:
        """The part of a chunk that lies in [lo, hi), into `out`."""
        if chunk is None:
            return
        src, dst = [], []
        for k, c, l, h in zip(cidx, self._m.chunks, lo, hi):
            start, stop = max(l, k * c), min(h, (k + 1) * c)
            src.append(slice(start - k * c, stop - k * c))
            dst.append(slice(start - l, stop - l))
        out[tuple(dst)] = chunk[tuple(src)]

    def _chunk(self, cidx: list[int], staged: dict[str, bytes]) -> np.ndarray | None:
        """One decoded chunk (always the full chunk shape, as Zarr v2 stores it), or None when it was never written.
        `staged` holds the bytes of members fetched ahead."""
        m = self._m
        key, entry = self._entry(cidx)
        if entry is None:
            return None
        if (m.url, key) in _chunks:
            _chunks[m.url, key] = _chunks.pop((m.url, key))     # most recently used last
            return _chunks[m.url, key]
        if _short(entry):
            data = _cut(m.fh, f"{m.url}/{key}", entry, self._extent(key, entry))
        else:
            data = staged.pop(key) if key in staged else _member(self._io, f"{m.url}/{key}")
        if m.decode is not None:
            data = m.decode(data)
        if len(data) != int(np.prod(m.chunks)) * m.stored.itemsize:
            raise ValueError(f"{m.url}/{key}: {len(data)} bytes decoded, a {m.stored} chunk of {m.chunks} holds "
                             f"{int(np.prod(m.chunks)) * m.stored.itemsize}")
        chunk = np.frombuffer(data, m.stored).reshape(m.chunks, order=m.order)
        chunk = chunk.astype(m.stored.newbyteorder("="), copy=False)
        _chunks[m.url, key] = chunk
        while len(_chunks) > 1 and sum(c.nbytes for c in _chunks.values()) > CACHE_BYTES:
            del _chunks[next(iter(_chunks))]
        return chunk


class _ZipZarrArray:
    """The array as stored, or (`masks`) without its c axis: the id of the first mask along c that is set."""

    def __init__(self, io: IO, meta: _Meta, masks: bool):
        self._m, self._stored = meta, _Stored(io, meta)
        self._c: int | None = meta.axes.index("c") if masks else None    # the axis of masks, taken out
        keep = [i for i in range(len(meta.axes)) if i != self._c]
        self.axes = "".join(meta.axes[i] for i in keep)
        self.shape: tuple[int, ...] = tuple(meta.shape[i] for i in keep)
        self.dtype = np.dtype(np.min_scalar_type(meta.shape[self._c])) if masks else meta.stored.newbyteorder("=")
        size, chunk = dict(zip(meta.axes, meta.shape)), dict(zip(meta.axes, meta.chunks))
        self.access = "plane" if all(chunk[a] >= size[a] for a in "yx") else "chunk"
        self.voxel_size_nm: dict[str, float] | None = None      # a plain array states none
        self._grid = [meta.chunks[i] for i in keep]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sels = [region.get(a, slice(None)) for a in self.axes]
        picks = [range(n)[s] if isinstance(s, slice) else range(range(n)[s], range(n)[s] + 1)
                 for s, n in zip(sels, self.shape)]     # an int out of range raises IndexError, like numpy
        if any(len(p) == 0 for p in picks):
            block = np.empty([len(p) for p in picks], self.dtype)
        else:
            lo = [min(p[0], p[-1]) for p in picks]
            hi = [max(p[0], p[-1]) + 1 for p in picks]
            block = self._stored.box(lo, hi) if self._c is None else self._ids(lo, hi)
            for i, p in enumerate(picks):
                if p.step != 1:
                    block = np.take(block, np.asarray(p) - lo[i], axis=i)
        return block[tuple(slice(None) if isinstance(s, slice) else 0 for s in sels)]

    def _ids(self, lo: list[int], hi: list[int]) -> np.ndarray:
        """Instance ids of the voxels [lo, hi): 1 + the index of the first mask that is nonzero there, 0 where
        none is. Worked through one block of the chunk grid at a time, so that only that block's masks are held."""
        c, n = self._c, self._m.shape[self._c]
        out = np.zeros([h - l for l, h in zip(lo, hi)], self.dtype)
        spans = [range(l // g, (h - 1) // g + 1) for l, h, g in zip(lo, hi, self._grid)]
        if n:                                           # the masks' short members, with as few requests as they take
            self._stored.gather(lo[:c] + [0] + lo[c:], hi[:c] + [n] + hi[c:])
        for idx in np.ndindex(*[len(s) for s in spans]) if n else ():     # a store without a mask is all 0
            b_lo = [max(l, s[i] * g) for s, i, g, l in zip(spans, idx, self._grid, lo)]
            b_hi = [min(h, (s[i] + 1) * g) for s, i, g, h in zip(spans, idx, self._grid, hi)]
            masks = self._stored.box(b_lo[:c] + [0] + b_lo[c:], b_hi[:c] + [n] + b_hi[c:], gather=False) != 0
            ids = np.where(masks.any(axis=c), masks.argmax(axis=c) + 1, 0)   # argmax: the first mask that is set
            out[tuple(slice(a - l, b - l) for a, b, l in zip(b_lo, b_hi, lo))] = ids
        return out


def _member(io: IO, url: str) -> bytes:
    """The whole member, staged by `io`: one request for its header and its bytes, stored or deflated, and none
    when the dataset cache holds it."""
    return io.fetch(url).read_bytes()


def _directory(io: IO, zip_url: str) -> tuple[BinaryIO, dict[str, Entry]]:
    """The zip as a file read by range, and its members by name with where each lies. `io.list` gives the names
    alone; the offsets are what lets members that lie together be read together. Read once a process."""
    fh = io.open(zip_url)
    size = fh.seek(0, 2)
    if (zip_url, size) not in _zips:
        try:
            with zipfile.ZipFile(fh) as z:              # closing it leaves `fh` open
                _zips[zip_url, size] = {i.filename: (i.header_offset, i.compress_size, i.file_size, i.CRC,
                                                     i.compress_type, i.flag_bits) for i in z.infolist()}
        except zipfile.BadZipFile as e:
            raise ValueError(f"{zip_url} is not read as a zip: {e}") from e
        fh.seek(0)
    return fh, _zips[zip_url, size]


def _short(entry: Entry) -> bool:
    """Whether a member is cut out of a range read of the zip: a short one, stored or deflated, not encrypted.
    Any other is `io.fetch`'s, which reads it alone or says why it cannot."""
    return entry[1] <= SHORT and entry[4] in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) and not entry[5] & 1


def _cut(fh: BinaryIO, url: str, entry: Entry, extent: int) -> bytes:
    """A short member's bytes, inflated, from a range read of the zip at its local header; its size and CRC-32
    are checked against the directory's, as `io.fetch` checks a member it stages."""
    offset, stored, size, crc, method, _ = entry
    fh.seek(offset)
    head = fh.read(extent)
    if len(head) < 30 or head[:4] != b"PK\x03\x04":
        raise ValueError(f"{url}: no local file header at byte {offset} of the zip")
    start = 30 + sum(struct.unpack_from("<HH", head, 26))     # past the name and the extra field
    data = head[start:start + stored]
    if len(data) < stored:                              # an extra field longer than SLACK
        fh.seek(offset + start)
        data = fh.read(stored)
    if method == zipfile.ZIP_DEFLATED:
        data = zlib.decompressobj(-15).decompress(data, size + 1)
    if len(data) != size or zlib.crc32(data) != crc:
        raise ValueError(f"{url}: the member does not give the {size} bytes and the CRC-32 that the zip's "
                         "directory states for it")
    return data


def _json(io: IO, url: str) -> dict:
    doc = json.loads(_member(io, url))
    if not isinstance(doc, dict):
        raise ValueError(f"{url} is not a JSON object")
    return doc


def _offered(names: list[str], prefix: str) -> str:
    """What the zip holds instead of the array asked for: its Zarr v2 arrays, those under `prefix` when it is a
    group of some."""
    arrays = sorted(n[:-len("/.zarray")] for n in names if n.endswith("/.zarray"))
    inside = [a for a in arrays if a.startswith(prefix + "/")]
    if f"{prefix}/zarr.json" in names:
        return "It holds a zarr.json there: a Zarr v3 store, which this snippet does not read."
    if not arrays:
        return "The zip holds no Zarr v2 array (no member named .zarray)."
    where = f"under {prefix}/" if inside else "in the zip"
    shown = inside or arrays
    more = f", and {len(shown) - LISTED} more" if len(shown) > LISTED else ""
    return f"The {len(shown)} Zarr v2 arrays {where}: {', '.join(shown[:LISTED])}{more}."


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one array, got {len(src.urls)} urls: each array of a zip is a binding "
                         "entry of its own")
    meta = _Meta(io, src.urls[0], src.params.get("axes"))
    masks = src.params.get("instance_masks", False)
    if not isinstance(masks, bool):
        raise ValueError(f"{meta.url}: instance_masks {masks!r} is not true or false")
    if masks and "c" not in meta.axes:
        raise ValueError(f"{meta.url}: instance_masks needs the axis that counts the masks, named c in axes; the "
                         f"array is {meta.axes} {meta.shape}. Give params.axes with c for that dimension, or bind "
                         "an array that already holds ids without instance_masks")
    if masks and meta.stored.kind not in "biu":
        raise ValueError(f"{meta.url}: instance_masks reads bool or integer masks, the array is {meta.stored}")
    return _ZipZarrArray(io, meta, masks)
