"""One XY position of a multi-position time-lapse Nikon ND2 file (NIS-Elements, "Ver3.0" chunk container,
uncompressed 8- or 16-bit frames) as zcyx, z being the timepoints of that position in order; and, on the same
grid (zyx, uint8, 1 = cell), the per-cell ROI masks that a tab-separated table places on those frames: every
table row names the raw file, the position, the timepoint, the centre of a small window and the mask TIFF of
that window.

The `nd2` package is not on the harness allowlist, so the container is parsed here. An ND2 file is a run of
chunks, each a 16-byte header (magic 0x0ABECEDA, name length, data length, little-endian), a NUL-padded name
ending in "!" and the data. The file's last 40 bytes point at a chunk map (name -> offset). Read from it:

- `ImageAttributesLV!`: width, height, row stride, components, bit depth, frame count, compression;
- `ImageMetadataLV!`: the experiment, a chain of loops from the outermost in (`SLxExperiment`, `ppNextLevelEx`).
  A time loop (eType 1, or 8 with its valid periods) and an XY position loop (eType 2, its valid points) are
  read; the frames are stored in loop order, the outermost loop slowest, so with time outside and P positions
  timepoint t of position p (both from 0) is `ImageDataSeq|t*P+p!`;
- `ImageCalibrationLV|0!`: the pixel size (um), when the file states a valid one;
- `ImageDataSeq|k!`: an 8-byte time stamp, then the rows of frame k, components interleaved (y, x, c).

The `LV` chunks are in Nikon's "lite variant" encoding, decoded by `_lite_variant`.

The table (header line, then one row per mask) has the columns `rawImageSourceFile` (the ND2 file's name),
`locationStr` (the position, from 1), `ts` (the timepoint, from 1), `xs` and `ys` (the window's centre in
MATLAB's pixel coordinates, from 1, fractional) and `imageFilePathMask`. A mask is a single-page TIFF of odd
height and width (217 x 217) and covers the rows `round(ys) - 1 - 108 ... + 217` and the columns
`round(xs) - 1 - 108 ... + 217` of frame `ts - 1` (0-based, halves rounded up), clipped at the frame's edges.
Its cell pixels are the samples that are 0 under MINISWHITE photometry (nonzero under MINISBLACK); they are
written as 1 and the windows of one frame are united. `open_array` reads the ND2 metadata and, for the masks,
the whole table (staged once); a mask file is read when a region that meets its window is.

A step that still fails in transit after the harness's own attempts (a proxy's 502 for the tunnel, a dropped
connection, a timeout, a 5xx) is made again here, a few times (`_again`); nothing else is.
"""
import math
import struct
import time
from typing import BinaryIO, Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "nd2-position-timelapse-roi-mask-table-i777"
MAGIC = 0x0ABECEDA
MAP_SIGNATURE = b"ND2 CHUNK MAP SIGNATURE 0000001!"     # the file's last 40 bytes: this, then the map's offset
MAP_NAME = b"ND2 FILEMAP SIGNATURE NAME 0001!"          # name of the chunk map's chunk
ATTRIBUTES, CALIBRATION, FRAME = b"ImageAttributesLV!", b"ImageCalibrationLV|0!", b"ImageDataSeq|%d!"
EXPERIMENT = b"ImageMetadataLV!"
STAMP = 8                   # the float64 (ms) before a frame's pixels
MAX_META = 16 << 20         # the largest metadata chunk decoded (they are a few KiB)
MAX_DEPTH = 16              # nesting of a lite variant
SCALARS = {2: "<i", 3: "<I", 4: "<q", 5: "<Q", 6: "<d", 7: "<Q"}    # lite variant type -> struct format
COMPRESSION = {0: "lossless (zlib)", 1: "lossy"}                    # eCompression; 2 is none
TIME, XY, NE_TIME = 1, 2, 8                                         # eType of the loops that are read
LOOPS = {TIME: "time", XY: "XY position", 3: "XY discrete", 4: "z stack", 5: "polar", 6: "spectral", 7: "custom",
         NE_TIME: "time (periods)", 9: "manual time", 10: "z stack (accurate)"}
