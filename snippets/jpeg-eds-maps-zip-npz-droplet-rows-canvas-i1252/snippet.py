"""EDS element maps of dried droplets, one JPEG per droplet in zips, as planes on a canvas, and the rows of `.npz`
label stacks that belong to the same droplets, put on each map's pixel grid.

The urls name two kinds of zip, told apart by what they hold:

- raw zips (plain urls), whose members are `<any folders>/Table_<t>/Sample_<s>/<r>_rep/<file>`: one folder per
  droplet, named by three numbers. The droplet's id is `T<t>_S<s>_R<r>`. Its EDS maps are the files
  `<element>.jpeg` (`C`, `Ca`, `Cl`, `Mg`, `Na`, `O`, `S`), 8 bit pseudo-colour JPEGs; `params.element` names one.
- `.npz` archives (a zip whose members are all `.npy`), each a member of a zip (`<zip url>::<member>.npz`) or a
  plain url. An `.npz` holds `droplet_id`, a 1-D array of ids, and stacks (n, y, x) with one row per id.

Without `params.key` the array is the maps (`zcyx`, uint8): the map `element` of every droplet of the raw zips, one
droplet per z plane, red, green and blue along c, the droplets in the order of (table, sample, replicate) as
numbers. With `params.key` it is a label (`zyx`): for the same droplets in the same order, the row of the `.npz`
stack `key` whose `droplet_id` is the droplet's. A row is found by its id, never by its number: the stacks of two
files do not share row numbers, and their rows are sorted by id as text.

The maps come in several pixel sizes and an array has one shape, so every plane is `params.canvas` (height,
width): a map's pixels sit unchanged in the centre of its plane, at row (height - h) // 2 and column
(width - w) // 2, and the rest is 0. A label row, stored on one grid (gh, gw) for every droplet, covers the whole
field of view of its droplet's map, whatever the map's pixel size: map pixel (y, x) of an h x w map takes the
value at row floor((y + 0.5) * gh / h), column floor((x + 0.5) * gw / w) of the row (nearest neighbour), and sits
on the canvas where the map's pixel does. Outside the map a label is 0. Values are as stored plus `params.add`,
in the stored dtype.

`open_array` reads the zips' directories, the `.npy` headers and id arrays of each `.npz` and the frame header
(SOF) of each chosen map. A map is decoded when a region that meets it is read. A label's stack is inflated once,
at the first read, from its start to the last row a chosen droplet needs, and only the chosen droplets' rows are
kept. Nothing is unpickled.
"""
import re
import struct
import threading
import zipfile
import zlib
from collections import Counter
from pathlib import Path
from typing import BinaryIO, NamedTuple
from weakref import WeakKeyDictionary

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

ZIP = (b"PK\x03\x04", b"PK\x05\x06")    # a zip's first bytes: a local file header, or the end record of an empty one
SOI = b"\xff\xd8"
# the frame headers SOF0 to SOF15, which hold the size; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC) are other segments
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})    # markers with no length field: TEM, RSTn, SOI
LOCAL = 30                  # bytes of a zip local file header before its name and extra field
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
HEAD = 4096                 # bytes of a map read for its frame header; one that has it later is read whole
PIECE = 4 << 20             # bytes inflated at a time on the way to a label row
LISTED = 30                 # droplets, files or arrays an error lists
SHOWN = 16                  # a 1-D array of at most this many values is shown with them in an error
SEP = "::"
NPY, NPZ, MAP = ".npy", ".npz", ".jpeg"
IDS = "droplet_id"          # the array of an .npz that names the droplet of each row

FOLDER = re.compile(r"(?:.*/)?Table_(\d+)/Sample_(\d+)/(\d+)_rep/([^/]+)")     # a file of a droplet's folder
ID = re.compile(r"T(\d+)_S(\d+)_R(\d+)")

Droplet = tuple[int, int, int]      # (table, sample, replicate)
Size = tuple[int, int]              # (height, width)


def _id(d: Droplet) -> str:
    return "T{}_S{}_R{}".format(*d)


def _some(names: list[str]) -> str:
    """The first LISTED of `names`, and how many more there are."""
    more = f", ... ({len(names) - LISTED} more)" if len(names) > LISTED else ""
    return ", ".join(names[:LISTED]) + more


def _sidecar(name: str) -> bool:
    """A file macOS's Archive Utility adds to a zip."""
    *folders, file = name.split("/")
    return "__MACOSX" in folders or file == ".DS_Store" or file.startswith("._")


