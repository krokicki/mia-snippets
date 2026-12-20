"""A set of independent grey z stacks, one multi-page TIFF per stack, each in a folder of its own anywhere below
a deposit's file folder, named by BioStudies JSON file lists and presented as one zyx array.

The urls are the lists: JSON arrays of `{"path": ..., "size": ..., "type": "file"}`, paths relative to the
deposit's `Files/` folder. `params.glob` keeps the entries whose path matches (`params.drop` leaves some of them out, a file its host
does not have); `params.partner` keeps of those
the files that have a second file beside them (a stack and its segmentation), and `params.take: partner` makes
the array of those second files, so that two arrays bound with the same `glob` and `partner` hold the same
stacks in the same order by construction. No directory index is read.

An array has one shape, so the stacks follow each other along z in the order of their paths, each with its own
planes, on a canvas as high and as wide as the largest of them: a stack's voxels unchanged at the canvas origin,
0 beyond its height and width. The layout is `params.shapes`, the [depth, height, width] of every file; a file
that is not its entry raises when it is read. Without `shapes` the open of several files measures them and
raises an error that gives the list to copy, the voxel sizes the files state and the folders that hold each.

Written for ImageJ stacks whose description counts the planes of a z stack as `frames` (a stack saved without
its z dimension set): `params.frames: z` reads those as the z stacks their record says they are. The first IFD
is parsed here; ImageJ writes the planes one after another from the first strip offset, so a plane is read by
its byte offset, and only the rows asked for. A file that is not such a stack (another writer, compression,
BigTIFF) is read through tifffile, page by page.
"""
import json
import struct
import time
from bisect import bisect_right
from collections import Counter
from fnmatch import fnmatchcase
from operator import index
from typing import BinaryIO, Callable, NamedTuple, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zstacks-biostudies-list-canvas-i1269"
FILES = "/Files/"                   # a BioStudies deposit's file folder: a list's paths are relative to it
Z_AXES = "ZQI"                      # tifffile page axes read as z: named Z, or not named by the file (Q, I)
UNIT_NM = {"nm": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "microns": 1e3, "mm": 1e6, "cm": 1e7,
           "m": 1e9, "inch": 25.4e6}        # ImageJ's `unit=`, in nm; µ as U+00B5 and as the Greek letter
PIXEL_TOLERANCE = 1e-3              # relative difference in voxel size that counts as another voxel size
SHOWN = 6                           # how many names an error quotes
OFFERED = 16                        # how many kinds of name, folders or voxel sizes an error lists
TEXT_MAX = 1 << 16                  # bytes of the longest description or strip table parsed here
PROBE = 4096                        # bytes of each file asked for ahead when headers are measured (its first block)
BATCH = 16                          # files whose first block is asked for in one call when headers are measured
WAITS = (2, 4, 8, 16, 32, 64, 64)   # seconds before each further try of a step that failed in transit
DTYPES = {(1, 8): "u1", (1, 16): "u2", (1, 32): "u4", (2, 8): "i1", (2, 16): "i2", (2, 32): "i4", (3, 32): "f4",
          (3, 64): "f8"}            # (SampleFormat, BitsPerSample)
UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/")
T = TypeVar("T")


class TransitFailure(RuntimeError):
    """A step that still failed in transit after its last try; the message names the url and the last error."""


class NotAsListed(ValueError):
    """A file that its host does not hold as its list names it."""


class _File(NamedTuple):
    """One stack of the array, as its list names it."""
    url: str
    path: str                               # as the list writes it, for errors
    size: int | None                        # the list's byte size of the file, when it gives one


class _Head(NamedTuple):
    """What one file is, from its header."""
    shape: tuple[int, int, int]             # depth, height, width
    dtype: np.dtype                         # in native byte order
    voxel: dict[str, float] | None          # nm along y and x (and z), when the file states a unit of length
    frames: bool                            # the header counts the planes as time points, not as z
    stored: np.dtype | None                 # planes one after another from `start` in this dtype; None: by `tif`
    start: int
    tif: tifffile.TiffFile | None           # the file opened by tifffile, when its planes are decoded page by page