COLUMNS = ("rawImageSourceFile", "locationStr", "ts", "xs", "ys", "imageFilePathMask")
LISTED = 60                 # the most names or positions an error lists
CACHED = 256                # decoded masks kept (a 217 x 217 mask is 47 KiB)
WAITS = (2.0, 10.0, 30.0, 60.0)     # seconds before each further try of a step that failed in transit
T = TypeVar("T")
Row = tuple[int, float, float, str, int]        # ts, xs, ys, imageFilePathMask, the table's line number


# -- transport

def _transient(e: BaseException) -> bool:
    """A failure of the transfer and not of the file: the HTTP client's transport errors (a proxy that answers
    502 for the tunnel, a connection refused, dropped or cut inside a body, a timeout) and a 5xx answer. Told by
    class name, since a snippet may not import the client. A 4xx, the byte cap, a host that is not allowed and
    everything a file says are not."""
    names = {c.__name__ for c in type(e).__mro__}
    status = getattr(getattr(e, "response", None), "status_code", None)
    return "TransportError" in names or ("HTTPStatusError" in names and isinstance(status, int) and status >= 500)


def _again(step: Callable[[], T]) -> T:
    """`step()`, made again after each of WAITS while it fails in transit; the failure of the last try is
    raised, and any other error at once."""
    for wait in WAITS:
        try:
            return step()
        except Exception as e:
            if not _transient(e):
                raise
            time.sleep(wait)
    return step()


class _Reader:
    """Files through `io`: by range, or staged whole where a file cannot be read by range."""

    def __init__(self, io: IO):
        self._io = io
        self._staged: set[str] = set()

    def use(self, url: str, work: Callable[[BinaryIO], T]) -> T:
        """`work` on the open file; made again, from opening it, when it fails in transit."""
        return _again(lambda: self._use(url, work))

    def _use(self, url: str, work: Callable[[BinaryIO], T]) -> T:
        if url not in self._staged:
            try:
                with self._io.open(url) as fh:
                    return work(fh)
            except NeedsFetch:
                self._staged.add(url)
        with open(self._io.fetch(url), "rb") as fh:
            return work(fh)

    def staged(self, url: str) -> str:
        """The local path of the whole file."""
        return str(_again(lambda: self._io.fetch(url)))


def _cut(name: str) -> str:
    return repr(name if len(name) <= 120 else name[:117] + "...")


def _some(names: list[str], n: int = LISTED) -> str:
    return ", ".join(_cut(x) for x in names[:n]) + (f", ... ({len(names)} in all)" if len(names) > n else "")


# -- ND2

def _at(fh: BinaryIO, url: str, offset: int, n: int) -> bytes:
    fh.seek(offset)
    buf = fh.read(n)
    if len(buf) != n:
        raise ValueError(f"{url}: file ends inside bytes {offset}..{offset + n}")
    return buf


def _lite_variant(data: bytes, pos: int, end: int, depth: int = 0) -> dict[str, object]:
    """Decode the entries in data[pos:end]: each a type byte, a name length in UTF-16 units, the name, the value.
    A level (type 11) nests and a byte array (type 9) is kept as bytes. Entries of one level that share a name
    (the items of a list, all named '') are kept in order as name, name#2, name#3. Raises ValueError on anything
    that does not fit."""
    out: dict[str, object] = {}
    try:
        while pos < end:
            start = pos
            kind, n = data[pos], data[pos + 1]
            pos += 2
            name = data[pos:pos + 2 * n].decode("utf-16-le").rstrip("\0")
            pos += 2 * n
            if kind == 1:
                value: object = data[pos] != 0
                pos += 1
            elif kind in SCALARS:
                value = struct.unpack_from(SCALARS[kind], data, pos)[0]
                pos += struct.calcsize(SCALARS[kind])
            elif kind == 8:                 # NUL-terminated UTF-16 string
                stop = pos
                while data[stop:stop + 2] not in (b"\0\0", b""):
                    stop += 2
                value = data[pos:stop].decode("utf-16-le")
                pos = stop + 2
            elif kind == 9:                 # byte array: its length, then the bytes
                length = struct.unpack_from("<Q", data, pos)[0]
                value = bytes(data[pos + 8:pos + 8 + length])
                pos += 8 + length
            elif kind == 11:                # level: item count, length from the entry's start, entries, offsets
                count, length = struct.unpack_from("<IQ", data, pos)
                if depth >= MAX_DEPTH or not pos + 12 <= start + length <= end:
                    raise ValueError(f"bad level {name!r}")
                value = _lite_variant(data, pos + 12, start + length, depth + 1)
                pos = start + length + 8 * count
            else:
                raise ValueError(f"unknown entry type {kind} for {name!r}")
            if pos > end:
                raise ValueError(f"entry {name!r} runs past its level")
            key, i = name, 1
            while key in out:
                i += 1
                key = f"{name}#{i}"
            out[key] = value
    except (IndexError, struct.error, UnicodeDecodeError) as e:
        raise ValueError(f"truncated or malformed lite variant: {e}") from None
    return out