class _Zip:
    """A zip the urls name, a raw zip or an `.npz`: its directory, and how its bytes are reached. It is read by
    range where `io.open` can (a plain url, a stored member) and staged whole with `io.fetch` where it cannot (a
    deflated member, a server without Range). Holds no `io`: the job's cache keeps it."""

    def __init__(self, io: IO, url: str) -> None:
        self.url = url
        self.path: Path | None = None
        try:
            self.infos = self._directory(io)
        except NeedsFetch:
            self.path = io.fetch(url)
            self.infos = self._directory(io)

    def open(self, io: IO) -> BinaryIO:
        return self.path.open("rb") if self.path is not None else io.open(self.url)

    def _directory(self, io: IO) -> dict[str, zipfile.ZipInfo]:
        with self.open(io) as fh:
            head = fh.read(4)
            if head not in ZIP:
                raise ValueError(f"{self.url}: not a zip (starts {head!r}); a url names a zip of droplet folders "
                                 f"or an {NPZ} archive")
            try:
                with zipfile.ZipFile(fh) as z:
                    # a name the directory lists twice is read as zipfile reads it, from its last entry
                    return {i.filename: i for i in z.infolist() if not i.is_dir() and not _sidecar(i.filename)}
            except zipfile.BadZipFile as e:
                raise ValueError(f"{self.url}: its zip directory cannot be read: {e}") from None

    @property
    def is_npz(self) -> bool:
        return bool(self.infos) and all(n.endswith(NPY) for n in self.infos)

    @property
    def name(self) -> str:
        """What an error calls the file: the member's name for a member url, the url otherwise."""
        return self.url.rpartition(SEP)[2] if SEP in self.url else self.url

    # -- members of a raw zip

    def packed(self, io: IO, infos: list[zipfile.ZipInfo], want: int | None = None) -> list[bytes]:
        """Each member's bytes as the zip holds them, all of them or the first `want`. A member is one read,
        its local header and data together, and the members of a zip read by range are asked for in one call,
        so that `io` fetches their blocks side by side."""
        sizes = [i.compress_size if want is None else min(want, i.compress_size) for i in infos]
        spans = [(i.header_offset, i.header_offset + LOCAL + len(i.filename.encode()) + SLACK + n)
                 for i, n in zip(infos, sizes)]
        many = getattr(io, "read_many", None)       # absent from a harness pinned before it (SPEC §2)
        if self.path is None and many is not None and len(spans) > 1:
            raws = many([(self.url, start, end) for start, end in spans])
            with self.open(io) as fh:
                return [self._data(fh, i, n, raw or b"") for i, n, raw in zip(infos, sizes, raws)]
        with self.open(io) as fh:
            out = []
            for i, n, (start, end) in zip(infos, sizes, spans):
                fh.seek(start)
                out.append(self._data(fh, i, n, fh.read(end - start)))
            return out

    def _data(self, fh: BinaryIO, info: zipfile.ZipInfo, size: int, raw: bytes) -> bytes:
        """`size` bytes of the member's data, from `raw`, which starts at its local header."""
        if len(raw) < LOCAL or raw[:4] != ZIP[0]:
            raise ValueError(f"{self.url}{SEP}{info.filename}: no local file header where the zip's directory "
                             "puts the member")
        name, extra = struct.unpack("<HH", raw[26:30])
        start = LOCAL + name + extra
        data = raw[start:start + size]
        if len(data) < size:        # an extra field longer than SLACK
            fh.seek(info.header_offset + start)
            data = fh.read(size)
        if len(data) < size:
            raise ValueError(f"{self.url}{SEP}{info.filename}: the zip ends before the member does")
        return data

    def inflated(self, info: zipfile.ZipInfo, packed: bytes, whole: bool) -> bytes:
        """A member's bytes from its `packed` ones: the start of it, or the `whole` member, checked against the
        length and CRC of the zip's directory."""
        where = f"{self.url}{SEP}{info.filename}"
        if info.flag_bits & 1:
            raise ValueError(f"{where} is encrypted")
        if info.compress_type == zipfile.ZIP_STORED:
            data = packed
        elif info.compress_type == zipfile.ZIP_DEFLATED:
            inflate = zlib.decompressobj(-15)
            try:
                data = inflate.decompress(packed) + (inflate.flush() if whole else b"")
            except zlib.error as e:
                raise ValueError(f"{where}: its deflate stream is damaged: {e}") from None
        else:
            raise ValueError(f"{where}: zip compression method {info.compress_type} is not read (stored and "
                             "deflated members are)")
        if whole and (len(data) != info.file_size or zlib.crc32(data) != info.CRC):
            raise ValueError(f"{where}: the member's bytes do not have the length and CRC of the zip's directory")
        return data

    def member(self, io: IO, info: zipfile.ZipInfo) -> bytes:
        return self.inflated(info, self.packed(io, [info])[0], True)


