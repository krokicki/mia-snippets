"""One N5 dataset whose `attributes.json` and chunk files are members of a gzip-compressed tar archive, at one
index of its time axis: a `tzyx` dataset is presented as `zyx`.

A tar.gz has no index and cannot be read by range, and nothing says where in it the dataset's `attributes.json`
lies (in the archive this was written for it is the last member, behind every chunk). Opening an array therefore
needs every byte of the archive, so the first array opened on it stages it whole with `io.fetch` (once: the
dataset cache keeps it, at no bytes for the next job) and inflates it once from its first byte to its end. The
pass keeps no pixel: only where each member lies in the inflated stream, the `attributes.json` members, and a
copy of the inflater's state every MARK compressed bytes. A chunk is then read by resuming the nearest state
before it, so a read costs the chunks its region touches and no second pass. The index is kept for the process:
every array bound to the archive, one per timepoint, shares the one pass.
"""
import bisect
import bz2
import json
import lzma
import posixpath
import struct
import tarfile
import zlib
from typing import Any, BinaryIO

import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

GZIP = b"\x1f\x8b"
MARK = 16 << 20             # compressed bytes between two kept inflater states (about 42 KB each)
BLOCK = 1 << 20             # compressed bytes inflated at a time when one member is read again
MAX_META = 1 << 20          # an attributes.json, a pax header or a long name larger than this is not kept
MAX_CHUNK = 1 << 30         # a larger chunk member is not one this snippet should hold in memory
CACHE_BYTES = 256 << 20     # decoded blocks kept per array (most recently used)
STORED_AXES = "tczyx"       # letters params.axes may use; t is taken by params.t
DEFAULT_AXES = {2: "yx", 3: "zyx"}      # what a dataset of this rank is read as without params.axes
DTYPES = ("uint8", "uint16", "uint32", "uint64", "int8", "int16", "int32", "int64", "float32", "float64")
COMPRESSIONS = ("raw", "gzip", "bzip2", "xz")
REGULAR = (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.CONTTYPE)
NAMED_BY = (tarfile.GNUTYPE_LONGNAME, tarfile.XHDTYPE, tarfile.SOLARIS_XHDTYPE)     # carry the next member's name
SKIPPED = (tarfile.GNUTYPE_LONGLINK, tarfile.XGLTYPE)
Inflate = Any               # zlib's decompression object, whose type has no public name


def _name(name: str) -> str:
    """A member name as it is compared: `./a.n5/raw/` and `a.n5/raw` are one."""
    return posixpath.normpath(name)


class _Inflater:
    """The inflated stream of a gzip file (of several gzip members, if it is that) from a compressed offset on."""

    def __init__(self, fh: BinaryIO, where: str, at: int = 0, state: Inflate = None):
        self._fh, self._where = fh, where
        self.at = at                    # compressed bytes consumed
        self.state: Inflate = state if state is not None else zlib.decompressobj(31)
        self._started = state is not None       # self.state has been fed something
        self._members = 0               # gzip members that ended in this run
        self.ended = False              # the file's last gzip member has ended

    def step(self, n: int) -> bytes | None:
        """What the next n compressed bytes inflate to, all of them consumed; None at the end of the file."""
        if self.ended:
            return None
        self._fh.seek(self.at)
        data = self._fh.read(n)
        last = len(data) < n            # the file ends with these bytes
        self.at += len(data)
        if not data and self._started:
            raise ValueError(f"{self._where}: the gzip stream is cut off after {self.at} bytes")
        out = []
        while data:
            if self._members and not self._started and not data.strip(b"\0"):
                data = b""              # padding behind the last gzip member
                break
            try:
                out.append(self.state.decompress(data))
            except zlib.error as e:
                raise ValueError(f"{self._where}: not a gzip stream near byte {self.at - len(data)}: {e}") from None
            self._started = True
            if not self.state.eof:
                break
            data, self.state = self.state.unused_data, zlib.decompressobj(31)   # the next gzip member, if any
            self._members, self._started = self._members + 1, False
        if not data and not self._started and last:
            self.ended = True           # the file's bytes are used up at the end of a gzip member
            return b"".join(out) if out else None
        return b"".join(out)


