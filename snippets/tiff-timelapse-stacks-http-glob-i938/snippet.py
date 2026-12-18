"""Single-channel time-lapse TIFF stacks, one file per well or field, chosen by `<dir url>/::<glob>` over an HTTP
directory index (or a zip member glob, or plain urls): every frame of every file is one plane of a zyx array,
files in name order, frames in file order. `partner` reads, for each file the urls name, the file whose url is
that url with some texts replaced (a mask stack in another folder under another extension), in the same order.

Written for Micro-Manager MMStack files of about 1 GB (192 frames of 2054 x 2456 uint8) and the ImageJ stacks
of masks made from them. Neither is fetched whole:

- A Micro-Manager file keeps each frame behind its own IFD, with that frame's metadata between the frames, so
  the frames are not one run and the IFDs lie 5 MB apart. Its header names an index map (frame -> IFD offset),
  which is read instead of the IFD chain. A frame's IFD is read when a plane of it is.
- An ImageJ stack states its number of images in the first IFD and keeps the planes one after another behind
  it, as ImageJ itself reads them; the IFDs at the end of the file are not asked for.
- Any other TIFF is read by its tifffile series (every IFD), uncompressed strips by range and anything else a
  page at a time.

`open_array` reads the first file's header and takes every file to have its number of frames; each other file's
header is read, and compared, when a plane of it is asked for. With `frames_differ` it reads every header at open,
a few at once, and each file has its own number of frames. `read` fetches the rows a region covers.
"""
import struct
from bisect import bisect_right
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatchcase
from typing import BinaryIO, Callable, NamedTuple, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-timelapse-stacks-http-glob-i938"
GLOB_CHARS = "*?["
PLANE_AXES = "TZQI"                 # tifffile's letters for a run of pages read as planes: time, depth, unnamed
UNIT_NM = {"nm": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "microns": 1e3, "mm": 1e6, "cm": 1e7,
           "m": 1e9, "inch": 25.4e6}        # ImageJ's `unit=`, in nm; µ as U+00B5 and as the Greek letter
MICRON = ("um", "µm", "μm", "micron", "microns")
CM_NM = 1e7
UINT32_MAX = 0xFFFFFFFF             # the resolution Micro-Manager writes for a pixel size of 0 (1 / 0, cast)
MM_INDEX_HEADER = 54773648          # at byte 8 of a Micro-Manager file, before the index map's offset
MM_INDEX_MAGIC = 3453623            # at the index map, before its number of entries
SAMPLE_KINDS = {1: "u", 2: "i", 3: "f"}     # TIFF SampleFormat -> numpy kind
PARALLEL = 4                        # headers read at once (io bounds the requests in flight)
SHOWN = 8                           # how many names an error quotes
S = TypeVar("S")
T = TypeVar("T")


class _Strips(NamedTuple):
    """A plane stored as uncompressed strips of whole rows, which `_rows` reads by range."""
    offsets: tuple[int, ...]        # where each strip begins in the file
    per: int                        # rows per strip (the last may have fewer)


class _File(NamedTuple):
    """What one file's header says. Exactly one of `run`, `ifds` and `pages` is set."""
    url: str
    n: int                          # planes
    yx: tuple[int, int]
    stored: str                     # dtype as stored ('|u1', '>u2')
    order: str                      # the file's byte order, '<' or '>' ('=' where tifffile names neither)
    run: int | None                 # ImageJ stack: offset of plane 0, the others following it
    ifds: tuple[int, ...] | None    # Micro-Manager: the IFD offset of each frame, in frame order
    pages: tuple[_Strips | int, ...] | None     # other: each plane's strips, or the index of a page decoded whole
    staged: bool                    # fetched whole (a deflated zip member, a server without Range)