def _transient(e: Exception) -> bool:
    """A failure worth asking again for: the HTTP client's transport errors (timeouts, a connection dropped or
    cut inside a body, a proxy that answers 502 for the host), 5xx/429/408 answers, and the plain OSError `io`
    raises for a body of the wrong length. Told by class name: a snippet may not import the client."""
    names = {c.__name__ for c in type(e).__mro__}
    status = getattr(getattr(e, "response", None), "status_code", None)
    if "TransportError" in names or "ProxyError" in names:
        return True
    if "HTTPStatusError" in names:
        return isinstance(status, int) and (status >= 500 or status in (408, 429))
    return type(e) is OSError and e.errno is None       # not FileNotFoundError and the like: those are final


def _retry(step: Callable[[], T], url: str) -> T:
    """`step()`, tried again after each of WAITS while it fails in transit; any other error is raised at once.
    What still fails names `url`."""
    started = time.monotonic()
    for attempt in range(len(WAITS) + 1):
        try:
            return step()
        except Exception as e:      # BudgetExceeded, HostNotAllowed, a 404, ValueError: not transient
            if not _transient(e):
                raise
            if attempt == len(WAITS):
                raise TransitFailure(f"{url}: {type(e).__name__}: {e} (still failing on try {attempt + 1}, "
                                     f"{time.monotonic() - started:.0f} s after the first)") from e
        time.sleep(WAITS[attempt])
    raise AssertionError("unreachable")


class _Stacks:
    axes = "zyx"

    def __init__(self, io: IO, files: list[_File], shapes: list[tuple[int, int, int]] | None, frames_z: bool):
        self._io, self._files, self._pinned, self._frames_z = io, files, shapes, frames_z
        self._open: tuple[int, BinaryIO, _Head] | None = None     # the last file opened
        self._staged = False
        self.dtype: np.dtype = np.dtype("u1")
        self.voxel_size_nm: dict[str, float] | None = None
        head = self._file(0)[1]         # sets dtype and voxel_size_nm, file 0's
        self._shapes = shapes if shapes is not None else [head.shape]
        self._starts = [0]
        for depth, _, _ in self._shapes[:-1]:
            self._starts.append(self._starts[-1] + depth)
        self.shape: tuple[int, ...] = (self._starts[-1] + self._shapes[-1][0],
                                       max(s[1] for s in self._shapes), max(s[2] for s in self._shapes))
        # an uncompressed stack read by range costs the rows of the box; pages decoded by tifffile cost their
        # plane; a file staged with io.fetch (a host that serves no ranges) has been paid for whole
        self.access = "file" if self._staged else "chunk" if head.stored is not None else "plane"

    def __del__(self) -> None:      # the harness never closes arrays; the open file's handle goes with the array
        if getattr(self, "_open", None) is not None:
            _close(self._open[1], self._open[2])

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        picks = [region.get(a, slice(None)) for a in self.axes]
        zs, ys, xs = (_indices(p, n) for p, n in zip(picks, self.shape))
        out = np.zeros((len(zs), len(ys), len(xs)), self.dtype)
        if len(ys) and len(xs):
            rows, cols = np.asarray(ys), np.asarray(xs)
            for i, z in enumerate(zs):
                k = bisect_right(self._starts, z) - 1
                _retry(lambda: self._fill(out[i], k, z - self._starts[k], rows, cols), self._files[k].url)
        return out[tuple(slice(None) if isinstance(p, slice) else 0 for p in picks)]

    def _fill(self, out: np.ndarray, k: int, plane: int, rows: np.ndarray, cols: np.ndarray) -> None:
        """Plane `plane` of file k into `out`, the (rows, cols) of the canvas: the file's pixels where it has
        them, `out`'s zeros beyond its height and width."""
        fh, head = self._file(k)
        _, height, width = head.shape
        in_y, in_x = rows < height, cols < width
        if not in_y.any() or not in_x.any():
            return
        lo, hi = int(rows[in_y].min()), int(rows[in_y].max()) + 1
        if head.stored is not None:     # only the rows asked for, by their place in the file
            size = (hi - lo) * width * head.stored.itemsize
            fh.seek(head.start + (plane * height + lo) * width * head.stored.itemsize)
            data = fh.read(size)
            if len(data) != size:       # the planes lie inside the file (checked at open): cut in transit
                raise OSError(f"{self._files[k].url}: read gave {len(data)} of the {size} bytes of plane {plane}, "
                              f"rows {lo}..{hi - 1}")
            band = np.frombuffer(data, head.stored).reshape(hi - lo, width)
        else:
            whole = np.asarray(head.tif.series[0].pages[plane].asarray())
            if whole.shape != (height, width):
                raise ValueError(f"{self._files[k].url}: page {plane} decodes to {whole.shape}, not "
                                 f"{(height, width)}")
            band = whole[lo:hi]
        out[np.ix_(np.flatnonzero(in_y), np.flatnonzero(in_x))] = band[np.ix_(rows[in_y] - lo, cols[in_x])]

    def _file(self, k: int) -> tuple[BinaryIO, _Head]:
        """File k open, its header checked against the list, its entry of `shapes` and file 0. The file stays
        open until another is asked for."""
        if self._open is not None and self._open[0] == k:
            return self._open[1], self._open[2]
        if self._open is not None:
            _close(self._open[1], self._open[2])
            self._open = None
        fh, head, staged = _retry(lambda: _opened(self._io, self._files[k]), self._files[k].url)
        try:
            self._check(k, head)
        except BaseException:
            _close(fh, head)
            raise
        self._staged = self._staged or staged
        self._open = (k, fh, head)
        return fh, head

    def _check(self, k: int, head: _Head) -> None:
        url = self._files[k].url
        if head.frames and not self._frames_z:
            raise ValueError(_frames_error(url, head))
        if self._pinned is not None and head.shape != self._pinned[k]:
            raise ValueError(
                f"{url}: the file is {list(head.shape)} (depth, height, width) and shapes[{k}] is "
                f"{list(self._pinned[k])}. `shapes` has one entry per file in the order of the files' paths "
                f"as text; an array that pairs with another (`take: partner`) takes the other's list only when "
                f"its files have the same shapes. Leave `shapes` out to have this array's files measured")
        if k == 0:
            self.dtype, self.voxel_size_nm = head.dtype, head.voxel
            return
        if head.dtype != self.dtype:
            raise ValueError(f"{url}: dtype {head.dtype} differs from the first file's {self.dtype} "
                             f"({self._files[0].path}); the files of one array have one dtype: bind the files of "
                             "each dtype as their own array (another glob)")
        if not _same_voxel(head.voxel, self.voxel_size_nm):
            raise ValueError(f"{url}: voxel size {head.voxel} nm differs from the first file's "
                             f"{self.voxel_size_nm} ({self._files[0].path}); an array states one voxel size: bind "
                             "the files of each as their own array (another glob; leave `shapes` out to have the "
                             "files measured and the folders of each voxel size named)")