class _Entry(NamedTuple):
    """One `<key>.npy` member of an `.npz`, by its header."""
    key: str
    info: zipfile.ZipInfo
    shape: tuple[int, ...]
    stored: np.dtype | None     # the dtype as the file holds it, byte order included; None when unreadable
    fortran: bool
    offset: int                 # of the data, from the start of the member's (inflated) bytes
    values: str                 # of a small 1-D array, for an error message
    problem: str | None         # why the header cannot be read, when it cannot

    def describe(self) -> str:
        if self.stored is None:
            return f"{self.key} ({self.problem})"
        return f"{self.key} ({self.stored.newbyteorder('=')} {list(self.shape)}{self.values})"


class _Npz:
    """An `.npz` the urls name: its arrays by their `.npy` headers, and the droplet of each row."""

    def __init__(self, io: IO, zp: _Zip) -> None:
        self.zip = zp
        self.entries: dict[str, _Entry] = {}
        ids: np.ndarray | None = None
        with zp.open(io) as fh, zipfile.ZipFile(fh) as z:
            for name, info in zp.infos.items():
                key = name[:-len(NPY)]
                try:
                    with z.open(info) as m:
                        version = np.lib.format.read_magic(m)
                        if version == (1, 0):
                            shape, fortran, stored = np.lib.format.read_array_header_1_0(m)
                        elif version == (2, 0):
                            shape, fortran, stored = np.lib.format.read_array_header_2_0(m)
                        else:
                            raise ValueError(f".npy format version {version}; 1.0 and 2.0 are read")
                        offset, values = m.tell(), ""
                        small = len(shape) == 1 and shape[0] <= SHOWN and stored.kind in "biufUS"
                        if (small or key == IDS) and not stored.hasobject:
                            m.seek(0)       # within what zipfile has just inflated
                            array = np.lib.format.read_array(m, allow_pickle=False)
                            if key == IDS:
                                ids = array
                            if small:
                                values = f" = {array.tolist()!r}"[:300]
                except Exception as e:      # not a .npy inside, an encrypted member, a header numpy refuses
                    self.entries[key] = _Entry(key, info, (), None, False, 0, "",
                                               f"unreadable: {type(e).__name__}: {e}")
                    continue
                self.entries[key] = _Entry(key, info, tuple(int(n) for n in shape), stored, bool(fortran), offset,
                                           values, None)
        if ids is None or ids.ndim != 1 or ids.dtype.kind not in "US":
            raise ValueError(f"{zp.url}: the {NPZ} has no 1-D text array {IDS!r} that names the droplet of each "
                             f"row; {self.offers()}")
        self.where: dict[Droplet, int] = {}     # droplet -> its row
        for row, text in enumerate(ids.tolist()):
            text = text.decode("latin-1") if isinstance(text, bytes) else text
            m = ID.fullmatch(text.strip())
            if m is None:
                raise ValueError(f"{zp.url}: {IDS}[{row}] is {text!r}, not a droplet id T<table>_S<sample>_"
                                 "R<replicate>")
            droplet = (int(m[1]), int(m[2]), int(m[3]))
            if droplet in self.where:
                raise ValueError(f"{zp.url}: {IDS} names droplet {_id(droplet)} twice, in rows "
                                 f"{self.where[droplet]} and {row}")
            self.where[droplet] = row

    @property
    def stem(self) -> str:
        """The file's name without folders and `.npz`, to tell apart two files' arrays of one name."""
        base = self.zip.url.rpartition(SEP)[2].rstrip("/").rpartition("/")[2]
        return base[:-len(NPZ)] if base.endswith(NPZ) else base

    def stacks(self) -> list[_Entry]:
        """The arrays a label can be: (n, y, x) of a bool or integer type with a row per id."""
        return [e for e in self.entries.values() if e.stored is not None and len(e.shape) == 3
                and e.stored.kind in "biu" and e.shape[0] == len(self.where) and 0 not in e.shape]

    def offers(self) -> str:
        rows = [e.describe() for e in self.entries.values()]
        return f"{self.zip.name} holds the arrays (dtype, shape): {_some(rows) or 'none'}"


