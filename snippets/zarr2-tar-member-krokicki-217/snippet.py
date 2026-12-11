"""One Zarr v2 array that is a directory inside a plain (uncompressed) tar at an HTTP(S) URL: a tar of Zarr
stores, one member per chunk (`data.tar` holding `data/epi/volume_1.zarr/raw/.zarray`, `.../raw/3.2.5`, ...).

The URL is the tar's own and `params.array` is the array's directory in it. A tar has no index: a member is found
by walking the member headers from the tar's first byte. The walk is made once per tar and process, shared by
every array opened from it, and goes only as far as the lookups so far needed: it stops at the member asked for and
goes on from there for the next one. What it has passed stays known ({name: offset, length}), so a chunk is then
one read at its offset in the tar. That a member is *absent* (an unwritten chunk, which reads as `fill_value`, or
a wrong `params.array`) is known only at the tar's end.

`.zattrs` `voxel_size` (or `resolution`) and `offset` are the funlib.persistence / daisy / gunpowder attributes:
world units (nm), one number per *spatial* dimension. With `params.grid` the array is presented on the voxel grid
of another array of the same tar, at the index the two offsets put it: a label that is an offset crop of its raw
(one annotated section of a volume) then has the raw's zyx shape.
"""
import itertools
import json
import tarfile
import threading
import zlib
from typing import BinaryIO, Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "zarr2-tar-member-krokicki-217"
DEFAULT_AXES = {2: "yx", 3: "zyx", 4: "czyx"}   # by array rank, unless params.axes says otherwise
SPATIAL = "zyx"
NANOMETRE = {"nm", "nanometer", "nanometers", "nanometre", "nanometres"}
CACHE_BYTES = 1 << 30                            # decoded chunks kept, over all arrays this module has open
BLOCK = 1 << 20                                  # io caches range reads in blocks of this size
WINDOW = 32 << 20                                # the most the header walk asks io for at once: four 8 MiB requests
SHOWN = 100                                      # arrays an error lists
DECODERS: dict[str, Callable[[bytes], bytes]] = {
    "zlib": zlib.decompress,
    "gzip": lambda b: zlib.decompress(b, 31),
    "blosc": imagecodecs.blosc_decode,
    "zstd": imagecodecs.zstd_decode,
}

_serial = itertools.count()                          # one number per opened array: its keys in _cache
_cache: dict[tuple[int, str], np.ndarray] = {}       # decoded chunks of every open array, least recently used first
_tars: dict[tuple[int, str], "_Tar"] = {}            # (id of the job's io, tar url) -> its member index, one per tar