class _Archive:
    """Where every regular member of a tar.gz lies in its inflated stream, from one pass over it."""

    def __init__(self, io: IO, url: str):
        self.io, self.url = io, url
        self._fh: BinaryIO = open(io.fetch(url), "rb")      # every byte of it is needed: see the module's docstring
        self.members: dict[str, tuple[int, int]] = {}   # name -> (offset of its data in the inflated stream, size)
        self.meta: dict[str, bytes] = {}                # the attributes.json members, by name
        self._marks: list[tuple[int, int, Inflate]] = []    # (inflated offset, compressed offset, inflater state)
        self._scan()

    def _scan(self) -> None:
        run = _Inflater(self._fh, self.url)
        at = 0                              # inflated offset of the next byte the inflater gives
        carry = b""                         # the inflated bytes before `at` that the next item starts in
        want, take = 0, tarfile.BLOCKSIZE   # the next item to look at: its inflated offset and length
        item: tuple[str, str, int] | None = None    # None: a tar header; else (kind, name, offset behind the member)
        override: dict[str, str] = {}       # what a long-name or pax member said about the member after it
        end = 0                             # where the data of the last member ends
        while True:
            self._marks.append((at, run.at, run.state.copy()))
            out = run.step(MARK)
            if out is None:
                break
            data, lo = (carry + out, at - len(carry)) if carry else (out, at)
            at += len(out)
            while want + take <= at:
                block = data[want - lo:want - lo + take]
                if item is not None:
                    kind, name, after = item
                    if kind == "meta":
                        self.meta[name] = block
                    elif kind == "pax":
                        override.update(_pax(block))
                    else:
                        override["path"] = block.rstrip(b"\0").decode("utf-8", "surrogateescape")
                    want, take, item = after, tarfile.BLOCKSIZE, None
                    continue
                if not block.strip(b"\0"):
                    want += tarfile.BLOCKSIZE       # the end-of-archive blocks and their padding
                    continue
                try:
                    info = tarfile.TarInfo.frombuf(block, "utf-8", "surrogateescape")
                except tarfile.TarError as e:
                    raise ValueError(f"{self.url}: not a tar archive at inflated byte {want}: {e}") from None
                name, size = "", info.size
                if info.type not in NAMED_BY + SKIPPED:
                    name, size = _name(override.get("path", info.name)), int(override.get("size", size))
                    override = {}
                body = want + tarfile.BLOCKSIZE
                after = body + -(-size // tarfile.BLOCKSIZE) * tarfile.BLOCKSIZE
                end = body + size
                if info.type in NAMED_BY:
                    if size > MAX_META:
                        raise ValueError(f"{self.url}: a tar name header of {size} bytes at inflated byte {want}")
                    kind = "name" if info.type == tarfile.GNUTYPE_LONGNAME else "pax"
                    want, take, item = body, size, (kind, name, after)
                elif info.type in REGULAR:
                    self.members[name] = (body, size)
                    if posixpath.basename(name) == "attributes.json" and size <= MAX_META:
                        want, take, item = body, size, ("meta", name, after)
                    else:
                        want = after
                else:
                    want = after        # directories and links; a GNU long link name; a pax global header
            carry = data[want - lo:] if want < at else b""
        if end > at:
            raise ValueError(f"{self.url}: the archive ends at inflated byte {at}, inside a member that ends at {end}")
        if not self.members:
            raise ValueError(f"{self.url}: a gzip file that holds no tar member")

    def read(self, name: str) -> bytes:
        """The bytes of one member, inflated from the nearest kept state before it."""
        start, size = self.members[name]
        if size > MAX_CHUNK:
            raise ValueError(f"{self.url}: member {name!r} is {size} bytes, more than the {MAX_CHUNK} this snippet "
                             "holds in memory")
        at, compressed, state = self._marks[bisect.bisect_right(self._marks, start, key=lambda m: m[0]) - 1]
        run = _Inflater(self._fh, self.url, compressed, state.copy())
        parts, have = [], 0
        while have < size:
            out = run.step(BLOCK)
            if out is None:
                raise ValueError(f"{self.url}: member {name!r} is cut off")
            if at + len(out) > start:
                parts.append(out[max(0, start - at):start - at + size])
                have += len(parts[-1])
            at += len(out)
        return b"".join(parts)


def _pax(block: bytes) -> dict[str, str]:
    """The `path` and `size` records of a pax extended header (`<length> <key>=<value>\\n`, one after another)."""
    found, at = {}, 0
    while at < len(block) and block[at:at + 1].isdigit():
        length = int(block[at:block.index(b" ", at)])
        key, _, value = block[block.index(b" ", at) + 1:at + length - 1].partition(b"=")
        if key in (b"path", b"size"):
            found[key.decode()] = value.decode("utf-8", "surrogateescape")
        at += length
    return found


_ARCHIVES: dict[str, _Archive] = {}     # by url: the arrays of one binding, one per timepoint, share one pass


def _archive(io: IO, url: str) -> _Archive:
    known = _ARCHIVES.get(url)
    if known is None or known.io is not io:
        known = _ARCHIVES[url] = _Archive(io, url)
    return known


def _datasets(archive: _Archive) -> dict[str, dict]:
    """The N5 datasets of the archive: each directory whose attributes.json names `dimensions`."""
    found = {}
    for name, body in archive.meta.items():
        try:
            doc = json.loads(body)
        except ValueError as e:
            raise ValueError(f"{archive.url} member {name}: not JSON: {e}") from None
        if isinstance(doc, dict) and "dimensions" in doc:
            found[posixpath.dirname(name) or "."] = doc
    return found


def _offer(datasets: dict[str, dict]) -> str:
    return "; ".join(f"{path!r} (dimensions {doc.get('dimensions')}, {doc.get('dataType')})"
                     for path, doc in sorted(datasets.items())) or "none"


class _Timepoint:
    """One N5 dataset with its time axis, if it has one, fixed at one index."""

    def __init__(self, archive: _Archive, dataset: str | None, axes: str | None, t: int | None):
        self._archive = archive
        datasets = _datasets(archive)
        if dataset is None:
            if len(datasets) != 1:
                raise ValueError(f"{archive.url} holds {len(datasets)} N5 datasets; set params.dataset to one of: "
                                 f"{_offer(datasets)}")
            dataset = next(iter(datasets))
        elif _name(dataset) not in datasets:
            raise ValueError(f"{archive.url} has no N5 dataset {dataset!r} (a directory whose attributes.json names "
                             f"dimensions); it holds: {_offer(datasets)}")
        self._path = _name(dataset)
        self._where = where = f"{archive.url} dataset {self._path}"
        doc = datasets[self._path]
        dims, block = doc.get("dimensions"), doc.get("blockSize")
        if not (_sizes(dims) and _sizes(block) and len(block) == len(dims)):
            raise ValueError(f"{where}: dimensions {dims!r} with blockSize {block!r}")
        if doc.get("dataType") not in DTYPES:
            raise ValueError(f"{where}: dataType {doc.get('dataType')!r} is not one of {DTYPES}")
        compression = doc.get("compression")
        kind = compression.get("type") if isinstance(compression, dict) else doc.get("compressionType")   # N5 1.x
        if kind not in COMPRESSIONS:
            raise ValueError(f"{where}: compression {compression!r} is not one of {COMPRESSIONS}")
        self._compression: str = kind
        # N5 counts its first dimension fastest: the array in numpy (C) order has the dimensions reversed
        self._shape: tuple[int, ...] = tuple(reversed(dims))
        self._chunks: tuple[int, ...] = tuple(reversed(block))
        self._stored = np.dtype(doc["dataType"]).newbyteorder(">")     # N5 chunks are big-endian
        described = f"shape {self._shape} in numpy order (N5 dimensions {dims}, the first fastest)"
        if axes is None:
            if len(dims) not in DEFAULT_AXES:
                raise ValueError(f"{where} has rank {len(dims)}, {described}, and N5 names no axes: set params.axes "
                                 f"to one letter of {STORED_AXES} per entry of the shape, e.g. 'tzyx' or 'czyx'")
            axes = DEFAULT_AXES[len(dims)]
        if len(axes) != len(dims) or len(set(axes)) != len(axes) or not set(axes) <= set(STORED_AXES) \
                or not {"y", "x"} <= set(axes):
            raise ValueError(f"params.axes {axes!r} does not give {where}, {described}, one distinct letter of "
                             f"{STORED_AXES} per entry of the shape, y and x among them")
        self._axes = axes
        self._t: int | None = None      # the index read on the stored time axis
        if "t" in axes:
            n = self._shape[axes.index("t")]
            if t is None:
                if n != 1:
                    raise ValueError(f"{where} has {n} timepoints ({axes} {self._shape}); set params.t (0..{n - 1}, "
                                     "the same on a raw and its labels, with a reason in the binding)")
                t = 0
            if not 0 <= t < n:
                raise ValueError(f"params.t {t} is outside the {n} timepoints of {where} ({axes} {self._shape})")
            self._t = t
        elif t is not None:
            raise ValueError(f"params.t {t} given, but {where} has no time axis ({axes} {self._shape})")
        self.axes = axes.replace("t", "")
        self.shape: tuple[int, ...] = tuple(n for a, n in zip(axes, self._shape) if a != "t")
        self.dtype = self._stored.newbyteorder("=")
        self.voxel_size_nm = None       # N5 defines no unit; a `resolution` attribute is a ratio in pixels
        self.access = "chunk"
        self._cache: dict[tuple[int, ...], np.ndarray | None] = {}    # decoded blocks at t, oldest first

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"region keys {unknown} are not axes of this array ({self.axes})")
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
        """Voxels [lo, hi) of the presented array."""
        chunks = [c for a, c in zip(self._axes, self._chunks) if a != "t"]
        out = np.zeros([h - l for l, h in zip(lo, hi)], self.dtype)     # a chunk that was never written is zeros
        spans = [range(l // c, (h - 1) // c + 1) for l, h, c in zip(lo, hi, chunks)]
        for idx in np.ndindex(*[len(s) for s in spans]):
            cidx = tuple(s[i] for s, i in zip(spans, idx))
            block = self._block(cidx)
            if block is None:
                continue
            src, dst = [], []
            for k, c, l, h in zip(cidx, chunks, lo, hi):
                start, stop = max(l, k * c), min(h, (k + 1) * c)
                src.append(slice(start - k * c, stop - k * c))
                dst.append(slice(start - l, stop - l))
            out[tuple(dst)] = block[tuple(src)]
        return out

    def _block(self, cidx: tuple[int, ...]) -> np.ndarray | None:
        """One chunk's voxels at the timepoint, over the presented axes, or None when it was never written."""
        if cidx in self._cache:
            self._cache[cidx] = self._cache.pop(cidx)       # most recently used last
            return self._cache[cidx]
        grid, at = list(cidx), None     # the chunk's position in the stored grid, and t's index inside the chunk
        if self._t is not None:
            i = self._axes.index("t")
            grid.insert(i, self._t // self._chunks[i])
            at = self._t % self._chunks[i]
        # N5 names a chunk by its grid position, first dimension first: the reverse of numpy order
        name = _name(posixpath.join(self._path, *(str(k) for k in reversed(grid))))
        block = self._decode(name, grid, at) if name in self._archive.members else None
        self._cache[cidx] = block
        while len(self._cache) > 1 and sum(b.nbytes for b in self._cache.values() if b is not None) > CACHE_BYTES:
            del self._cache[next(iter(self._cache))]
        return block

    def _decode(self, name: str, grid: list[int], at: int | None) -> np.ndarray:
        where = f"{self._archive.url} member {name}"
        data = self._archive.read(name)
        rank = len(self._shape)
        if len(data) < 4 + 4 * rank:
            raise ValueError(f"{where}: {len(data)} bytes are no N5 chunk of rank {rank}")
        mode, held = struct.unpack_from(">HH", data)
        if mode != 0 or held != rank:
            raise ValueError(f"{where}: N5 chunk header with mode {mode} and {held} dimensions; this snippet reads "
                             f"the default mode (0) of a rank {rank} dataset")
        # the header gives the voxels the chunk holds: a chunk at the array's edge may be written cut to it or whole
        shape = tuple(reversed(struct.unpack_from(f">{rank}I", data, 4)))
        needed = tuple(min(c, n - k * c) for c, n, k in zip(self._chunks, self._shape, grid))
        if any(s > c or s < n for s, c, n in zip(shape, self._chunks, needed)):
            raise ValueError(f"{where}: the chunk holds {shape} voxels (numpy order); the dataset's blockSize is "
                             f"{self._chunks} and the array needs {needed} of this chunk")
        size, payload = int(np.prod(shape)) * self._stored.itemsize, data[4 + 4 * rank:]
        first, count = 0, size      # the bytes of the chunk that hold the timepoint
        if at is not None and self._axes[0] == "t":
            count = size // shape[0]
            first = at * count
        if self._compression == "gzip":     # gzip, or zlib with useZlib; inflated no further than the timepoint
            raw, expected = zlib.decompressobj(47).decompress(payload, first + count), first + count
        else:
            raw, expected = {"raw": bytes, "bzip2": bz2.decompress, "xz": lzma.decompress}[self._compression](payload), size
        if len(raw) != expected:
            raise ValueError(f"{where}: {len(raw)} bytes decoded, a {self._stored.name} chunk of {shape} holds {size}")
        if at is not None and self._axes[0] == "t":
            block = np.frombuffer(raw, self._stored, count // self._stored.itemsize, first).reshape(shape[1:])
        else:
            block = np.frombuffer(raw, self._stored, size // self._stored.itemsize).reshape(shape)
            if at is not None:
                block = block.take(at, axis=self._axes.index("t"))
        return block.astype(self.dtype)     # native byte order, and a copy: the decoded chunk is not kept


def _sizes(value: object) -> bool:
    return isinstance(value, list) and len(value) > 0 and all(
        isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in value)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"n5-targz-timepoint reads one dataset of one archive, got {len(src.urls)} urls")
    dataset, axes, t = (src.params.get(k) for k in ("dataset", "axes", "t"))
    if dataset is not None and not isinstance(dataset, str):
        raise ValueError(f"params.dataset must be the dataset's directory in the archive, got {dataset!r}")
    if axes is not None and not isinstance(axes, str):
        raise ValueError(f"params.axes must be a string of axis letters, got {axes!r}")
    if t is not None and (isinstance(t, bool) or not isinstance(t, int)):
        raise ValueError(f"params.t must be an integer index on the time axis, got {t!r}")
    return _Timepoint(_archive(io, src.urls[0]), dataset, axes, t)