def _frames_error(url: str, head: _Head) -> str:
    depth = head.shape[0]
    return (f"{url}: the file's header counts its {depth} planes as time points (ImageJ frames={depth} and no "
            f"slices, tifffile axes TYX {head.shape}); it states the voxel size {head.voxel} nm"
            + (", with a spacing along z" if head.voxel and "z" in head.voxel else "") +
            f". {NAME} reads z stacks: where the record says the files are 3D stacks and not a time series "
            "(its dimensionality and axes, a z spacing in the header), set frames: z to read the planes as z; "
            "the only choice is 'z'. A real time series is not read by this snippet")


def _indices(pick: int | slice, n: int) -> range:
    """The indices along an axis of length n that a region names; an integer out of range raises IndexError."""
    if isinstance(pick, slice):
        return range(n)[pick]
    i = range(n)[index(pick)]
    return range(i, i + 1)


def _same_voxel(a: dict[str, float] | None, b: dict[str, float] | None) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return a.keys() == b.keys() and all(abs(a[k] - b[k]) <= PIXEL_TOLERANCE * b[k] for k in b)


def _opened(io: IO, file: _File) -> tuple[BinaryIO, _Head, bool]:
    """The file open for reading by range and its header; where the host serves no ranges (which the first read
    tells), the file staged whole. The last item says which it was."""
    for staged in (False, True):
        try:
            fh = open(io.fetch(file.url), "rb") if staged else io.open(file.url)
            try:
                size = fh.seek(0, 2)
                if file.size is not None and size != file.size:
                    raise NotAsListed(
                        f"{file.url}: the host answers with {size} bytes and the list says the file is "
                        f"{file.size}: the host does not hold the file as its list names it (an empty folder or "
                        f"an index page stands at its url, or the file was replaced). Leave it out with drop: "
                        f"{'*/' + file.path.rsplit('/', 1)[-1]!r}, on this array and on the array that pairs "
                        "with it, where the rest of the files are as listed")
                return fh, _head(fh, file.url), staged
            except BaseException:
                fh.close()
                raise
        except NeedsFetch:
            if staged:
                raise
    raise AssertionError("unreachable")


