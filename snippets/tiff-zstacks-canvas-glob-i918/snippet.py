"""A set of independent grey z stacks, one multi-page TIFF per stack, that differ in depth, height and width,
chosen by `<dir url>/::<glob>` over an HTTP directory index (or named one by one) and presented as one zyx array.

An array has one shape, so the stacks follow each other along z in the order of the urls, each with its own
planes, on a canvas as high and as wide as the largest of them: a stack's voxels unchanged at the canvas origin,
0 beyond its height and width. The layout is `params.shapes`, the [depth, height, width] of every file: two
folders that hold the same names with the same shapes (an input and its restoration target) bound with the same
`shapes` have the same layout, voxel for voxel, and a file that is not its entry raises when it is read. Without
`shapes` the open of several files measures them and raises an error that gives the list to copy.

Written for ImageJ stacks whose first IFD carries the acquisition's metadata as a 1.4 MB `IJMetadata` tag in
front of the pixels, which are often shorter than it. The first IFD is parsed here (tifffile loads every tag of it, that one included):
its ImageJ description states the number of planes, which ImageJ writes one after another from the first strip
offset, so a plane is read by its byte offset and no other IFD is asked for. A file that is not such a stack
(another writer, compression, BigTIFF) is read through tifffile, page by page.
"""
import struct
from bisect import bisect_right
from operator import index
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zstacks-canvas-glob-i918"
Z_AXES = "ZQI"                      # tifffile page axes read as z: named Z, or not named by the file (Q, I)
UNIT_NM = {"nm": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "microns": 1e3, "mm": 1e6, "cm": 1e7,
           "m": 1e9, "inch": 25.4e6}        # ImageJ's `unit=`, in nm; µ as U+00B5 and as the Greek letter
PIXEL_TOLERANCE = 1e-3              # relative difference in voxel size that counts as another voxel size
SHOWN = 6                           # how many names an error quotes
TEXT_MAX = 1 << 16                  # bytes of the longest description or strip table parsed here
DTYPES = {(1, 8): "u1", (1, 16): "u2", (1, 32): "u4", (2, 8): "i1", (2, 16): "i2", (2, 32): "i4", (3, 32): "f4",
          (3, 64): "f8"}            # (SampleFormat, BitsPerSample)


class _Head(NamedTuple):
    """What one file is, from its header."""
    shape: tuple[int, int, int]             # depth, height, width
    dtype: np.dtype                         # in native byte order
    voxel: dict[str, float] | None          # nm along y and x (and z), when the file states a unit of length
    stored: np.dtype | None                 # planes one after another from `start` in this dtype; None: by `tif`
    start: int
    tif: tifffile.TiffFile | None           # the file opened by tifffile, when its planes are decoded page by page