def _loops(level: object) -> list[tuple[object, int]]:
    """(eType, count) of an experiment's loops, outermost first. A time loop in periods counts the timepoints
    of its valid periods, an XY position loop its valid points."""
    out: list[tuple[object, int]] = []
    while isinstance(level, dict):
        kind, pars = level.get("eType"), level.get("uLoopPars")
        pars = pars if isinstance(pars, dict) else {}
        count = pars.get("uiCount", 1)
        if kind == NE_TIME and isinstance(pars.get("pPeriod"), dict):
            counts = [p.get("uiCount") if isinstance(p, dict) else None for p in pars["pPeriod"].values()]
            valid = pars.get("pPeriodValid")
            if isinstance(valid, bytes) and len(valid) == len(counts):
                counts = [c for c, v in zip(counts, valid) if v]
            count = sum(counts) if all(isinstance(c, int) and not isinstance(c, bool) for c in counts) else None
        elif kind == XY:
            valid = level.get("pItemValid")
            if isinstance(valid, bytes) and len(valid) == count:
                count = sum(1 for v in valid if v)
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError(f"the count of loop {len(out) + 1} (eType {kind!r}) is {count!r}")
        out.append((kind, count))
        below = level.get("ppNextLevelEx")
        below = [v for v in below.values() if isinstance(v, dict)] if isinstance(below, dict) else []
        if len(below) > 1:
            raise ValueError(f"loop {len(out)} (eType {kind!r}) has {len(below)} loops inside it, not one")
        level = below[0] if below else None
    return out