def _close(fh: BinaryIO, head: _Head) -> None:
    if head.tif is not None:
        head.tif.close()
    fh.close()


def _head(fh: BinaryIO, url: str) -> _Head:
    """The header of one file: an ImageJ stack from its first IFD alone, anything else through tifffile."""
    head = _imagej_head(fh)
    if head is not None:
        return head
    fh.seek(0)
    try:
        tif = tifffile.TiffFile(fh)
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url}: not a TIFF file ({e})") from None
    try:
        return _tifffile_head(tif, url)
    except BaseException:
        tif.close()
        raise


def _tifffile_head(tif: tifffile.TiffFile, url: str) -> _Head:
    """A file read page by page: one series of single-sample pages along z (or along time), or one page."""
    if len(tif.series) != 1:
        raise ValueError(f"{url}: {len(tif.series)} series ("
                         + ", ".join(f"{t.axes} {tuple(t.shape)}" for t in tif.series[:SHOWN])
                         + f"); {NAME} reads files of one series, so that no image of a file is passed over")
    s = tif.series[0]
    axes, shape = s.axes, tuple(int(n) for n in s.shape)
    if axes == "YX":
        shape = (1,) + shape
    elif len(axes) != 3 or axes[1:] != "YX" or axes[0] not in Z_AXES + "T":
        raise ValueError(f"{url}: tifffile axes {axes!r} {shape}; {NAME} reads one grey z stack per file (axes "
                         "YX, ZYX, pages the file gives no axis, or TYX with frames: z), not channels, colour "
                         "samples or stacks at several time points. A hyperstack at a plain URL is read by "
                         "tiff-zip-member-timepoint")
    pages = list(s.pages)
    if len(pages) != shape[0] or any(p is None or tuple(p.shape) != shape[1:] for p in pages):
        raise ValueError(f"{url}: series[0] {axes} {shape} is not stored as one YX page per plane "
                         f"({len(pages)} pages)")
    dtype = np.dtype(pages[0].dtype)
    if any(np.dtype(p.dtype) != dtype for p in pages):
        raise ValueError(f"{url}: the pages differ in dtype ({sorted({str(p.dtype) for p in pages})})")
    meta = tif.imagej_metadata if tif.is_imagej else None
    voxel = None
    if meta:
        first = tif.pages.first
        res = [first.tags[name].value if name in first.tags else (0, 0) for name in ("YResolution", "XResolution")]
        voxel = _voxel(str(meta.get("unit", "")), res[0], res[1], meta.get("spacing"))
    return _Head(shape, dtype.newbyteorder("="), voxel, axes[0] == "T", None, 0, tif)