class _Job:
    """What one job's arrays share: the directories of the zips, the `.npz` descriptions and the maps' frame
    headers, so that a raw and its labels, which open the same files, read them once. Data only, no `io`."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.zips: dict[str, _Zip] = {}
        self.npzs: dict[str, _Npz] = {}
        self.frames: dict[tuple[str, str], tuple[int, int, int]] = {}      # (zip url, member) -> h, w, components

    def zip(self, io: IO, url: str) -> _Zip:
        if url not in self.zips:
            self.zips[url] = _Zip(io, url)
        return self.zips[url]

    def npz(self, io: IO, zp: _Zip) -> _Npz:
        if zp.url not in self.npzs:
            self.npzs[zp.url] = _Npz(io, zp)
        return self.npzs[zp.url]


_JOBS: "WeakKeyDictionary[IO, _Job]" = WeakKeyDictionary()      # one _Job per job's io
_JOBS_LOCK = threading.Lock()


def _job(io: IO) -> _Job:
    with _JOBS_LOCK:
        try:
            if io not in _JOBS:
                _JOBS[io] = _Job()
            return _JOBS[io]
        except TypeError:       # an io that cannot be a weak key or is not hashable: nothing is shared
            return _Job()


def _frame(head: bytes, name: str) -> tuple[int, int, int] | None:
    """(height, width, components) from a JPEG's frame header (SOFn), walking the segments before it; None when
    `head`, the start of the file, ends before the header does. Nothing is decoded."""
    if head[:2] != SOI:
        raise ValueError(f"{name} is not a JPEG (starts {head[:4]!r})")
    pos = 2
    while pos + 4 <= len(head):
        if head[pos] != 0xFF:
            raise ValueError(f"{name}: no JPEG marker at byte {pos} (found {head[pos:pos + 2]!r})")
        marker = head[pos + 1]
        if marker == 0xFF:              # a fill byte before a marker
            pos += 1
        elif marker in BARE:
            pos += 2
        elif marker in SOF:             # FF Cn, length (2), precision (1), height (2), width (2), components (1)
            if pos + 10 > len(head):
                return None
            bits, n = head[pos + 4], head[pos + 9]
            h, w = int.from_bytes(head[pos + 5:pos + 7], "big"), int.from_bytes(head[pos + 7:pos + 9], "big")
            if h == 0 or w == 0:        # height 0 means a DNL segment after the first scan gives it
                raise ValueError(f"{name}: the JPEG's frame header gives {h}x{w} (height x width); a height that "
                                 "is defined after the scan (DNL) is not read")
            if bits != 8 or n not in (1, 3):
                raise ValueError(f"{name}: a {bits} bit JPEG with {n} components; this snippet reads 8 bit JPEGs "
                                 "with three components (colour) or one (grey, given as R = G = B)")
            return h, w, n
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{name}: the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(head[pos + 2:pos + 4], "big")
    return None


class Plane(NamedTuple):
    """One z plane: a droplet, its map in a raw zip, and what the map's frame header states."""
    droplet: Droplet
    zip: _Zip
    info: zipfile.ZipInfo
    h: int
    w: int
    components: int

    @property
    def name(self) -> str:
        return f"{self.zip.url}{SEP}{self.info.filename}"


def _picked(length: int, asked: int | slice) -> np.ndarray:
    """The indices along an axis of `length` that a region asks for; IndexError when out of range, like numpy."""
    return np.arange(length)[asked]


def _on(canvas: Size, p: Plane, y: int | slice, x: int | slice) -> tuple:
    """Where a region (y, x) of the canvas meets plane `p`'s map: the rows and columns asked for, which of them
    lie on the map, and for those the map's own row and column."""
    (H, W) = canvas
    top, left = (H - p.h) // 2, (W - p.w) // 2
    ys, xs = _picked(H, y), _picked(W, x)
    rows, cols = np.atleast_1d(ys), np.atleast_1d(xs)
    on_y, on_x = (rows >= top) & (rows < top + p.h), (cols >= left) & (cols < left + p.w)
    return ys, xs, rows, cols, on_y, on_x, rows[on_y] - top, cols[on_x] - left