class _Stacks:
    axes = "zyx"

    def __init__(self, io: IO, urls: list[str], shapes: list[tuple[int, int, int]] | None):
        self._io, self._urls, self._pinned = io, urls, shapes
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
        # a region costs the 1 MiB blocks it lies in, which hold several planes: no unit below the plane is
        # cheaper. A file staged with io.fetch (a host that serves no ranges) has been paid for whole
        self.access = "file" if self._staged else "plane"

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
                self._fill(out[i], k, z - self._starts[k], rows, cols)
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
            if len(data) != size:
                raise ValueError(f"{self._urls[k]}: the file ends inside plane {plane} (rows {lo}..{hi - 1})")
            band = np.frombuffer(data, head.stored).reshape(hi - lo, width)
        else:
            whole = np.asarray(head.tif.series[0].pages[plane].asarray())
            if whole.shape != (height, width):
                raise ValueError(f"{self._urls[k]}: page {plane} decodes to {whole.shape}, not {(height, width)}")
            band = whole[lo:hi]
        out[np.ix_(np.flatnonzero(in_y), np.flatnonzero(in_x))] = band[np.ix_(rows[in_y] - lo, cols[in_x])]

    def _file(self, k: int) -> tuple[BinaryIO, _Head]:
        """File k open, its header checked against its entry of `shapes` and against file 0. The file stays
        open until another is asked for."""
        if self._open is not None and self._open[0] == k:
            return self._open[1], self._open[2]
        if self._open is not None:
            _close(self._open[1], self._open[2])
            self._open = None
        fh, head, staged = _opened(self._io, self._urls[k])
        try:
            self._check(k, head)
        except BaseException:
            _close(fh, head)
            raise
        self._staged = self._staged or staged
        self._open = (k, fh, head)
        return fh, head

    def _check(self, k: int, head: _Head) -> None:
        url = self._urls[k]
        if self._pinned is not None and head.shape != self._pinned[k]:
            raise ValueError(
                f"{url}: the file is {list(head.shape)} (depth, height, width) and shapes[{k}] is "
                f"{list(self._pinned[k])}. `shapes` has one entry per file in the order of the urls (a glob's files "
                f"by name, as text); an array paired with another takes its list only when its files have the "
                f"same names and shapes. Leave `shapes` out to have this array's files measured")
        if k == 0:
            self.dtype, self.voxel_size_nm = head.dtype, head.voxel
            return
        if head.dtype != self.dtype:
            raise ValueError(f"{url}: dtype {head.dtype} differs from the first file's {self.dtype} "
                             f"({self._urls[0]}); the files of one array have one dtype: bind the files of each "
                             "dtype as their own array (another glob)")
        if not _same_voxel(head.voxel, self.voxel_size_nm):
            raise ValueError(f"{url}: voxel size {head.voxel} nm differs from the first file's "
                             f"{self.voxel_size_nm} ({self._urls[0]}); an array states one voxel size: bind the "
                             "files of each as their own array (another glob)")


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


def _opened(io: IO, url: str) -> tuple[BinaryIO, _Head, bool]:
    """The file open for reading by range and its header; where the host serves no ranges (which the first read
    tells), the file staged whole. The last item says which it was."""
    for staged in (False, True):
        try:
            fh = open(io.fetch(url), "rb") if staged else io.open(url)
            try:
                return fh, _head(fh, url), staged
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
    """A file read page by page: one series of single-sample pages along z, or one page."""
    if len(tif.series) != 1:
        raise ValueError(f"{url}: {len(tif.series)} series ("
                         + ", ".join(f"{t.axes} {tuple(t.shape)}" for t in tif.series[:SHOWN])
                         + f"); {NAME} reads files of one series, so that no image of a file is passed over")
    s = tif.series[0]
    axes, shape = s.axes, tuple(int(n) for n in s.shape)
    if axes == "YX":
        shape = (1,) + shape
    elif len(axes) != 3 or axes[1:] != "YX" or axes[0] not in Z_AXES:
        raise ValueError(f"{url}: tifffile axes {axes!r} {shape}; {NAME} reads one grey z stack per file (axes "
                         "YX, ZYX, or pages the file gives no axis), not channels, time points or colour samples. "
                         "A hyperstack or time series at a plain URL is read by tiff-zip-member-timepoint")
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
    return _Head(shape, dtype.newbyteorder("="), voxel, None, 0, tif)


def _imagej_head(fh: BinaryIO) -> _Head | None:
    """An ImageJ z stack that its first IFD describes whole, else None (the file is then left to tifffile).

    ImageJ writes the planes of a stack one after another behind the first IFD and its metadata, and the IFDs of
    planes 1.. after the last plane; reading a file whose description states `images=` above 1, it ignores
    those IFDs and takes plane i at the first strip offset + i * plane size. This asks for the same from a classic
    TIFF: uncompressed grey pixels of whole bytes in strips that follow each other, a description that names
    `images` planes along z (no channels, no frames), and every plane lying inside the file and before the next
    IFD. Only the IFD, the description, the strip table and the resolutions are read: not the IJMetadata tag,
    which in files exported from a CZI holds the acquisition's metadata and is longer than the pixels."""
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
    if depth < 1 or counts["channels"] != 1 or counts["frames"] != 1 or counts["slices"] not in (1, depth):
        return None             # a hyperstack, or counts that contradict each other: tifffile says what it is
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
    return _Head((depth, height[0], width[0]), dtype, voxel, dtype.newbyteorder(bo), offsets[0], None)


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