def _imagej_head(fh: BinaryIO) -> _Head | None:
    """An ImageJ stack that its first IFD describes whole, else None (the file is then left to tifffile).

    ImageJ writes the planes of a stack one after another behind the first IFD and its metadata, and the IFDs of
    planes 1.. after the last plane; reading a file whose description states `images=` above 1, it ignores
    those IFDs and takes plane i at the first strip offset + i * plane size. This asks for the same from a classic
    TIFF: uncompressed grey pixels of whole bytes in strips that follow each other, a description that names
    `images` planes along one dimension (slices, or frames; no channels), and every plane lying inside the file
    and before the next IFD. Only the IFD, the description, the strip table and the resolutions are read."""
    size = fh.seek(0, 2)
    fh.seek(0)
    start = fh.read(8)
    if len(start) != 8 or start[:2] not in (b"II", b"MM"):
        return None
    bo = "<" if start[:2] == b"II" else ">"
    magic, offset = struct.unpack(bo + "HI", start[2:])
    if magic != 42 or not 8 <= offset <= size - 6:
        return None
    fh.seek(offset)
    count = struct.unpack(bo + "H", fh.read(2))[0]
    table = fh.read(12 * count + 4)
    if len(table) != 12 * count + 4:
        return None
    tags: dict[int, tuple[int, int, bytes]] = {}
    for i in range(count):
        code, kind, n = struct.unpack(bo + "HHI", table[12 * i:12 * i + 8])
        tags[code] = (kind, n, table[12 * i + 8:12 * i + 12])
    following = struct.unpack(bo + "I", table[-4:])[0]

    def ints(code: int, default: list[int] | None = None) -> list[int] | None:
        """A tag of bytes, shorts or longs as whole numbers; `default` when the file has no such tag."""
        if code not in tags:
            return default
        kind, n, value = tags[code]
        letter = {1: "B", 3: "H", 4: "I"}.get(kind)
        if letter is None or not 1 <= n <= TEXT_MAX // 4:
            return None
        width = struct.calcsize(letter) * n
        if width > 4:
            fh.seek(struct.unpack(bo + "I", value)[0])
            value = fh.read(width)
            if len(value) != width:
                return None
        return list(struct.unpack(f"{bo}{n}{letter}", value[:width]))

    def ratio(code: int) -> tuple[int, int]:
        """A RATIONAL tag as (numerator, denominator); (0, 0) when the file has none."""
        if code not in tags or tags[code][:2] != (5, 1):
            return 0, 0
        fh.seek(struct.unpack(bo + "I", tags[code][2])[0])
        value = fh.read(8)
        return struct.unpack(bo + "II", value) if len(value) == 8 else (0, 0)

    one = [1]
    width, height, bits = ints(256), ints(257), ints(258, one)
    if (not width or not height or len(width) != 1 or len(height) != 1 or not bits or len(bits) != 1
            or ints(259, one) != one or ints(277, one) != one or ints(266, one) != one
            or ints(262, one) not in ([0], [1])):
        return None             # compressed, several samples, a palette: tifffile's
    fmt = ints(339, one)
    stored = DTYPES.get((fmt[0], bits[0])) if fmt and len(fmt) == 1 else None
    if stored is None or 270 not in tags or tags[270][0] != 2 or not 4 < tags[270][1] <= TEXT_MAX:
        return None
    fh.seek(struct.unpack(bo + "I", tags[270][2])[0])
    text = fh.read(tags[270][1]).split(b"\0", 1)[0].decode("latin-1")
    if not text.startswith("ImageJ="):
        return None
    said = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
    try:
        counts = {key: int(said.get(key, 1)) for key in ("images", "channels", "slices", "frames")}
    except ValueError:
        return None
    depth = counts["images"]
    if depth < 1 or counts["channels"] != 1:
        return None             # a hyperstack: tifffile says what it is
    if counts["frames"] == 1 and counts["slices"] in (1, depth):
        frames = False
    elif counts["slices"] == 1 and counts["frames"] == depth:
        frames = True           # the planes counted as time points: a z stack only where the binding says so
    else:
        return None             # slices and frames, or counts that contradict each other: tifffile's
    offsets, lengths = ints(273), ints(279)
    plane = height[0] * width[0] * np.dtype(stored).itemsize
    if (not offsets or not lengths or len(offsets) != len(lengths) or sum(lengths) != plane
            or any(offsets[i] + lengths[i] != offsets[i + 1] for i in range(len(offsets) - 1))):
        return None
    end = offsets[0] + depth * plane
    if end > size or (following and following < end):
        return None             # the planes are not one run: an IFD lies among them, or the file is cut
    try:
        spacing = float(said["spacing"]) if "spacing" in said else None
    except ValueError:
        spacing = None
    voxel = _voxel(said.get("unit", ""), ratio(283), ratio(282), spacing)
    dtype = np.dtype(stored)
    return _Head((depth, height[0], width[0]), dtype, voxel, frames, dtype.newbyteorder(bo), offsets[0], None)


def _voxel(unit: str, y: tuple[int, int], x: tuple[int, int], spacing: float | None) -> dict[str, float] | None:
    """y and x in nm (and z, when the description gives `spacing`), for an ImageJ TIFF whose description names a
    unit of length: ImageJ writes the calibration as X/YResolution in pixels per that unit. Without a unit the
    tags describe print size: None."""
    unit = unit.strip().replace("\\u00B5", "µ").replace("\\u00b5", "µ")
    nm = UNIT_NM.get(unit) or UNIT_NM.get(unit.lower())
    if not nm or not all(y) or not all(x):
        return None
    out = {"y": nm * y[1] / y[0], "x": nm * x[1] / x[0]}
    if isinstance(spacing, (int, float)) and not isinstance(spacing, bool) and spacing > 0:
        out = {"z": nm * float(spacing)} | out
    return out


# -- the lists and the choice of files


def _quote(path: str) -> str:
    """`path` as the path of a url: every byte outside the unreserved set and `/` percent-encoded."""
    return "".join(chr(b) if b in UNRESERVED else f"%{b:02X}" for b in path.encode("utf-8"))