class _Nd2:
    """What one ND2 file says about its frames, from its chunk map, attributes and experiment; holds no file
    handle."""

    def __init__(self, fh: BinaryIO, url: str):
        self.url = url
        self._size = fh.seek(0, 2)
        if self._size < 16 + 40:
            raise ValueError(f"{url}: {self._size} bytes, too short for an ND2 file")
        self._chunks = self._chunk_map(fh)
        if ATTRIBUTES not in self._chunks:
            names = sorted(n.decode("latin-1") for n in self._chunks if not n.startswith(b"ImageDataSeq|"))
            raise ValueError(f"{url}: the chunk map has no {ATTRIBUTES.decode()} (it names {_some(names, 12)}); only "
                             "the 'Ver3.0' container with lite variant metadata is read, not the older XML-based one")
        attrs = self._variant(fh, ATTRIBUTES).get("SLxImageAttributes")
        if not isinstance(attrs, dict):
            raise ValueError(f"{url}: {ATTRIBUTES.decode()} has no SLxImageAttributes")
        try:
            nx, ny, comp = (self._count(attrs, k) for k in ("uiWidth", "uiHeight", "uiComp"))
            bits, self.frames = self._count(attrs, "uiBpcInMemory"), self._count(attrs, "uiSequenceCount")
        except KeyError as e:
            raise ValueError(f"{url}: SLxImageAttributes has no {e.args[0]}") from None
        compression = attrs.get("eCompression", 2)
        if compression != 2:
            raise ValueError(f"{url}: eCompression {compression!r} "
                             f"({COMPRESSION.get(compression, 'unknown')}); only uncompressed frames are read")
        if bits not in (8, 16) or attrs.get("ePixelType", 1) != 1:
            raise ValueError(f"{url}: uiBpcInMemory {bits}, ePixelType {attrs.get('ePixelType')!r}; "
                             "only unsigned 8- and 16-bit pixels are read")
        self.dtype = np.dtype(np.uint8 if bits == 8 else np.uint16)
        self._stored = self.dtype.newbyteorder("<")
        self._packed = nx * comp * self._stored.itemsize
        stride = attrs.get("uiWidthBytes", self._packed)    # bytes from one row to the next; may pad the row
        if isinstance(stride, bool) or not isinstance(stride, int) or stride < self._packed:
            raise ValueError(f"{url}: uiWidthBytes {stride!r} is less than a row of {self._packed} bytes")
        self._stride = stride
        self.shape: tuple[int, int, int] = (comp, ny, nx)
        self._experiment(fh)
        missing = [k for k in range(self.frames) if FRAME % k not in self._chunks]
        if missing:
            raise ValueError(f"{url}: the file states {self.frames} frames (uiSequenceCount) but its chunk map has "
                             f"no ImageDataSeq chunk for {len(missing)} of them (the first is frame {missing[0]}): "
                             "an acquisition that was stopped early, or a truncated file")
        self._starts: dict[int, int] = {}       # frame -> offset of its first row, once its chunk was checked

    @staticmethod
    def _count(attrs: dict, key: str) -> int:
        value = attrs[key]
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value < 1 << 31:
            raise ValueError(f"SLxImageAttributes.{key} is {value!r}")
        return value

    def _experiment(self, fh: BinaryIO) -> None:
        """The file's loops as `timepoints`, `positions` and the order of its frames."""
        loops: list[tuple[object, int]] = []
        if EXPERIMENT in self._chunks:
            try:
                loops = _loops(self._variant(fh, EXPERIMENT).get("SLxExperiment"))
            except ValueError as e:
                raise ValueError(f"{self.url}: {EXPERIMENT.decode()}: {e}") from None
        self.loops = " x ".join(f"{LOOPS.get(k, f'loop of eType {k!r}')} {n}" for k, n in loops) or "no loop"
        real = [(k, n) for k, n in loops if n != 1]
        times = [n for k, n in real if k in (TIME, NE_TIME)]
        points = [n for k, n in real if k == XY]
        if len(times) + len(points) != len(real) or len(times) > 1 or len(points) > 1:
            raise ValueError(f"{self.url}: the experiment's loops are {self.loops} (outermost first, with their "
                             f"counts). {NAME} reads a time loop, an XY position loop, or one of each")
        self.timepoints, self.positions = (times or [1])[0], (points or [1])[0]
        if self.timepoints * self.positions != self.frames:
            raise ValueError(f"{self.url}: the experiment's loops are {self.loops}, {self.timepoints} timepoints of "
                             f"{self.positions} positions, but the file states {self.frames} frames "
                             "(uiSequenceCount): an acquisition that was stopped early, or loops this snippet "
                             "does not read. Which frame is which timepoint is then not known")
        self._time_outside = not real or real[0][0] in (TIME, NE_TIME)

    def frame(self, t: int, p: int) -> int:
        """The ImageDataSeq number of timepoint t at position p (both from 0): the outer loop is the slow one."""
        return t * self.positions + p if self._time_outside else p * self.timepoints + t

    def _header(self, fh: BinaryIO, offset: int, name: bytes) -> tuple[int, int]:
        """(data offset, data length) of the chunk whose header is at `offset`, which must be named `name`."""
        if not 0 <= offset <= self._size - 16:
            raise ValueError(f"{self.url}: chunk {name.decode()} at {offset} is outside the file")
        magic, name_len, length = struct.unpack("<IIQ", _at(fh, self.url, offset, 16))
        start = offset + 16 + name_len
        if magic != MAGIC or name_len < len(name) or start + length > self._size:
            raise ValueError(f"{self.url}: no valid chunk header for {name.decode()} at {offset}")
        if _at(fh, self.url, offset + 16, len(name)) != name:
            raise ValueError(f"{self.url}: the chunk at {offset} is not {name.decode()}")
        return start, length

    def _chunk(self, fh: BinaryIO, offset: int, name: bytes, limit: int) -> bytes:
        start, length = self._header(fh, offset, name)
        if length > limit:
            raise ValueError(f"{self.url}: chunk {name.decode()} is {length} bytes, more than {limit}")
        return _at(fh, self.url, start, length)

    def _chunk_map(self, fh: BinaryIO) -> dict[bytes, int]:
        """Chunk name -> offset of its header, from the map the file's last 40 bytes point at."""
        tail = _at(fh, self.url, self._size - 40, 40)
        if tail[:32] != MAP_SIGNATURE:
            raise ValueError(f"{self.url}: not an ND2 file of the 'Ver3.0' chunk container (no chunk map signature "
                             "at its end): another format, the older JPEG2000-based ND2, or a truncated file")
        data = self._chunk(fh, struct.unpack("<Q", tail[32:])[0], MAP_NAME, self._size)
        chunks: dict[bytes, int] = {}
        pos = 0
        while True:     # entries: a name ending in "!", then offset and size as uint64; the signature ends them
            stop = data.find(b"!", pos)
            if stop < 0 or stop + 17 > len(data) or data[pos:stop + 1] == MAP_SIGNATURE:
                return chunks
            chunks[data[pos:stop + 1]] = struct.unpack_from("<Q", data, stop + 1)[0]
            pos = stop + 17

    def _variant(self, fh: BinaryIO, name: bytes) -> dict[str, object]:
        data = self._chunk(fh, self._chunks[name], name, MAX_META)
        try:
            return _lite_variant(data, 0, len(data))
        except ValueError as e:
            raise ValueError(f"{self.url}: {name.decode()}: {e}") from None

    def voxel_size_nm(self, fh: BinaryIO) -> dict[str, float] | None:
        """y and x from the calibration chunk, or None when the file states no valid pixel size."""
        if CALIBRATION not in self._chunks:
            return None
        cal = self._variant(fh, CALIBRATION).get("SLxCalibration")
        um = cal.get("dCalibration") if isinstance(cal, dict) else None
        # dAspect other than 1 is not interpreted (which axis it scales is not documented): no voxel size
        if (isinstance(cal, dict) and cal.get("bValid") is True and isinstance(um, float)
                and math.isfinite(um) and um > 0 and cal.get("dAspect", 1.0) == 1.0):
            return {"y": um * 1000.0, "x": um * 1000.0}
        return None

    def rows(self, fh: BinaryIO, frame: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of every component of one frame at full width, (c, rows, x): one byte range."""
        comp, ny, nx = self.shape
        if frame not in self._starts:
            name = FRAME % frame
            start, length = self._header(fh, self._chunks[name], name)
            if length < STAMP + ny * self._stride:
                raise ValueError(f"{self.url}: {name.decode()} holds {length} bytes, less than a time stamp and "
                                 f"{ny} rows of {self._stride} bytes")
            self._starts[frame] = start + STAMP
        buf = _at(fh, self.url, self._starts[frame] + lo * self._stride, (hi - lo) * self._stride)
        block = np.frombuffer(buf, np.uint8).reshape(hi - lo, self._stride)[:, :self._packed]   # drop row padding
        return np.ascontiguousarray(block).view(self._stored).reshape(hi - lo, nx, comp).transpose(2, 0, 1)


# -- the table

def _table_rows(path: str, url: str, raw_name: str) -> dict[int, list[Row]]:
    """The rows of the staged table that name the raw file `raw_name`, by position (locationStr as a number)."""
    wanted = raw_name.encode()
    out: dict[int, list[Row]] = {}
    with open(path, "rb") as fh:
        columns = fh.readline().rstrip(b"\r\n").decode("utf-8", "replace").split("\t")
        if any(columns.count(c) != 1 for c in COLUMNS):
            raise ValueError(f"{url}: the first line must name the tab-separated columns {', '.join(COLUMNS)}, each "
                             f"once; it names {_some(columns, 30)}")
        raw, loc, ts, xs, ys, mask = (columns.index(c) for c in COLUMNS)
        others: set[bytes] = set()
        for number, line in enumerate(fh, 2):
            if wanted not in line and out:      # most rows are another file's: no need to split them
                continue
            parts = line.rstrip(b"\r\n").split(b"\t")
            if parts == [b""]:
                continue
            if len(parts) != len(columns):
                raise ValueError(f"{url}: line {number} has {len(parts)} fields, the header {len(columns)}")
            if parts[raw] != wanted:
                if not out and len(others) <= LISTED:   # until a row of this file is met: what the table names
                    others.add(parts[raw])
                continue
            try:
                row = (int(parts[ts]), float(parts[xs]), float(parts[ys]), parts[mask].decode("utf-8"), number)
                position = int(parts[loc])
                if not (math.isfinite(row[1]) and math.isfinite(row[2])):
                    raise ValueError("a centre that is not finite")
            except ValueError as e:
                raise ValueError(f"{url}: line {number}: {e} (locationStr {_cut(parts[loc].decode('latin-1'))}, ts "
                                 f"{_cut(parts[ts].decode('latin-1'))}, xs {_cut(parts[xs].decode('latin-1'))}, ys "
                                 f"{_cut(parts[ys].decode('latin-1'))})") from None
            out.setdefault(position, []).append(row)
    if not out:
        names = sorted(n.decode("utf-8", "replace") for n in others)
        raise ValueError(f"{url}: no row's rawImageSourceFile is {raw_name!r}, the name of the ND2 file. The table "
                         f"names {_some(names)}")
    return out


def _offers(rows: dict[int, list[Row]]) -> str:
    """The positions a table has rows for, for an error."""
    parts = [f"{p} ({len(r)} masks, ts {min(x[0] for x in r)}-{max(x[0] for x in r)})" for p, r in sorted(rows.items())]
    return ", ".join(parts[:LISTED]) + (f", ... ({len(parts)} in all)" if len(parts) > LISTED else "")


# -- the array

def _span(index: int | slice, n: int) -> tuple[int, int, object]:
    """(lo, hi, selection within [lo, hi)) of one axis of a region."""
    if not isinstance(index, slice):
        i = range(n)[index]             # IndexError when out of range, like numpy
        return i, i + 1, 0
    r = range(n)[index]
    if len(r) == 0:
        return 0, 0, slice(0, 0)
    lo, hi = min(r[0], r[-1]), max(r[0], r[-1]) + 1
    return lo, hi, slice(None) if r.step == 1 else np.asarray(r) - lo


class _Series:
    """The timepoints of one position as z: the frames (zcyx) or, with `rows`, the masks painted on them (zyx)."""
    access = "plane"    # a plane is a frame of the file (its chunk header is read first) or its own mask files

    def __init__(self, reader: _Reader, nd2: _Nd2, position: int, rows: list[Row] | None, table: str, root: str):
        self._reader, self._nd2, self._p = reader, nd2, position - 1
        self._root, self._table = root, table
        comp, ny, nx = nd2.shape
        self.voxel_size_nm: dict[str, float] | None = None      # y and x; z is a timepoint, not a length
        self._labels = rows is not None
        if rows is None:
            self.axes, self.dtype = "zcyx", nd2.dtype
            self.shape: tuple[int, ...] = (nd2.timepoints, comp, ny, nx)
            self.voxel_size_nm = reader.use(nd2.url, nd2.voxel_size_nm)
            return
        self.axes, self.dtype = "zyx", np.dtype(np.uint8)
        self.shape = (nd2.timepoints, ny, nx)
        anchor = root.rstrip("/").rsplit("/", 1)[-1]
        self._cells: dict[int, list[tuple[int, int, str]]] = {}     # timepoint -> (centre row, column, mask url)
        self._window: tuple[int, int] | None = None                 # (height, width) of a mask, once one was read
        self._masks: dict[str, np.ndarray] = {}
        for ts, xs, ys, path, number in rows:
            if not 1 <= ts <= nd2.timepoints:
                raise ValueError(f"{table}: line {number} has ts {ts}, but position {position} of {nd2.url} has the "
                                 f"timepoints 1-{nd2.timepoints} ({nd2.loops})")
            parts = path.split("/")
            if anchor not in parts[:-1] or any(p in ("", ".", "..") for p in parts) or "::" in path:
                raise ValueError(f"{table}: line {number}: the mask's path {_cut(path)} has no folder {anchor!r}, the "
                                 f"last folder of params.masks ({root}), below which the rest of the path is looked "
                                 "up; or it has an empty, '.' or '..' part")
            url = root + "/".join(parts[parts.index(anchor) + 1:])
            # MATLAB's round (halves up, the coordinates are positive) and its pixel numbers from 1
            self._cells.setdefault(ts - 1, []).append((math.floor(ys + 0.5) - 1, math.floor(xs + 0.5) - 1, url))
        self._first = self._cells[min(self._cells)][0][2]

    def _mask(self, url: str) -> np.ndarray:
        """The cell pixels of one mask file, (height, width) bool."""
        if url in self._masks:
            return self._masks[url]

        def work(fh: BinaryIO) -> np.ndarray:
            fh.seek(0)                              # tifffile reads a handle from where it stands
            try:
                tif = tifffile.TiffFile(fh)
            except tifffile.TiffFileError as e:
                raise ValueError(f"{url}: not a TIFF ({e}); the table's masks are single-page TIFFs") from None
            with tif:
                page = tif.pages[0]
                photometric = int(page.photometric)
                if len(tif.pages) != 1 or page.ndim != 2 or page.dtype.kind not in "biu" or photometric not in (0, 1):
                    raise ValueError(f"{url}: {len(tif.pages)} page(s), the first {page.dtype} {tuple(page.shape)} "
                                     f"with photometric {photometric}; a mask is one MINISWHITE or MINISBLACK page "
                                     "of an integer or boolean type, (y, x)")
                data = np.asarray(page.asarray())
                return data == 0 if photometric == 0 else data != 0     # MINISWHITE: 0 is white, the cell

        cells = self._reader.use(url, work)
        if self._window is None and url == self._first:
            if cells.shape[0] % 2 != 1 or cells.shape[1] % 2 != 1:
                raise ValueError(f"{url}: a mask of {cells.shape[0]} x {cells.shape[1]} (y, x); a window is placed "
                                 "about its centre pixel and needs an odd height and width")
            self._window = (int(cells.shape[0]), int(cells.shape[1]))
        elif cells.shape != self._size():
            raise ValueError(f"{url}: a mask of {cells.shape[0]} x {cells.shape[1]} (y, x), but the first of this "
                             f"position ({self._first}) is {self._size()[0]} x {self._size()[1]}: the windows of "
                             "one array must be of one size")
        if len(self._masks) >= CACHED:
            del self._masks[next(iter(self._masks))]
        self._masks[url] = cells
        return cells

    def _size(self) -> tuple[int, int]:
        """(height, width) of the masks' window: that of the position's first mask."""
        if self._window is None:
            self._mask(self._first)
        assert self._window is not None
        return self._window

    def _painted(self, t: int, ylo: int, yhi: int, xlo: int, xhi: int) -> np.ndarray:
        """Rows [ylo, yhi) and columns [xlo, xhi) of timepoint t's label: 1 where a mask whose window meets the
        box has a cell pixel. Only those masks are read."""
        out = np.zeros((yhi - ylo, xhi - xlo), np.uint8)
        cells = self._cells.get(t, [])
        if not cells or out.size == 0:
            return out
        h, w = self._size()
        for cy, cx, url in cells:
            y0, x0 = cy - h // 2, cx - w // 2
            a, b, c, d = max(y0, ylo), min(y0 + h, yhi), max(x0, xlo), min(x0 + w, xhi)
            if a < b and c < d:
                out[a - ylo:b - ylo, c - xlo:d - xlo] |= self._mask(url)[a - y0:b - y0, c - x0:d - x0]
        return out

    def _plane(self, t: int, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self.shape[-2:]
        ylo, yhi, ysel = _span(region.get("y", slice(None)), ny)
        xlo, xhi, xsel = _span(region.get("x", slice(None)), nx)
        if self._labels:
            block, picks = self._painted(t, ylo, yhi, xlo, xhi), [ysel, xsel]
        else:
            nd2, frame = self._nd2, self._nd2.frame(t, self._p)
            block = (self._reader.use(nd2.url, lambda fh: nd2.rows(fh, frame, ylo, yhi)) if yhi > ylo
                     else np.empty((nd2.shape[0], 0, nx), self.dtype))
            picks = [region.get("c", slice(None)), ysel, region.get("x", slice(None))]
        for axis in reversed(range(len(picks))):        # from the last axis, so an integer pick moves no later one
            block = block[(slice(None),) * axis + (picks[axis],)]
        return np.array(block, dtype=self.dtype, order="C")    # a copy: it does not hold the file's bytes

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[z], region)     # IndexError when out of range, like numpy
        planes = [self._plane(t, region) for t in range(self.shape[0])[z]]
        if planes:
            return np.stack(planes)
        index = tuple(region.get(a, slice(None)) for a in self.axes[1:])
        return np.empty((0, *self.shape[1:]), self.dtype)[(slice(None), *index)]


def _base(url: str) -> str:
    return url.rstrip("/").rsplit("/", 1)[-1]


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    read, position = params.get("read", "frames"), params.get("position")
    table, root = params.get("table"), params.get("masks")
    if read not in ("frames", "masks"):
        raise ValueError(f"params.read is 'frames' (one position's frames, zcyx: the default) or 'masks' (the ROI "
                         f"masks a table places on them, zyx), got {read!r}")
    if len(src.urls) != 1 or "::" in src.urls[0][src.urls[0].find("://") + 3:]:
        raise ValueError(f"{NAME} reads one ND2 file by its plain url (a label array takes its raw's url); got "
                         f"{len(src.urls)} urls: {_some(list(src.urls), 4)}")
    if position is not None and (isinstance(position, bool) or not isinstance(position, int)):
        raise ValueError(f"params.position is the XY position's number from 1, an integer; got {position!r}")
    for key, value in (("table", table), ("masks", root)):
        if (value is not None) != (read == "masks") or (value is not None and not (isinstance(value, str) and value)):
            raise ValueError(f"params.{key} is {value!r}. `read: masks` needs params.table, the url of the "
                             f"tab-separated table of the masks (columns {', '.join(COLUMNS)}), and params.masks, "
                             "the url of the folder the masks lie below (its last folder is one of the folders of "
                             "the table's imageFilePathMask, e.g. 'https://host/set/mask/' for "
                             "'data/mask/a/b/MASK_1.tif' -> 'https://host/set/mask/a/b/MASK_1.tif'); an array of "
                             "frames takes neither")
    reader = _Reader(io)
    url = src.urls[0]
    nd2 = reader.use(url, lambda fh: _Nd2(fh, url))
    rows = _table_rows(reader.staged(table), table, _base(url)) if read == "masks" else None
    has = "" if rows is None else f" The table has masks of this file at the positions {_offers(rows)}."
    if position is None and nd2.positions == 1:
        position = 1
    if position is None or not 1 <= position <= nd2.positions:
        raise ValueError(f"params.position is {position!r}, but {url} has the positions 1-{nd2.positions} "
                         f"(experiment loops, outermost first: {nd2.loops}; {nd2.timepoints} timepoints each). An "
                         f"array is one position.{has}")
    if rows is not None and position not in rows:
        raise ValueError(f"{table} has no mask at position {position} of {_base(url)}.{has}")
    root = root if root is None or root.endswith("/") else root + "/"
    return _Series(reader, nd2, position, None if rows is None else rows[position], table or "", root or "")