class _Maps:
    """The maps: one JPEG per z plane, each in the centre of a canvas of 0, red, green and blue along c. A file
    is decoded when a region that meets it is read; the last one decoded is kept, so the channels and the patches
    of one map cost one decoding."""
    axes = "zcyx"
    dtype = np.dtype("uint8")
    voxel_size_nm = None        # the maps state no pixel size (a JPEG's JFIF density is a print size)

    def __init__(self, io: IO, planes: list[Plane], canvas: Size) -> None:
        self._io, self._planes, self._canvas = io, planes, canvas
        self.shape = (len(planes), 3, *canvas)
        # a file per z plane: a region that meets a map costs decoding it; a zip that had to be staged is the unit
        self.access = "file" if any(p.zip.path is not None for p in planes) else "plane"
        self._last: tuple[int, np.ndarray] | None = None
        self._lock = threading.Lock()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise KeyError(f"the region names {sorted(set(region) - set(self.axes))}; the axes are {self.axes}")
        z, c, y, x = (region.get(axis, slice(None)) for axis in self.axes)
        if not isinstance(z, slice):
            return self._plane(int(_picked(len(self._planes), z)), c, y, x)
        planes = [self._plane(k, c, y, x) for k in range(len(self._planes))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.uint8(0), self.shape[1:])[c, y, x].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, c: int | slice, y: int | slice, x: int | slice) -> np.ndarray:
        """The region (c, y, x) of plane k: map k's pixels where the region meets them, 0 elsewhere."""
        ys, xs, rows, cols, on_y, on_x, my, mx = _on(self._canvas, self._planes[k], y, x)
        cs = _picked(3, c)
        chans = np.atleast_1d(cs)
        out = np.zeros((len(chans), len(rows), len(cols)), self.dtype)
        if len(chans) and len(my) and len(mx):
            pixels = self._decoded(k)[np.ix_(my, mx, chans)]        # (y, x, c)
            out[np.ix_(np.arange(len(chans)), np.flatnonzero(on_y), np.flatnonzero(on_x))] = np.moveaxis(pixels, 2, 0)
        return out[tuple(0 if np.ndim(asked) == 0 else slice(None) for asked in (cs, ys, xs))]

    def _decoded(self, k: int) -> np.ndarray:
        """Map k decoded, (h, w, 3) RGB: a three-component JPEG's samples, or a grey JPEG's as R = G = B."""
        with self._lock:
            if self._last is None or self._last[0] != k:
                self._last = None               # the map kept is let go before the next is decoded
                p = self._planes[k]
                data = p.zip.member(self._io, p.info)
                if data[:2] != SOI:
                    raise ValueError(f"{p.name} is not a JPEG (starts {data[:4]!r})")
                a = np.asarray(imagecodecs.jpeg_decode(data))
                stated = (p.h, p.w) if p.components == 1 else (p.h, p.w, 3)
                if a.dtype != self.dtype or a.shape != stated:
                    raise ValueError(f"{p.name}: decoded as {a.dtype} {a.shape}, but its frame header gives "
                                     f"{p.h}x{p.w} (height x width) with {p.components} components of 8 bits")
                if a.ndim == 2:                 # grey: the same value in R, G and B
                    a = np.broadcast_to(a[:, :, None], (*a.shape, 3))
                self._last = (k, a)
            return self._last[1]