def _some(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


def _whole(io: IO, url: str) -> bytes:
    """The bytes of a list. A file that does not start as a JSON array is refused after its first bytes, so a
    url that names an image instead of a list is not downloaded."""
    try:
        with io.open(url) as fh:
            first = fh.read(PROBE)
            if not first.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"["):
                raise ValueError(_not_a_list(url, f"it starts with {first[:16]!r}"))
            return first + fh.read()
    except NeedsFetch:          # a host that gives no size or ignores Range: stage the whole file
        return io.fetch(url).read_bytes()


def _not_a_list(url: str, why: str) -> str:
    return (f"{url}: not a BioStudies JSON file list ({why}). {NAME} takes as urls the deposit's file lists, each "
            'a JSON array of objects {"path": "<path below the Files/ folder>", "size": <bytes>, "type": "file"}, '
            "e.g. .../S-BIAD599/Files/bia_file_list_idr0079_1.json, and chooses the files with `glob`")


def _entries(io: IO, url: str, root: str | None) -> list[_File]:
    """Every file one list names, in list order, with the url its path stands for."""
    try:
        doc = json.loads(_retry(lambda: _whole(io, url), url).decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValueError(_not_a_list(url, f"{type(e).__name__}: {e}")) from None
    if not isinstance(doc, list) or not all(isinstance(e, dict) and isinstance(e.get("path"), str) for e in doc):
        raise ValueError(_not_a_list(url, "the JSON is not an array of objects with a `path`"))
    if root is None:
        cut = url.rfind(FILES)
        root = url[:cut + len(FILES)] if cut >= 0 else url[:url.rfind("/") + 1]
    files: list[_File] = []
    for e in doc:
        if e.get("type", "file") != "file":
            continue
        size = e.get("size")
        files.append(_File(root + _quote(e["path"].lstrip("/")), e["path"],
                           size if isinstance(size, int) and not isinstance(size, bool) else None))
    return files


def _kind(path: str) -> tuple[str, str]:
    """(folder, kind of name) of a path, for an error's summary of a list. A file in a folder named as the file
    starts (`<ID>/<ID>_8bit_seg.tif`) is of the kind `<folder>_8bit_seg.tif` in the folder above its own."""
    folder, _, name = path.rpartition("/")
    above, _, own = folder.rpartition("/")
    if own and name.startswith(own):
        return above + "/" if above else "", "<folder>" + name[len(own):]
    return folder + "/" if folder else "", name if len(name) < 40 else "*" + name[-24:]


def _offer(files: list[_File]) -> str:
    """What a set of listed files holds: its kinds of name and its folders, with the number of files of each."""
    kinds, folders = Counter(), Counter()
    for f in files:
        folder, kind = _kind(f.path)
        kinds[kind] += 1
        folders[folder] += 1

    def said(c: Counter, order: list[str]) -> str:
        return ", ".join(f"{k!r} ({c[k]})" for k in order[:OFFERED]) + (
            f", ... ({len(order)} in all)" if len(order) > OFFERED else "")

    return (f"{len(files)} files, e.g. {files[0].path!r}. Names (<folder> where a name starts with its folder's): "
            f"{said(kinds, [k for k, _ in kinds.most_common()])}. Folders: {said(folders, sorted(folders))}")


def _patterns(value: object, key: str) -> list[str]:
    """A param that is one fnmatch pattern or a list of them."""
    out = [value] if isinstance(value, str) else value
    if not isinstance(out, list) or not out or not all(isinstance(p, str) and p for p in out):
        raise ValueError(f"{key} is an fnmatch pattern over a file's path as its list writes it (`*` also crosses "
                         f"`/`), or a list of patterns of which a file matches any, e.g. '*_8bit_lynEGFP.tif' or "
                         f"['*/experimentA/*_raw.tif', '*/experimentC/*_raw.tif']; not {value!r}")
    return out


def _chosen(src: Source, io: IO) -> list[_File]:
    """The files of the array in z order: the entries `glob` keeps and `drop` does not leave out, of those the
    files `partner` finds a partner for (or, with `take: partner`, their partners), in the order of the kept files' paths as text."""
    params = src.params
    if not src.urls:
        raise ValueError(f"{NAME} needs at least one url, a BioStudies JSON file list")
    root = params.get("root")
    if root is not None and (not isinstance(root, str) or not root.endswith("/")):
        raise ValueError(f"root is the url of the folder below which the lists' paths lie, ending in /; not {root!r}")
    listed = [f for url in src.urls for f in _entries(io, url, root)]
    if not listed:
        raise ValueError(f"the lists name no file ({_some(list(src.urls))})")
    by_url = {f.url: f for f in listed}
    if len(by_url) != len(listed):
        twice = [u for u, n in Counter(f.url for f in listed).items() if n > 1]
        raise ValueError(f"the lists name a file twice: {_some(sorted(twice))}")
    take, partner = params.get("take"), params.get("partner")
    if take is not None and (take != "partner" or partner is None):
        raise ValueError(f"take is 'partner', the only choice, and needs `partner`: the array is then made of the "
                         f"partners of the files that `glob` and `partner` keep; not {take!r}")
    if "glob" not in params:
        raise ValueError(f"params.glob is missing: an fnmatch pattern (or a list of them) over the paths of the "
                         f"lists chooses the array's files ('*' for all). The lists hold {_offer(listed)}")
    globs = _patterns(params["glob"], "glob")
    kept = sorted((f for f in listed if any(fnmatchcase(f.path, g) for g in globs)), key=lambda f: f.path)
    if not kept:
        raise ValueError(f"glob {params['glob']!r} matches no path of the lists, which hold {_offer(listed)}")
    if "drop" in params:
        for d in _patterns(params["drop"], "drop"):
            left = [f for f in kept if not fnmatchcase(f.path, d)]
            if len(left) == len(kept):
                raise ValueError(f"drop {d!r} matches none of the {len(kept)} files that glob {params['glob']!r} "
                                 f"keeps (e.g. {kept[0].path!r}); it leaves out files the glob keeps")
            kept = left
        if not kept:
            raise ValueError(f"drop {params['drop']!r} leaves none of the files that glob {params['glob']!r} keeps")
    if partner is None:
        return kept
    if (not isinstance(partner, list) or len(partner) != 2 or not all(isinstance(p, str) for p in partner)
            or not partner[0] or partner[0] == partner[1]):
        raise ValueError(f"partner is [ending, partner's ending], e.g. ['.tif', '_seg.tif']: of the files `glob` "
                         f"keeps, those whose path has the first ending and whose list also names the path with "
                         f"that ending replaced by the second; not {partner!r}")
    pairs: list[tuple[_File, _File]] = []
    for f in kept:
        if f.path.endswith(partner[0]):
            other = by_url.get(f.url[:len(f.url) - len(_quote(partner[0]))] + _quote(partner[1]))
            if other is not None:
                pairs.append((f, other))
    if not pairs:
        raise ValueError(f"partner {partner!r}: none of the {len(kept)} files that glob {params['glob']!r} keeps "
                         f"(e.g. {kept[0].path!r}) has the first ending and a file beside it with the second in "
                         f"its place. The lists hold {_offer(listed)}")
    return [other if take == "partner" else f for f, other in pairs]


def _pinned(shapes: object, files: list[_File]) -> list[tuple[int, int, int]] | None:
    """`params.shapes` as (depth, height, width) per file, or None when the binding gives none."""
    if shapes is None:
        return None
    how = (f"shapes is a list with one [depth, height, width] per file, in the order of the files' paths, e.g. "
           f"[[109, 816, 1636], [138, 816, 1636]]; leave it out to have the files measured (the open of several "
           f"files then raises an error that gives the list)")
    if not isinstance(shapes, list):
        raise ValueError(f"{how}; not {shapes!r}")
    out: list[tuple[int, int, int]] = []
    for i, entry in enumerate(shapes):
        if (not isinstance(entry, (list, tuple)) or len(entry) != 3
                or any(isinstance(n, bool) or not isinstance(n, int) or n < 1 for n in entry)):
            raise ValueError(f"shapes[{i}] is {entry!r}: {how}")
        out.append((entry[0], entry[1], entry[2]))
    if len(out) != len(files):
        raise ValueError(f"shapes has {len(out)} entries and the params choose {len(files)} files "
                         f"({_some([f.path for f in files])}): {how}")
    return out


def _measured(io: IO, files: list[_File], frames_z: bool) -> str:
    """The error for several files without `shapes`: what every file's header states, and the list to give."""
    many = getattr(io, "read_many", None)
    if many is not None:        # the first block of every file, several at once; the headers then cost nothing
        try:
            for i in range(0, len(files), BATCH):
                batch = files[i:i + BATCH]
                got = _retry(lambda: many([(f.url, 0, PROBE) for f in batch]), batch[0].url)
                gone = [f.url for f, data in zip(batch, got) if data is None]
                if gone:
                    raise FileNotFoundError(f"the list names files their host does not have: {_some(gone)}")
        except NeedsFetch:
            pass                # a host without ranges: each file says so when it is opened
    heads: list[_Head] = []
    absent: list[str] = []
    for f in files:
        try:
            fh, head, _ = _retry(lambda: _opened(io, f), f.url)
        except NotAsListed:
            absent.append(f.path)
            continue
        _close(fh, head)
        heads.append(head._replace(tif=None))
    if absent:
        raise NotAsListed(
            f"{len(absent)} of the {len(files)} files are not held by their host as the lists name them (the "
            f"host answers with another number of bytes than the list's size: an empty folder or an index page "
            f"stands at the url, or the file was replaced): {', '.join(absent[:OFFERED])}"
            + (f", ... ({len(absent)} in all)" if len(absent) > OFFERED else "") +
            f". Leave them out with drop: {['*/' + a.rsplit('/', 1)[-1] for a in absent[:OFFERED]]}, on this "
            f"array and on the array that pairs with it, and open again to have the rest measured")
    shapes = [list(h.shape) for h in heads]
    low, high = [min(s[i] for s in shapes) for i in range(3)], [max(s[i] for s in shapes) for i in range(3)]
    dtypes = Counter(str(h.dtype) for h in heads)
    groups: list[tuple[dict[str, float] | None, list[_File]]] = []       # the files of each voxel size
    for f, h in zip(files, heads):
        for voxel, members in groups:
            if _same_voxel(h.voxel, voxel):
                members.append(f)
                break
        else:
            groups.append((h.voxel, [f]))
    notes = ""
    if len(dtypes) > 1:
        notes += (f" The files of one array have one dtype and these have {dict(dtypes)}: bind the files of each "
                  f"as an array of its own (another glob); of another dtype than the first file: "
                  f"{_some([f.path for f, h in zip(files, heads) if h.dtype != heads[0].dtype])}.")
    if len(groups) > 1:
        notes += (" An array states one voxel size and these files state " + str(len(groups)) + ": "
                  + "; ".join(f"{voxel} nm in {len(members)} files of "
                              + ", ".join(f"{k!r} ({n})" for k, n in sorted(
                                  Counter(_kind(f.path)[0] for f in members).items())[:OFFERED])
                              for voxel, members in groups[:OFFERED])
                  + ". Bind the files of each voxel size as an array of its own (a glob, or a list of globs, that "
                    "keeps its folders), and measure each.")
    timed = [f.path for f, h in zip(files, heads) if h.frames]
    if timed:
        notes += (f" {len(timed)} of the files count their planes as time points (ImageJ frames=N and no slices: "
                  f"{_some(timed)})" + (", read as z by frames: z." if frames_z else
                                        "; they raise unless the record says they are z stacks and the binding "
                                        "sets frames: z."))
    return (f"{len(files)} files ({_some([f.path for f in files])}) and params.shapes is missing. By their "
            f"headers (the first 1 MiB block of each was read) the files are {low} to {high} (depth, height, "
            f"width), dtype {', '.join(dtypes)}, voxel size nm {groups[0][0]}.{notes} "
            f"An array has one shape: the files follow each other along z in this order, each with its own "
            f"planes, on a canvas of {high[1]} x {high[2]} with the file at its origin and 0 beyond it, "
            f"zyx [{sum(s[0] for s in shapes)}, {high[1]}, {high[2]}]. Give this array, and the array of its "
            f"partners (`take: partner`) where their files have the same shapes, shapes: {shapes}")


def open_array(src: Source, io: IO) -> Array:
    frames = src.params.get("frames")
    if frames is not None and frames != "z":
        raise ValueError(f"frames is 'z', the only choice: files whose ImageJ header counts their planes as time "
                         f"points (frames=N, no slices) are read as the z stacks their record says they are; "
                         f"leave it out for files that count slices. Not {frames!r}")
    files = _chosen(src, io)
    shapes = _pinned(src.params.get("shapes"), files)
    if shapes is None and len(files) > 1:
        raise ValueError(_measured(io, files, frames == "z"))
    return _Stacks(io, files, shapes, frames == "z")