class _Planes:
    """The planes of the files end to end, as zyx."""

    axes = "zyx"

    def __init__(self, io: IO, urls: list[str], files: list[_File | None], voxel: dict[str, float] | None):
        """`files`: every file's header, or the first one's alone. A file without one is taken to have the first
        file's number of planes, and its header is read and compared when a plane of it is asked for."""
        self._io, self._urls, self._files = io, urls, files
        first = self._first = files[0]
        self._starts = [0]          # file k holds planes starts[k] .. starts[k + 1] - 1
        for f in files:
            self._starts.append(self._starts[-1] + (f or first).n)
        self.shape: tuple[int, ...] = (self._starts[-1], *first.yx)
        self.dtype = np.dtype(first.stored).newbyteorder("=")
        self.voxel_size_nm = voxel
        known = [f for f in files if f is not None]
        whole = any(isinstance(p, int) for f in known for p in f.pages or ())
        self.access = "file" if any(f.staged for f in known) else "plane" if whole else "chunk"
        self._at: int | None = None                         # the file whose handle is open
        self._fh: BinaryIO | None = None
        self._tif: tifffile.TiffFile | None = None          # over _fh, once a page of it is decoded whole
        self._frames: dict[tuple[int, int], _Strips] = {}   # the Micro-Manager frames whose IFD was read
        self._decoded: tuple[int, int, np.ndarray] | None = None    # the last page decoded whole

    def __del__(self) -> None:      # the harness never closes arrays; the open file's handle goes with the array
        if getattr(self, "_fh", None) is not None:
            self._close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        nz, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        if not isinstance(z, slice):
            return self._window(range(nz)[z], y, x)         # IndexError when out of range, like numpy
        parts = [self._window(k, y, x) for k in range(nz)[z]]
        if not parts:
            return np.empty((0, ny, nx), self.dtype)[:, y, x]
        return np.stack(parts)

    def _window(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """Plane k at [y, x], fetching only the rows the window covers where the plane is uncompressed strips."""
        ny, nx = self.shape[1:]
        rows = range(ny)[y] if isinstance(y, slice) else range(range(ny)[y], range(ny)[y] + 1)
        cols = range(nx)[x] if isinstance(x, slice) else range(range(nx)[x], range(nx)[x] + 1)
        keep = (slice(None) if isinstance(y, slice) else 0, slice(None) if isinstance(x, slice) else 0)
        if len(rows) == 0 or len(cols) == 0:
            return np.empty((len(rows), len(cols)), self.dtype)[keep]
        y0, y1 = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        f = bisect_right(self._starts, k) - 1
        file, i = self._file(f), k - self._starts[f]
        plane = self._plane(f, i)
        if isinstance(plane, _Strips):
            band = _rows(self._handle(f), file.url, plane, np.dtype(file.stored), nx, y0, y1)
            band = band.astype(self.dtype, copy=False)
        else:
            band = self._whole(f, plane)[y0:y1]
        return band[np.ix_(np.asarray(rows) - y0, np.asarray(cols))][keep]

    def _file(self, f: int) -> _File:
        """File f's header, read on its first use and compared with the first file's."""
        file = self._files[f]
        if file is None:
            file, first = _header(self._io, self._urls[f], False)[0], self._first
            if _kind(file) != _kind(first):
                raise ValueError(
                    f"{file.url}: pages of {_shown(file)}, the first file's are of {_shown(first)} ({first.url}). "
                    "The files of one array share a page size and dtype: name this file in `exclude` (in every "
                    "array paired with this one too) and bind the files of its kind as their own array")
            if file.n != first.n:
                raise ValueError(
                    f"{file.url}: {file.n} frames, the first file has {first.n} ({first.url}). Without "
                    "`frames_differ` only the first file's header is read at open and every file is taken to "
                    "have its number of frames. Set `frames_differ: true` (in every array paired with this one "
                    "too), which reads every file's header at open and gives each file its own frames; or name "
                    "this file in `exclude` and bind it as its own array")
            self._files[f] = file
        return file

    def _plane(self, f: int, i: int) -> _Strips | int:
        """Where plane i of file f lies: its strips, or the index of the page to decode whole."""
        file = self._file(f)
        ny, nx = file.yx
        if file.pages is not None:
            return file.pages[i]
        if file.run is not None:
            return _Strips((file.run + i * ny * nx * np.dtype(file.stored).itemsize,), ny)
        if (f, i) not in self._frames:      # a Micro-Manager frame: its IFD says where its pixels are
            got = _ifd(self._handle(f), file.ifds[i], file.order)
            frame = _frame(got[0], file.order) if got is not None else None
            if frame is None or frame[:2] != (file.yx, file.stored):
                raise ValueError(f"{file.url}: frame {i} (IFD at byte {file.ifds[i]}) is not one uncompressed strip "
                                 f"of {file.yx} {file.stored}, as the file's first frame is")
            self._frames[(f, i)] = _Strips((frame[2],), ny)
        return self._frames[(f, i)]

    def _whole(self, f: int, index: int) -> np.ndarray:
        """Page `index` of file f, decoded: for the pages that are not uncompressed strips."""
        if self._decoded is not None and self._decoded[:2] == (f, index):
            return self._decoded[2]
        self._decoded = None        # one plane held at a time
        fh = self._handle(f)
        if self._tif is None:
            fh.seek(0)              # tifffile takes the handle's position as the file's start
            self._tif = tifffile.TiffFile(fh)
        data = np.asarray(self._tif.pages[index].asarray())
        if data.shape != self.shape[1:] or data.dtype != self.dtype:
            raise ValueError(f"{self._urls[f]}: page {index} decodes to {data.dtype} {data.shape}, not "
                             f"{self.dtype} {self.shape[1:]}")
        self._decoded = (f, index, data)
        return data

    def _handle(self, f: int) -> BinaryIO:
        """File f, open. One file is open at a time: an array may be hundreds of files."""
        if self._at != f or self._fh is None:
            self._close()
            self._fh, self._at = _opened(self._io, self._urls[f])[0], f
        return self._fh

    def _close(self) -> None:
        if self._tif is not None:
            self._tif.close()
        if self._fh is not None:
            self._fh.close()
        self._tif = self._fh = self._at = None


def _opened(io: IO, url: str) -> tuple[BinaryIO, bool]:
    """The file read by range, or staged whole where ranges won't do; and whether it was staged."""
    try:
        return io.open(url), False
    except NeedsFetch:
        return open(io.fetch(url), "rb"), True


def _rows(fh: BinaryIO, url: str, plane: _Strips, stored: np.dtype, nx: int, y0: int, y1: int) -> np.ndarray:
    """Rows y0..y1-1 of a plane at full width, as the file stores them: one read per strip touched."""
    per, row = plane.per, nx * stored.itemsize
    parts = []
    for i in range(y0 // per, -(-y1 // per)):
        a, b = max(y0, i * per), min(y1, (i + 1) * per)
        fh.seek(plane.offsets[i] + (a - i * per) * row)
        data = fh.read((b - a) * row)
        if len(data) != (b - a) * row:
            raise ValueError(f"{url}: the file ends inside a plane (rows {a}..{b - 1} of the strip at byte "
                             f"{plane.offsets[i]})")
        parts.append(np.frombuffer(data, stored).reshape(b - a, nx))
    return parts[0] if len(parts) == 1 else np.concatenate(parts)


def _ifd(fh: BinaryIO, offset: int, order: str) -> tuple[dict[int, int | None], int] | None:
    """A classic TIFF's IFD at `offset`: each tag's value where it is one SHORT or LONG (held in the entry
    itself), else None; and the next IFD's offset. None when the file ends before the IFD does."""
    fh.seek(offset)
    head = fh.read(2)
    if len(head) != 2:
        return None
    n = struct.unpack(order + "H", head)[0]
    body = fh.read(12 * n + 4)
    if len(body) != 12 * n + 4:
        return None
    tags: dict[int, int | None] = {}
    for i in range(n):
        code, kind, count = struct.unpack_from(order + "HHI", body, 12 * i)
        value = None
        if count == 1 and kind in (3, 4):
            value = struct.unpack_from(order + ("H" if kind == 3 else "I"), body, 12 * i + 8)[0]
        tags.setdefault(code, value)
    return tags, struct.unpack_from(order + "I", body, 12 * n)[0]


def _frame(tags: dict[int, int | None], order: str) -> tuple[tuple[int, int], str, int] | None:
    """(yx, stored dtype, offset of the pixels) of an IFD whose image is one uncompressed strip of whole-byte,
    single-sample rows, else None."""
    nx, ny, bits, at, length = (tags.get(code) for code in (256, 257, 258, 273, 279))
    kind = SAMPLE_KINDS.get(tags.get(339, 1))
    plain = all(tags.get(code, 1) == 1 for code in (259, 266, 277, 317))    # compression, fill order, samples,
    if (not plain or 322 in tags or 324 in tags or kind is None            # predictor; no tiles
            or not nx or not ny or not at or bits not in (8, 16, 32, 64) or (kind == "f" and bits < 32)):
        return None
    dtype = np.dtype(f"{order}{kind}{bits // 8}")
    if length != ny * nx * dtype.itemsize:
        return None
    return (ny, nx), dtype.str, at


def _micromanager(fh: BinaryIO, url: str, size: int, order: str, staged: bool) -> _File | None:
    """A Micro-Manager file of one channel, one z and one position, by its index map: the IFD offset of every
    frame in one read. None for a file without the map or with more axes (it is then read by its series)."""
    fh.seek(8)
    head = fh.read(8)
    if len(head) != 8:
        return None
    magic, at = struct.unpack(order + "II", head)
    if magic != MM_INDEX_HEADER or not 16 <= at <= size - 8:
        return None
    fh.seek(at)
    magic, n = struct.unpack(order + "II", fh.read(8))
    if magic != MM_INDEX_MAGIC or n < 1 or at + 8 + 20 * n > size:
        return None
    entries = np.frombuffer(fh.read(20 * n), order + "u4").reshape(n, 5)    # channel, slice, frame, position, IFD
    entries = entries[entries[:, 4] != 0]           # the map is laid out for the planned frames: 0 = not written
    if len(entries) == 0 or any(len(np.unique(entries[:, col])) != 1 for col in (0, 1, 3)):
        return None
    frames = entries[:, 2]
    if len(np.unique(frames)) != len(frames):
        return None
    ifds = tuple(int(v) for v in entries[np.argsort(frames, kind="stable"), 4])
    got = _ifd(fh, ifds[0], order)
    first = _frame(got[0], order) if got is not None else None
    if first is None:
        return None
    yx, stored, _ = first
    if max(ifds) + yx[0] * yx[1] * np.dtype(stored).itemsize > size:
        raise ValueError(f"{url}: the Micro-Manager index map names a frame at byte {max(ifds)}, past the end of "
                         f"the file ({size} bytes): the file is cut short")
    return _File(url, len(ifds), yx, stored, order, None, ifds, None, staged)


def _imagej(tif: tifffile.TiffFile, fh: BinaryIO, url: str, size: int, staged: bool) -> _File | None:
    """An ImageJ stack that the first IFD describes whole, else None (the file is then read by its series).

    ImageJ writes the planes of a stack one after another behind the first IFD and the IFDs of planes 1.. after
    the last plane; reading a file whose description states `images=`, it ignores those IFDs and takes plane i
    at the first data offset + i * plane size. This asks for the same without the end of the file: a
    single-channel stack, the first page one uncompressed strip, and every plane lying before the next IFD and
    inside the file. A hyperstack of frames and slices is time point by time point, z fastest."""
    meta = tif.imagej_metadata if tif.is_imagej else None
    if not meta or tif.is_bigtiff or tif.byteorder not in "<>":
        return None
    got = _ifd(fh, tif.pages.first.offset, tif.byteorder)
    first = _frame(got[0], tif.byteorder) if got is not None else None
    if got is None or first is None:
        return None
    counts = [meta.get(key, 1) for key in ("frames", "slices", "channels")]
    if any(isinstance(v, bool) or not isinstance(v, int) or v < 1 for v in counts) or counts[2] != 1:
        return None
    n = counts[0] * counts[1]
    images = meta.get("images", n)
    if n == 1 and isinstance(images, int) and not isinstance(images, bool) and images > 1:
        n = images                  # `images=` alone: ImageJ reads them as slices
    if images != n:
        return None                 # a count the description contradicts
    yx, stored, start = first
    end = start + n * yx[0] * yx[1] * np.dtype(stored).itemsize
    if end > size or (got[1] and got[1] < end):
        return None                 # cut short, or an IFD among the planes: they are not one run
    return _File(url, n, yx, stored, tif.byteorder, start, None, None, staged)


def _series(tif: tifffile.TiffFile, url: str, staged: bool) -> _File:
    """Any other TIFF, by its one tifffile series: YX pages along time or depth."""
    if len(tif.series) != 1:
        raise ValueError(f"{url}: {len(tif.series)} series ("
                         + ", ".join(f"{t.axes} {tuple(t.shape)}" for t in tif.series[:SHOWN])
                         + f"); {NAME} reads files of one series, so that no image of a file is passed over")
    s = tif.series[0]
    axes, shape = s.axes, tuple(s.shape)
    if len(axes) < 2 or axes[-2:] != "YX" or any(a not in PLANE_AXES for a in axes[:-2]):
        raise ValueError(f"{url}: tifffile axes {axes!r} {shape}; {NAME} reads single-channel stacks, YX pages "
                         "along time or depth (YX, TYX, ZYX, TZYX): no channel axis and no samples")
    yx, n = shape[-2:], int(np.prod(shape[:-2], dtype=np.int64))
    pages = list(s.pages)
    if len(pages) != n or any(p is None or tuple(p.shape) != yx or not isinstance(p.index, int) for p in pages):
        raise ValueError(f"{url}: series {axes} {shape} is not stored as one YX page per plane in this file "
                         f"({len(pages)} pages)")
    dtype = np.dtype(pages[0].dtype)
    if any(np.dtype(p.dtype) != dtype for p in pages):
        raise ValueError(f"{url}: the pages differ in dtype ({sorted({str(p.dtype) for p in pages})})")
    planes = tuple(_Strips(tuple(p.dataoffsets), _strip_rows(p)) if _plain(tif, p) else p.index for p in pages)
    order = tif.byteorder if tif.byteorder in "<>" else "="
    return _File(url, n, yx, dtype.newbyteorder(order).str, order, None, None, planes, staged)


def _strip_rows(page: tifffile.TiffPage | tifffile.TiffFrame) -> int:
    key = page.keyframe
    return max(1, min(int(key.rowsperstrip or key.imagelength), int(key.imagelength)))


def _plain(tif: tifffile.TiffFile, page: tifffile.TiffPage | tifffile.TiffFrame) -> bool:
    """True for a page of uncompressed strips, one sample of whole bytes per pixel, each strip as long as its
    rows: the layout `_rows` reads by range."""
    key = page.keyframe
    if (key.is_tiled or key.compression != 1 or key.predictor != 1 or key.fillorder != 1
            or key.samplesperpixel != 1 or key.imagedepth != 1 or key.dtype is None
            or key.bitspersample != key.dtype.itemsize * 8 or tif.byteorder not in "<>"):
        return False
    ny, nx = key.imagelength, key.imagewidth
    per, row = _strip_rows(page), nx * key.dtype.itemsize
    offsets, counts = page.dataoffsets, page.databytecounts
    strips = -(-ny // per)
    return (len(offsets) == strips and len(counts) == strips
            and all(counts[i] == (min(ny, (i + 1) * per) - i * per) * row for i in range(strips)))


def _pixel_size(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """y and x in nm, for a TIFF whose ImageJ description names a unit of length, read as ImageJ reads it:
    X/YResolution is pixels per that unit, or, where ResolutionUnit is centimetre and the unit a micron (what
    Micro-Manager writes), pixels per cm. A resolution of 2^32 - 1 is what Micro-Manager writes for a pixel
    size of 0, an uncalibrated set-up: None, as for any other TIFF, whose tags describe print size."""
    meta = tif.imagej_metadata if tif.is_imagej else None
    if not meta:
        return None
    unit = str(meta.get("unit", "")).strip().replace("\\u00B5", "µ").replace("\\u00b5", "µ")
    unit = unit if unit in UNIT_NM else unit.lower()
    nm = UNIT_NM.get(unit)
    if not nm:
        return None
    tags = tif.pages.first.tags
    if unit in MICRON and "ResolutionUnit" in tags and int(tags["ResolutionUnit"].value) == 3:
        nm = CM_NM
    out: dict[str, float] = {}
    for a, name in (("y", "YResolution"), ("x", "XResolution")):
        num, den = tags[name].value if name in tags else (0, 0)
        if num and den and num < UINT32_MAX:
            out[a] = nm * den / num
    return out if len(out) == 2 else None


def _header(io: IO, url: str, first: bool) -> tuple[_File, dict[str, float] | None]:
    """What the file at `url` holds, and (for the first file of an array) its pixel size."""
    fh, staged = _opened(io, url)
    try:
        size = fh.seek(0, 2)
        fh.seek(0)
        head = fh.read(4)
        order = {b"II": "<", b"MM": ">"}.get(head[:2])
        version = struct.unpack(order + "H", head[2:4])[0] if order and len(head) == 4 else None
        if version not in (42, 43):
            raise ValueError(f"{url}: not a TIFF (it begins {head!r})")
        file = _micromanager(fh, url, size, order, staged) if version == 42 else None
        voxel = None
        if file is None or first:   # a Micro-Manager file past the first costs its header block and no more
            fh.seek(0)              # tifffile takes the handle's position as the file's start
            with tifffile.TiffFile(fh) as tif:
                if file is None:
                    file = _imagej(tif, fh, url, size, staged) or _series(tif, url, staged)
                voxel = _pixel_size(tif) if first else None
        return file, voxel
    finally:
        fh.close()


def _kind(file: _File) -> tuple[tuple[int, int], np.dtype]:
    """What the files of one array share: page size and dtype (in native byte order)."""
    return file.yx, np.dtype(file.stored).newbyteorder("=")


def _shown(file: _File) -> str:
    return f"{file.yx[0]}x{file.yx[1]} {_kind(file)[1]}"


def _each(work: Callable[[S], T], items: list[S]) -> list[T]:
    """`work` on each item, several at once when there are several (every file is a request or two of its own,
    and io bounds those in flight); the results in the items' order."""
    if len(items) < 2:
        return [work(item) for item in items]
    with ThreadPoolExecutor(PARALLEL) as pool:
        return list(pool.map(work, items))


def _split(url: str) -> tuple[str, str | None]:
    """(container or file url, member or glob after `::`, None for a plain url)."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    """The file name of a url: what follows its last `/` (or the `::` of a member at a zip's top level)."""
    container, member = _split(url)
    return (member if member is not None else container).rsplit("/", 1)[-1]


def _quote(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


def _partner(url: str, pairs: list[list[str]]) -> str:
    """The url with each pair's first text replaced by its second, in order. Each occurs exactly once."""
    out = url
    for old, new in pairs:
        if out.count(old) != 1:
            raise ValueError(f"partner: {old!r} occurs {out.count(old)} times in {out}"
                             + (f" (from {url})" if out != url else "") + "; a text to replace must occur "
                             "exactly once in the url of every file, so that the partner is named without a guess")
        out = out.replace(old, new)
    return out


def _missing(io: IO, partners: list[str]) -> None:
    """Raise when a partner is not in the listing of its folder or zip, with what that holds."""
    folders: dict[str, list[str]] = {}
    for url in partners:
        container, member = _split(url)
        if member is None:
            container, _, member = url.rpartition("/")
            container += "/"
        folders.setdefault(container, []).append(member)
    for container, wanted in folders.items():
        there = io.list(container)
        absent = [n for n in wanted if n not in there]
        if there and absent:
            raise ValueError(f"partner: {len(absent)} of {len(wanted)} files named in {container} are not there: "
                             f"{_quote(absent)}; it holds {_quote([n for n in there if not n.endswith('/')])}")


def _files(src: Source, io: IO) -> list[str]:
    """The urls of the files read, in plane order: each glob url as its matches sorted by name, the urls in
    binding order; without those `exclude` names; each replaced by its partner when `partner` is set."""
    exclude = src.params.get("exclude") or []
    if isinstance(exclude, str) or not all(isinstance(p, str) and p for p in exclude):
        raise ValueError(f"exclude must be a list of file names or fnmatch patterns, not {exclude!r}")
    pairs = src.params.get("partner") or []
    if (not isinstance(pairs, list) or not all(isinstance(p, (list, tuple)) and len(p) == 2 and p[0]
                                               and all(isinstance(t, str) for t in p) for p in pairs)):
        raise ValueError("partner must be a list of [text in the url, its replacement] pairs, e.g. "
                         f"[['/raw/', '/masks/'], ['.ome.tif', '_mask.tif']], not {pairs!r}")
    if not src.urls:
        raise ValueError(f"{NAME} needs at least one url")
    files = [u for url in src.urls for u in io.expand(url)]
    if len(set(files)) != len(files):
        raise ValueError("the urls (after glob expansion) name the same file twice: "
                         + _quote([u for u, c in Counter(files).items() if c > 1]))
    unused = [p for p in exclude if not any(fnmatchcase(_name(u), p) for u in files)]
    if unused:
        raise ValueError(f"exclude names no file of the {len(files)} the urls stand for: {_quote(unused)}; an "
                         f"entry is matched against the file name alone, e.g. {_quote([_name(u) for u in files])}")
    files = [u for u in files if not any(fnmatchcase(_name(u), p) for p in exclude)]
    if not files:
        raise ValueError("exclude leaves no file")
    if not pairs:
        return files
    partners = [_partner(u, pairs) for u in files]
    if len(set(partners)) != len(partners):
        raise ValueError("partner gives several files the same partner: "
                         + _quote([u for u, c in Counter(partners).items() if c > 1]))
    _missing(io, partners)
    return partners


def open_array(src: Source, io: IO) -> Array:
    differ = src.params.get("frames_differ", False)
    if not isinstance(differ, bool):
        raise ValueError(f"frames_differ must be true or false, not {differ!r}")
    urls = _files(src, io)
    if not differ:                  # the first header says what every file holds; each is checked when read
        first, voxel = _header(io, urls[0], True)
        return _Planes(io, urls, [first] + [None] * (len(urls) - 1), voxel)
    headers = _each(lambda k: _header(io, urls[k], k == 0), list(range(len(urls))))
    files = [f for f, _ in headers]
    kinds: dict[str, list[_File]] = {}
    for f in files:
        kinds.setdefault(_shown(f), []).append(f)
    if len(kinds) > 1:
        raise ValueError(
            f"the {len(files)} files are of {len(kinds)} kinds: "
            + "; ".join(f"{len(v)} of {kind} (e.g. {_name(v[0].url)}, {v[0].n} planes)" for kind, v in kinds.items())
            + ". The files of one array share a page size and dtype (their numbers of frames may differ): name "
            "the others in `exclude` (in every array paired with this one too) and bind them as their own array")
    return _Planes(io, urls, files, headers[0][1])