class _Scan:
    """The tar's bytes as the header walk reads them: 512 bytes at a time, served from a window that is read
    through `io` in one piece. The windows grow from one of io's blocks to WINDOW, so a member near the tar's start
    costs little and a long walk is few, large reads; a member longer than the window is stepped over unread."""

    def __init__(self, base: BinaryIO, size: int, url: str) -> None:
        self._base, self._size, self._url = base, size, url
        self._pos, self._at, self._buf, self._next = 0, 0, b"", BLOCK

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        self._pos = pos + (0, self._pos, self._size)[whence]
        return self._pos

    def read(self, n: int = -1) -> bytes:
        end = self._size if n is None or n < 0 else min(self._size, self._pos + n)
        if end <= self._pos:
            return b""
        if not (self._at <= self._pos and end <= self._at + len(self._buf)):
            start = self._pos // BLOCK * BLOCK
            stop = min(self._size, max(start + self._next, -(-end // BLOCK) * BLOCK))
            self._base.seek(start)
            self._buf, self._at = self._base.read(stop - start), start
            if len(self._buf) != stop - start:
                raise OSError(f"{self._url}: {stop - start} bytes at {start} read back as {len(self._buf)}")
            self._next = min(self._next * 2, WINDOW)
        data = self._buf[self._pos - self._at:end - self._at]
        self._pos = end
        return data


class _Tar:
    """The regular members of one plain tar, {name: (offset of its bytes, their length)}, as far as its headers have
    been walked. A name written twice is its first entry; `._*` members (the AppleDouble files macOS tar writes
    beside each file) are not members of the store and are left out."""

    def __init__(self, io: IO, url: str) -> None:
        self.io, self.url = io, url             # io is held so that its id stays this job's
        try:
            self._base: BinaryIO = io.open(url)
        except NeedsFetch:                      # a server that states no length: the tar whole, once
            self._base = open(io.fetch(url), "rb")
        self.size = self._base.seek(0, 2)
        self._scan = _Scan(self._base, self.size, url)
        self._tar: tarfile.TarFile | None = None
        self._files: dict[str, tuple[int, int]] = {}
        self._done = False                      # the walk has reached the tar's end
        self._error: ValueError | None = None   # what stopped the walk for good
        self._lock = threading.Lock()

    def _walk(self, until: str | None) -> None:
        """Read member headers, in archive order, until `until` is known or the tar ends."""
        while not self._done and (until is None or until not in self._files):
            if self._error is not None:
                raise self._error
            try:
                if self._tar is None:
                    self._tar = tarfile.open(fileobj=self._scan, mode="r:")    # reads the first header
                m = self._tar.next()
                if m is None:                   # tarfile ends without a word at a header it cannot read
                    self._scan.seek(self._tar.offset)
                    if self._scan.read(1024).strip(b"\0"):
                        raise tarfile.ReadError(f"no member header at byte {self._tar.offset}, after "
                                                f"{len(self._files)} files: the tar is cut off or damaged")
                    self._done = True
                    return
                self._tar.members.clear()       # tarfile keeps every header it has read; the index keeps what is used
                if not m.isreg() or m.issparse():
                    continue
                name = m.name.removeprefix("./")
                if name.rpartition("/")[2].startswith("._"):
                    continue
                if m.offset_data + m.size > self.size:
                    raise tarfile.ReadError(f"member {name!r} ends at byte {m.offset_data + m.size} of "
                                            f"{self.size}: the tar is cut off")
                self._files.setdefault(name, (m.offset_data, m.size))
            except (tarfile.TarError, EOFError) as e:
                at = self._tar.offset if self._tar is not None else 0
                self._scan.seek(0)
                self._error = ValueError(
                    f"{self.url} is not read as a plain tar ({e}; at byte {at} of {self.size}, {len(self._files)} "
                    f"files read before it; it starts {self._scan.read(8)!r}): {NAME} reads a whole, uncompressed "
                    "tar; a tar.gz or a zip needs another snippet")
                raise self._error from None

    def read(self, name: str) -> bytes | None:
        """The bytes of member `name`, or None when the tar, walked to its end, has no such member."""
        with self._lock:
            self._walk(name)
            if name not in self._files:
                return None
            offset, size = self._files[name]
            self._base.seek(offset)
            data = self._base.read(size)
        if len(data) != size:
            raise OSError(f"member {name!r} of {self.url}: {size} bytes at {offset} read back as {len(data)}")
        return data

    def names(self) -> list[str]:
        """Every regular member's name, which takes the walk to the tar's end."""
        with self._lock:
            self._walk(None)
            return list(self._files)


class _Meta:
    """`.zarray` and `.zattrs` of one array directory of the tar."""

    def __init__(self, tar: _Tar, path: object, param: str):
        if not isinstance(path, str):
            raise ValueError(f"params.{param} must be the path of a Zarr v2 array directory inside the tar, got "
                             f"{path!r}; {_offers(tar)}")
        self.tar = tar
        self.path = _array_path(path)
        data = tar.read(self.member(".zarray"))
        if data is None:
            raise ValueError(f"params.{param} {path!r}: {tar.url} has no member {self.member('.zarray')!r}, so it "
                             f"is not a Zarr v2 array directory of this tar (a group, a store's root and a Zarr v3 "
                             f"array are not); {_offers(tar)}")
        meta = _json(data, self.where(".zarray"))
        if meta.get("zarr_format") != 2:
            raise ValueError(f"{self.where()}: zarr_format {meta.get('zarr_format')!r}, this snippet reads Zarr v2")
        try:
            self.shape = tuple(int(n) for n in meta["shape"])
            self.chunks = tuple(int(n) for n in meta["chunks"])
            self.stored = np.dtype(meta["dtype"])       # as in the chunks, byte order included
        except (KeyError, TypeError, ValueError) as e:
            raise ValueError(f"{self.where('.zarray')}: shape, chunks or dtype not read ({type(e).__name__}: {e})") \
                from None
        if not self.shape or len(self.chunks) != len(self.shape) or min(self.chunks) < 1 or min(self.shape) < 0:
            raise ValueError(f"{self.where()}: shape {self.shape} with chunks {self.chunks}")
        if self.stored.kind not in "biuf":
            raise ValueError(f"{self.where()}: dtype {meta['dtype']!r} is not a plain bool, integer or float type")
        if meta.get("filters"):
            raise ValueError(f"{self.where()}: filters {meta['filters']!r} are not supported")
        compressor = meta.get("compressor")
        if compressor is not None and compressor.get("id") not in DECODERS:
            raise ValueError(f"{self.where()}: compressor {compressor.get('id')!r} is not one of {sorted(DECODERS)}")
        self.decode: Callable[[bytes], bytes] | None = DECODERS[compressor["id"]] if compressor else None
        self.order: str = meta.get("order", "C")
        if self.order not in ("C", "F"):
            raise ValueError(f"{self.where()}: order {self.order!r}")
        self.separator: str = meta.get("dimension_separator") or "."
        fill = meta.get("fill_value")
        self.fill = np.zeros((), self.stored.newbyteorder("="))[()] if fill is None else \
            np.array(float(fill) if isinstance(fill, str) else fill).astype(self.stored.newbyteorder("="))[()]
        data = tar.read(self.member(".zattrs"))     # an array without one is known to have none at the tar's end
        attrs = _json(data, self.where(".zattrs")) if data is not None else {}
        # what the file says about its grid, as found: quoted in every error about it
        self.attrs = {k: attrs[k] for k in ("axis_names", "resolution", "voxel_size", "offset", "units") if k in attrs}
        rank, names = len(self.shape), attrs.get("axis_names")
        res, vox = _per_dim(attrs.get("resolution"), rank, names), _per_dim(attrs.get("voxel_size"), rank, names)
        # the two names of one thing (daisy wrote `resolution`, funlib.persistence writes `voxel_size`); a file whose
        # two disagree says nothing this reader can rely on
        self.resolution = None if res is not None and vox is not None and res != vox else res or vox
        self.offset = _per_dim(attrs.get("offset"), rank, names)
        units = attrs.get("units")
        self.nanometres = not isinstance(units, list) or all(
            u is None or (isinstance(u, str) and (u.strip() == "" or u.strip().lower() in NANOMETRE)) for u in units)

    def member(self, key: str) -> str:
        return f"{self.path}/{key}" if self.path else key

    def where(self, key: str = "") -> str:
        return f"{self.tar.url} member {self.member(key) if key else self.path or '.'}"

    def on(self, axes: str, values: tuple[float | None, ...] | None) -> dict[str, float]:
        """`values` (one per dimension, None where the file gives none) by spatial axis letter."""
        return {a: v for a, v in zip(axes, values or ()) if a in SPATIAL and v is not None}

    def says(self) -> str:
        return f"{self.path or '.'} (shape {list(self.shape)}, .zattrs {json.dumps(self.attrs)})"


class _ZarrArray:
    def __init__(self, meta: _Meta, axes: str, grid: tuple[_Meta, str] | None):
        self._m = meta
        self._id = next(_serial)
        self.axes = axes
        self.dtype = meta.stored.newbyteorder("=")
        self.access = "chunk"
        self._shift = (0,) * len(meta.shape)        # index of this array's voxel 0 on the presented grid
        self.shape: tuple[int, ...] = meta.shape
        if grid is not None:
            self._shift, self.shape = _placement(meta, axes, *grid)
        res = meta.on(axes, meta.resolution)
        spatial = [a for a in axes if a in SPATIAL]
        known = meta.nanometres and all(res.get(a, 0) > 0 for a in spatial)
        self.voxel_size_nm: dict[str, float] | None = {a: res[a] for a in spatial} if known else None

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
        """Voxels [lo, hi) of the presented grid; whatever lies outside the stored array is fill_value."""
        m = self._m
        out = np.full([h - l for l, h in zip(lo, hi)], m.fill, self.dtype)
        # the same box in the stored array's own index, clipped to its extent
        a_lo = [max(l - s, 0) for l, s in zip(lo, self._shift)]
        a_hi = [min(h - s, n) for h, s, n in zip(hi, self._shift, m.shape)]
        if any(h <= l for l, h in zip(a_lo, a_hi)):
            return out
        spans = [range(l // c, (h - 1) // c + 1) for l, h, c in zip(a_lo, a_hi, m.chunks)]
        for idx in np.ndindex(*[len(s) for s in spans]):
            cidx = [s[i] for s, i in zip(spans, idx)]
            chunk = self._chunk(cidx)
            if chunk is None:
                continue
            src, dst = [], []
            for k, c, l, h, s, o in zip(cidx, m.chunks, a_lo, a_hi, self._shift, lo):
                start, stop = max(l, k * c), min(h, (k + 1) * c)        # in the stored array's index
                src.append(slice(start - k * c, stop - k * c))
                dst.append(slice(start + s - o, stop + s - o))
            out[tuple(dst)] = chunk[tuple(src)]
        return out

    def _chunk(self, cidx: list[int]) -> np.ndarray | None:
        """One decoded chunk (always the full chunk shape, as Zarr v2 stores it), or None when it was never written."""
        m = self._m
        key = m.separator.join(str(k) for k in cidx)
        if (self._id, key) in _cache:
            _cache[self._id, key] = _cache.pop((self._id, key))     # most recently used last
            return _cache[self._id, key]
        data = m.tar.read(m.member(key))
        if data is None:
            return None
        if m.decode is not None:
            try:
                data = m.decode(data)
            except Exception as e:
                raise ValueError(f"{m.where(key)}: its {len(data)} bytes are not decoded as "
                                 f"the .zarray's compressor ({type(e).__name__}: {e})") from None
        size = int(np.prod(m.chunks)) * m.stored.itemsize
        if len(data) != size:
            raise ValueError(f"{m.where(key)}: {len(data)} bytes decoded, a {m.stored} chunk of {m.chunks} holds "
                             f"{size}")
        chunk = np.frombuffer(data, m.stored).reshape(m.chunks, order=m.order).astype(self.dtype, copy=False)
        _cache[self._id, key] = chunk
        while len(_cache) > 1 and sum(c.nbytes for c in _cache.values()) > CACHE_BYTES:
            del _cache[next(iter(_cache))]
        return chunk


def _array_path(path: str) -> str:
    """An array directory's member-name prefix, from its path as a binding may write it: `./` and slashes around
    it and a trailing `.zarray` aside; `.` or an empty path is the tar's root."""
    path = path.strip().removeprefix("./").strip("/")
    if path == ".zarray" or path.endswith("/.zarray"):
        path = path[:-len(".zarray")].rstrip("/")
    return "" if path == "." else path


def _json(data: bytes, where: str) -> dict:
    try:
        doc = json.loads(data)
    except ValueError as e:
        raise ValueError(f"{where} is not JSON ({e}); it starts {data[:16]!r}") from None
    if not isinstance(doc, dict):
        raise ValueError(f"{where} is not a JSON object")
    return doc


def _offers(tar: _Tar) -> str:
    """What the tar holds, for an error: every Zarr v2 array directory in it with its dtype and shape. It takes
    the header walk to the tar's end."""
    names = tar.names()
    paths = sorted(n[:-len(".zarray")].rstrip("/") for n in names if n == ".zarray" or n.endswith("/.zarray"))
    if not paths:
        return (f"{tar.url} holds no Zarr v2 array (no .zarray member) among its {len(names)} files"
                + (f", e.g. {min(names)!r}" if names else ""))
    shown = []
    for path in paths[:SHOWN]:
        try:
            meta = json.loads(tar.read(f"{path}/.zarray" if path else ".zarray") or b"")
            shown.append(f"{path or '.'} ({np.dtype(meta['dtype'])} {'x'.join(str(int(n)) for n in meta['shape'])})")
        except (KeyError, TypeError, ValueError):
            shown.append(f"{path or '.'} (.zarray not read)")
    more = f", ... ({len(paths)} arrays in all)" if len(paths) > SHOWN else ""
    return f"the {len(paths)} Zarr v2 arrays of {tar.url} are: " + ", ".join(shown) + more


def _per_dim(value: object, rank: int, axis_names: object) -> tuple[float | None, ...] | None:
    """A `.zattrs` list of numbers as one entry per array dimension, None for a dimension it does not cover.

    One number per dimension is taken as it stands. Fewer are the spatial dimensions' (funlib.persistence): the
    dimensions `axis_names` does not mark as channels with a trailing `^` when there are exactly that many,
    otherwise the last ones. Anything else is None: the file does not say.
    """
    if not isinstance(value, list) or not 0 < len(value) <= rank:
        return None
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value):
        return None
    dims = list(range(rank - len(value), rank))
    if isinstance(axis_names, list) and len(axis_names) == rank and all(isinstance(n, str) for n in axis_names):
        unmarked = [i for i, n in enumerate(axis_names) if not n.endswith("^")]
        if len(unmarked) == len(value):
            dims = unmarked
    out: list[float | None] = [None] * rank
    for i, v in zip(dims, value):
        out[i] = float(v)
    return tuple(out)


def _axes(value: object, meta: _Meta, param: str) -> str:
    """One czyx letter per dimension of `meta`: `value` (params.axes or params.grid_axes), or the default by rank."""
    rank = len(meta.shape)
    offers = (f"one letter of 'czyx' per dimension in storage order, each at most once, with y and x; "
              f"{meta.says()} has {rank} dimensions" + (f", by default {DEFAULT_AXES[rank]!r}" if rank in DEFAULT_AXES else ""))
    if value is None:
        if rank not in DEFAULT_AXES:
            raise ValueError(f"params.{param} is needed: {offers}")
        return DEFAULT_AXES[rank]
    if not (isinstance(value, str) and len(value) == rank and len(set(value)) == rank
            and set(value) <= set("czyx") and {"y", "x"} <= set(value)):
        raise ValueError(f"params.{param} {value!r} does not fit: {offers}")
    return value


def _placement(meta: _Meta, axes: str, grid: _Meta, grid_axes: str) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """(shift, shape) of `meta` presented on `grid`: per dimension, the index on the grid of its voxel 0 and the
    presented size. A spatial axis takes the grid's size and the shift (offset - grid offset) / resolution, which
    must be whole voxels; a channel axis keeps its own size, and the grid's channel axis plays no part."""
    spatial = "".join(a for a in SPATIAL if a in axes)
    if spatial != "".join(a for a in SPATIAL if a in grid_axes):
        raise ValueError(f"{meta.says()} has the spatial axes {spatial!r} of {axes!r}, params.grid {grid.says()} "
                         f"has those of {grid_axes!r}; an array is placed on a grid with the same spatial axes "
                         "(params.axes and params.grid_axes name them)")
    found = {}
    for m, ax in ((meta, axes), (grid, grid_axes)):
        res, off = m.on(ax, m.resolution), m.on(ax, m.offset)
        if set(res) != set(spatial) or set(off) != set(spatial) or min(res.values()) <= 0:
            raise ValueError(f"params.grid needs .zattrs 'offset' and 'voxel_size' (or 'resolution', the same "
                             f"numbers if both are there) with one number per spatial dimension on both arrays; "
                             f"{m.says()} read as {ax!r} gives voxel size {res}, offset {off}")
        found[m] = res, off
    (res, off), (gres, goff) = found[meta], found[grid]
    if res != gres:
        raise ValueError(f"{meta.says()} has voxel size {res}, params.grid {grid.says()} has {gres}; an array is "
                         "only placed on a grid of its own voxel size")
    size = dict(zip(grid_axes, grid.shape))
    shift, shape = [], []
    for a, n in zip(axes, meta.shape):
        if a not in SPATIAL:
            shift.append(0)
            shape.append(n)
            continue
        s = (off[a] - goff[a]) / res[a]
        if abs(s - round(s)) > 1e-6:
            raise ValueError(f"{meta.says()} is not a whole number of voxels from params.grid {grid.says()} on "
                             f"{a}: ({off[a]} - {goff[a]}) / {res[a]} = {s}")
        s = int(round(s))
        if s >= size[a] or s + n <= 0:
            raise ValueError(f"{meta.says()} lies outside params.grid {grid.says()} on {a}: its {n} voxels start "
                             f"at index {s} of {size[a]}")
        shift.append(s)
        shape.append(size[a])
    return tuple(shift), tuple(shape)


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    if len(src.urls) != 1 or "::" in src.urls[0].partition("://")[2]:
        raise ValueError(f"{NAME} takes one url, the tar's own; the array is named by params.array (its directory "
                         f"in the tar), not by a ::<member> part of the url, which the harness reads as a zip "
                         f"member; got {list(src.urls)}")
    url = src.urls[0]
    tar = _tars.get((id(io), url))
    if tar is None:
        tar = _tars[id(io), url] = _Tar(io, url)
    meta = _Meta(tar, p.get("array"), "array")
    axes = _axes(p.get("axes"), meta, "axes")
    path = p.get("grid")
    if path is None:
        if p.get("grid_axes") is not None:
            raise ValueError("params.grid_axes names the axes of params.grid, which is not set")
        return _ZarrArray(meta, axes, None)
    grid = _Meta(tar, path, "grid")
    return _ZarrArray(meta, axes, (grid, _axes(p.get("grid_axes"), grid, "grid_axes")))