class _Rows:
    """A label: for each plane's droplet its row of an `.npz` stack, on the pixel grid of the droplet's map and
    on the canvas where the map is. The stack is inflated once, at the first read, up to the last row a plane
    needs, and the planes' rows are kept as stored (plus `add`)."""
    axes = "zyx"
    voxel_size_nm = None
    access = "file"             # a row lies in a deflate stream: any read costs the stack up to it, once

    def __init__(self, io: IO, npz: _Npz, entry: _Entry, add: int, planes: list[Plane], canvas: Size) -> None:
        self._io, self._npz, self._entry, self._add = io, npz, entry, add
        self._planes, self._canvas = planes, canvas
        self.shape = (len(planes), *canvas)
        self.dtype: np.dtype = entry.stored.newbyteorder("=")
        self._kept: np.ndarray | None = None        # (rows kept, gh, gw)
        self._at: dict[int, int] = {}               # row of the stack -> its place in _kept
        self._lock = threading.Lock()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise KeyError(f"the region names {sorted(set(region) - set(self.axes))}; the axes are {self.axes}")
        z, y, x = (region.get(axis, slice(None)) for axis in self.axes)
        if not isinstance(z, slice):
            return self._plane(int(_picked(len(self._planes), z)), y, x)
        planes = [self._plane(k, y, x) for k in range(len(self._planes))[z]]
        if not planes:
            return np.empty((0, *np.broadcast_to(np.uint8(0), self.shape[1:])[y, x].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """The region (y, x) of plane k: for each of its pixels on the droplet's map, the value of the row's cell
        that the pixel's centre falls in, the row's grid spanning the whole map; 0 elsewhere."""
        p = self._planes[k]
        ys, xs, rows, cols, on_y, on_x, my, mx = _on(self._canvas, p, y, x)
        out = np.zeros((len(rows), len(cols)), self.dtype)
        if len(my) and len(mx):
            gh, gw = self._entry.shape[1:]
            row = self._rows()[self._at[self._npz.where[p.droplet]]]
            cells = row[np.ix_(((2 * my + 1) * gh) // (2 * p.h), ((2 * mx + 1) * gw) // (2 * p.w))]
            out[np.ix_(np.flatnonzero(on_y), np.flatnonzero(on_x))] = cells
        return out[tuple(0 if np.ndim(asked) == 0 else slice(None) for asked in (ys, xs))]

    def _rows(self) -> np.ndarray:
        with self._lock:
            if self._kept is None:
                self._kept = self._load()
            return self._kept

    def _load(self) -> np.ndarray:
        """The planes' rows of the stack, in one pass through its member: a deflate stream has no way to a row
        but through what precedes it."""
        e, zp = self._entry, self._npz.zip
        where = f"{zp.url}: array {e.key!r}"
        wanted = sorted({self._npz.where[p.droplet] for p in self._planes})
        size = e.shape[1] * e.shape[2] * e.stored.itemsize
        kept = np.empty((len(wanted), *e.shape[1:]), self.dtype)
        with zp.open(self._io) as fh, zipfile.ZipFile(fh) as z, z.open(e.info) as stream:
            skip, done = e.offset, 0
            for place, row in enumerate(wanted):
                skip += (row - done) * size
                while skip:
                    passed = len(stream.read(min(skip, PIECE)))
                    if not passed:
                        break
                    skip -= passed
                data = b""
                while len(data) < size and (part := stream.read(size - len(data))):
                    data += part
                if len(data) != size:
                    raise ValueError(f"{where} ends before its header's shape {list(e.shape)} of {e.stored} is "
                                     "complete")
                kept[place] = np.frombuffer(data, e.stored).reshape(e.shape[1:])
                done = row + 1
        self._at = {row: place for place, row in enumerate(wanted)}
        if self.dtype.kind == "b":
            return kept
        low, high = int(kept.min()) + self._add, int(kept.max()) + self._add
        limit = int(np.iinfo(self.dtype).max)
        if low < 0 or high > limit:
            raise ValueError(f"{where} holds the values {low - self._add} to {high - self._add} in the rows read; "
                             f"with params.add {self._add} that is {low} to {high}, and a label's ids are 0 to "
                             f"{limit} in its dtype {self.dtype}, 0 the background: give the add that puts the "
                             f"stack's lowest value, the one that marks no object, at 0 (add: "
                             f"{self._add - low} for these rows)")
        if self._add:
            kept += np.asarray(self._add, self.dtype)
        return kept


def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def _stack(npzs: list[_Npz], key: object) -> tuple[_Npz, _Entry]:
    """The `.npz` and its stack that params.key names: `<array>`, or `<npz stem>/<array>` where two files have
    an array of that name."""
    offers = ("; ".join(n.offers() for n in npzs) + f". A label is an (n, y, x) stack of a bool or integer type "
              f"with one row per id of {IDS}: " + (", ".join(
                  f"{n.stem}/{e.key}" for n in npzs for e in n.stacks()) or "none") + " (the file's name before "
              "the '/' may be left out where one file has the array)")
    if not npzs:
        raise ValueError(f"params.key {key!r} names a stack of an {NPZ}, but the urls name none: add the url of "
                         f"the {NPZ}, <zip url>{SEP}<member>{NPZ}")
    if not isinstance(key, str) or not key:
        raise ValueError(f"params.key {key!r} is not an array's name; {offers}")
    found = [(n, e) for n in npzs for e in n.entries.values() if key in (e.key, f"{n.stem}/{e.key}")]
    if not found:
        raise ValueError(f"no array {key!r} in the urls' {NPZ} files; {offers}")
    if len(found) > 1:
        raise ValueError(f"params.key {key!r} is an array of {len(found)} files: name it <file>/<array>; {offers}")
    n, e = found[0]
    if e not in n.stacks():
        why = e.problem or (f"it is {e.stored.newbyteorder('=')} {list(e.shape)}" if e.stored is not None else "")
        raise ValueError(f"{n.zip.url}: array {e.key!r} is not a label stack ({why}); {offers}")
    if e.fortran:
        raise ValueError(f"{n.zip.url}: array {e.key!r} is stored in Fortran order, which is not read")
    if e.info.file_size - e.offset != int(np.prod(e.shape, dtype=np.int64)) * e.stored.itemsize:
        raise ValueError(f"{n.zip.url}: array {e.key!r} has {e.info.file_size - e.offset} bytes of data, which "
                         f"is not its header's shape {list(e.shape)} of {e.stored}")
    return n, e


def _sizes(planes: list[Plane]) -> str:
    """What the maps offer a canvas: how many there are of each size, and the smallest canvas that holds all."""
    count = Counter((p.h, p.w) for p in planes)
    each = ", ".join(f"{n} of {h}x{w}" for (h, w), n in sorted(count.items()))
    H, W = max(p.h for p in planes), max(p.w for p in planes)
    fill = 1 - sum(p.h * p.w for p in planes) / (len(planes) * H * W)
    return (f"the {len(planes)} maps are (height x width) {each}; the smallest canvas that holds them all is "
            f"canvas: [{H}, {W}], of which {fill:.1%} would be fill")


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    element, key, add, canvas = p.get("element"), p.get("key"), p.get("add", 0), p.get("canvas")
    exclude, skip = p.get("exclude", []), p.get("skip_without_row", False)
    if isinstance(exclude, str):
        exclude = [exclude]
    if not isinstance(exclude, list) or not all(isinstance(e, str) and ID.fullmatch(e) for e in exclude):
        raise ValueError("params.exclude must be a list of droplet ids T<table>_S<sample>_R<replicate>, e.g. "
                         f"[T1_S3_R5, T1_S4_R1]; got {p.get('exclude')!r}")
    if not isinstance(skip, bool):
        raise ValueError(f"params.skip_without_row must be true or false, got {skip!r}")
    if not isinstance(add, int) or isinstance(add, bool):
        raise ValueError(f"params.add must be a whole number, got {add!r}")
    if add and key is None:
        raise ValueError(f"params.add {add} shifts a label's values and needs params.key; the maps are read as "
                         "they are")
    if canvas is not None and not _size(canvas):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    urls = [u for url in src.urls for u in io.expand(url)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")

    job = _job(io)
    with job.lock:
        zips: list[_Zip] = []
        npzs: list[_Npz] = []
        for url in urls:
            zp = job.zip(io, url)
            if zp.is_npz:
                npzs.append(job.npz(io, zp))
            elif SEP in url:
                raise ValueError(f"{url}: a member url names an {NPZ} archive (a zip of {NPY} arrays), and this "
                                 f"member is not one; a zip of droplet folders is a plain url")
            else:
                zips.append(zp)
        if not zips:
            raise ValueError("the urls name no zip of droplet folders (<folders>/Table_<t>/Sample_<s>/<r>_rep/"
                             f"<element>{MAP}): the planes are the droplets of such zips, for a label too")

        # the droplets of the zips, each with the files of its folder
        folders: dict[Droplet, tuple[_Zip, dict[str, zipfile.ZipInfo]]] = {}
        for zp in zips:
            for name, info in zp.infos.items():
                m = FOLDER.fullmatch(name)
                if m is None:
                    continue
                droplet = (int(m[1]), int(m[2]), int(m[3]))
                held = folders.setdefault(droplet, (zp, {}))
                if held[0] is not zp:
                    raise ValueError(f"droplet {_id(droplet)} has a folder in two zips, {held[0].url} and "
                                     f"{zp.url}: which one is read is not for a reader to choose")
                if m[4] in held[1]:
                    raise ValueError(f"{zp.url}: droplet {_id(droplet)} has two files {m[4]!r}, "
                                     f"{held[1][m[4]].filename} and {name}")
                held[1][m[4]] = info
        if not folders:
            raise ValueError(f"no member of {', '.join(z.url for z in zips)} is a file of a droplet folder, "
                             "<folders>/Table_<t>/Sample_<s>/<r>_rep/<file>; the first members are "
                             f"{_some(sorted(n for z in zips for n in z.infos))}")
        files = Counter(f for _, held in folders.values() for f in held)
        maps = sorted(f[:-len(MAP)] for f in files if f.endswith(MAP))
        offers = (f"the {len(folders)} droplet folders hold the maps (params.element): "
                  + (", ".join(f"{e} ({files[e + MAP]})" for e in maps) or "none")
                  + f", which are the files <element>{MAP}; their other files are "
                  + (", ".join(f"{f} ({n})" for f, n in sorted(files.items()) if not f.endswith(MAP)) or "none")
                  + ", which this snippet does not read")
        if not isinstance(element, str) or element not in maps:
            raise ValueError(("params.element is required" if element is None
                              else f"params.element {element!r} is not a map") + f": {offers}")

        known = {_id(d) for d in folders}
        strangers = [e for e in exclude if _id(tuple(int(n) for n in ID.fullmatch(e).groups())) not in known]
        if strangers:
            raise ValueError(f"params.exclude names {_some(strangers)}, not among the droplets of the urls' zips: "
                             f"{_some([_id(d) for d in sorted(folders)])}")
        left_out = {tuple(int(n) for n in ID.fullmatch(e).groups()) for e in exclude}
        droplets = [d for d in sorted(folders) if d not in left_out]
        bare = [_id(d) for d in droplets if element + MAP not in folders[d][1]]
        if bare:
            raise ValueError(f"{len(bare)} droplets have no {element}{MAP}: {_some(bare)}; name them in "
                             f"params.exclude, in every array of the pairing; {offers}")
        if skip and not npzs:
            raise ValueError(f"params.skip_without_row leaves out the droplets that have no row in an {NPZ} of "
                             f"the urls, and the urls name no {NPZ}: add <zip url>{SEP}<member>{NPZ}")
        for n in npzs:
            rowless = [d for d in droplets if d not in n.where]
            if rowless and not skip:
                raise ValueError(f"{len(rowless)} of the {len(droplets)} droplets have no row in {n.zip.name} "
                                 f"(its {IDS} names {len(n.where)} droplets): {_some([_id(d) for d in rowless])}. "
                                 "Give skip_without_row: true to leave such droplets out, or name them in "
                                 "exclude; either way with the same urls and the same two params in the raw "
                                 "and every label of the pairing, so that all hold the same planes")
            droplets = [d for d in droplets if d in n.where]
        if not droplets:
            raise ValueError(f"no droplet is left: of the {len(folders)} in the zips, params.exclude names "
                             f"{len(left_out)} and the others have no row in the urls' {NPZ} files")
        stack = _stack(npzs, key) if key is not None else None
        if stack is not None and stack[1].stored.kind == "b" and add:
            raise ValueError(f"params.add {add} does not fit array {stack[1].key!r}, which is bool: a mask is read "
                             "as stored, false 0 and true 1")

        # the frame header of each map, read once per job
        missing = [d for d in droplets if (folders[d][0].url, folders[d][1][element + MAP].filename)
                   not in job.frames]
        for zp in zips:
            infos = [folders[d][1][element + MAP] for d in missing if folders[d][0] is zp]
            for info, packed in zip(infos, zp.packed(io, infos, HEAD) if infos else []):
                name = f"{zp.url}{SEP}{info.filename}"
                frame = _frame(zp.inflated(info, packed, False), name)
                if frame is None and info.compress_size > HEAD:     # behind an EXIF block or a colour profile
                    frame = _frame(zp.member(io, info), name)
                if frame is None:
                    raise ValueError(f"{name}: the JPEG ends after {info.file_size} bytes, before a frame header "
                                     "(SOF)")
                job.frames[zp.url, info.filename] = frame
        planes = []
        for d in droplets:
            zp, info = folders[d][0], folders[d][1][element + MAP]
            planes.append(Plane(d, zp, info, *job.frames[zp.url, info.filename]))

    if canvas is None:
        raise ValueError(f"params.canvas is required: [height, width] of every plane; {_sizes(planes)}. A map "
                         "sits in the centre of its plane; nothing is cropped or resampled")
    H, W = canvas
    larger = [q for q in planes if q.h > H or q.w > W]
    if larger:
        raise ValueError(f"{len(larger)} of the maps are larger than params.canvas {H}x{W}, e.g. {larger[0].name} "
                         f"({larger[0].h}x{larger[0].w}); {_sizes(planes)}. Nothing is cropped: give a canvas "
                         "that holds them, or leave droplets out with params.exclude")
    if stack is None:
        return _Maps(io, planes, (H, W))
    return _Rows(io, stack[0], stack[1], add, planes, (H, W))