def _name(url: str) -> str:
    """The file name of a url: what follows its last `/`."""
    return url.rsplit("/", 1)[-1]


def _quote(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


def _files(src: Source, io: IO) -> list[str]:
    """The urls of the files, in z order: each glob url as its matches sorted by name, the urls in binding order."""
    if not src.urls:
        raise ValueError(f"{NAME} needs at least one url")
    files = [u for url in src.urls for u in io.expand(url)]
    if len(set(files)) != len(files):
        twice = sorted({u for u in files if files.count(u) > 1})
        raise ValueError(f"the urls (after glob expansion) name a file twice: {_quote([_name(u) for u in twice])}")
    return files


def _pinned(shapes: object, files: list[str]) -> list[tuple[int, int, int]] | None:
    """`params.shapes` as (depth, height, width) per file, or None when the binding gives none."""
    if shapes is None:
        return None
    how = (f"shapes is a list with one [depth, height, width] per file, in the order of the urls, e.g. "
           f"[[21, 75, 42], [51, 89, 144]]; leave it out to have the files measured (the open of several files "
           f"then raises an error that gives the list)")
    if not isinstance(shapes, list):
        raise ValueError(f"{how}; not {shapes!r}")
    out: list[tuple[int, int, int]] = []
    for i, entry in enumerate(shapes):
        if (not isinstance(entry, (list, tuple)) or len(entry) != 3
                or any(isinstance(n, bool) or not isinstance(n, int) or n < 1 for n in entry)):
            raise ValueError(f"shapes[{i}] is {entry!r}: {how}")
        out.append((entry[0], entry[1], entry[2]))
    if len(out) != len(files):
        raise ValueError(f"shapes has {len(out)} entries and the urls stand for {len(files)} files "
                         f"({_quote([_name(u) for u in files])}): {how}")
    return out


def _measured(io: IO, files: list[str]) -> str:
    """The error for several files without `shapes`: what every file's header states, and the list to give."""
    heads: list[_Head] = []
    for url in files:
        fh, head, _ = _opened(io, url)
        _close(fh, head)
        heads.append(head._replace(tif=None))
    shapes = [list(h.shape) for h in heads]
    low, high = [min(s[i] for s in shapes) for i in range(3)], [max(s[i] for s in shapes) for i in range(3)]
    dtypes = sorted({str(h.dtype) for h in heads})
    voxels: list[dict[str, float] | None] = []
    for h in heads:
        if not any(_same_voxel(h.voxel, v) for v in voxels):
            voxels.append(h.voxel)
    notes = ""
    if len(dtypes) > 1 or len(voxels) > 1:
        odd = [_name(u) for u, h in zip(files, heads)
               if h.dtype != heads[0].dtype or not _same_voxel(h.voxel, heads[0].voxel)]
        notes = (f" The files of one array have one dtype and one voxel size, and these do not: bind those that "
                 f"differ from the first file as another array (another glob): {_quote(odd)}.")
    return (f"{len(files)} files ({_quote([_name(u) for u in files])}) and params.shapes is missing. By their "
            f"headers (the first 1 MiB block of each was read) the files are {low} to {high} (depth, height, "
            f"width), dtype {', '.join(dtypes)}, voxel size nm {' and '.join(str(v) for v in voxels)}.{notes} "
            f"An array has one shape: the files follow each other along z in this order, each with its own "
            f"planes, on a canvas of {high[1]} x {high[2]} with the file at its origin and 0 beyond it, "
            f"zyx [{sum(s[0] for s in shapes)}, {high[1]}, {high[2]}]. Give this array, and an array of the "
            f"same names and shapes that pairs with it, shapes: {shapes}")


def open_array(src: Source, io: IO) -> Array:
    files = _files(src, io)
    shapes = _pinned(src.params.get("shapes"), files)
    if shapes is None and len(files) > 1:
        raise ValueError(_measured(io, files))
    return _Stacks(io, files, shapes)
