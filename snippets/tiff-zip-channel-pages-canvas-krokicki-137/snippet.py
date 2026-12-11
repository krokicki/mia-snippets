"""Multi-page grey TIFF files of differing height and width, chosen by glob from the members of a zip: one file
per z plane, the pages of a file as its channels (zcyx).

Each file is a small stack whose pages are the channels of one picture (a single-cell crop with one page per
measured quantity). The files differ in height and width and an array has one shape, so every plane is
`params.canvas` (height, width): a file's pixels sit unchanged in the centre of its plane, at row
(height - h) // 2 and column (width - w) // 2, and the rest of the plane is 0. Nothing is cropped or resampled, and
the stored values are returned as they are (NaN included).

`open_array` reads each zip's directory and the first image file directory (IFD) of every file the glob chooses,
so the heights, widths, page counts and dtypes are known before any pixel is read: a missing or too small canvas
raises there with the sizes of the whole array and the smallest canvas that holds it, files larger than the canvas
can be left out (`skip_larger`) and files that fit a smaller size left to another array (`skip_fitting`). `read`
inflates and decodes the files of the planes it is asked for, and none for a region that lies on the fill.

tifffile stores an array whose last axis has 3 or 4 entries as one RGB page, so a crop that is 3 or 4 pixels wide
is, in such a set, a file of one page with 3 or 4 samples per pixel. It holds the same array, [pages, height,
width], and is read as that with `samples: pages`; without it open raises and names the files.
"""
import json
import struct
from collections import Counter
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile, ZipInfo

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

HEAD = 1024                 # bytes of a member inflated for its first IFD; one that has it later is read whole
SPAN = 8192                 # stored bytes of a member that hold its first HEAD bytes, generously
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
GAP = 1 << 20               # members closer together than io's 1 MiB blocks are read in one request ...
RUN = 64 << 20              # ... of at most this many bytes
SQUARES = (32, 64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768, 65536)
LISTED = 30                 # folders an error lists
# TIFF tags read from the first IFD: width, height, bits per sample, description, samples per pixel, sample format
WIDTH, HEIGHT, BITS, DESCRIPTION, SAMPLES, FORMAT = 256, 257, 258, 270, 277, 339
FIELD = {1: "B", 2: "s", 3: "H", 4: "I"}                # BYTE, ASCII, SHORT, LONG: the types those tags have
KIND = {1: "uint", 2: "int", 3: "float"}                # SampleFormat
DTYPES = ("uint8", "uint16", "uint32", "int8", "int16", "int32", "float32", "float64")
PAGE_AXES = "QIC"           # tifffile's letters for a leading axis that is unnamed (Q, I) or channels (C)

# (pages, height, width, dtype name) of the array a file holds, and whether the file stores it as one RGB page
Size = tuple[int, int, int, str, bool]
Found = tuple[ZipFile, str, str, int, int, int, str, bool]      # (zip, its url, member) and the file's Size


class _Held:
    """A zip's file with one run of its bytes held in memory, for zipfile to read through. `io` serves every read
    from 1 MiB blocks, so the thousands of small reads that the headers of a zip's members take are answered from
    one read of the run they lie in; a read outside the run goes to the file."""

    def __init__(self, f: BinaryIO):
        self._f, self._start, self._run = f, 0, b""

    def hold(self, start: int, end: int) -> None:
        self._f.seek(start)
        self._start, self._run = start, self._f.read(end - start)      # short at the end of the zip

    def drop(self) -> None:
        self._run = b""

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._f.tell()

    def seek(self, pos: int, whence: int = 0) -> int:
        return self._f.seek(pos, whence)

    def read(self, n: int = -1) -> bytes:
        k = self._f.tell() - self._start
        if 0 <= k and 0 <= n and k + n <= len(self._run):
            self._f.seek(n, 1)
            return self._run[k:k + n]
        return self._f.read(n)


def _open_zip(url: str, io: IO) -> tuple[ZipFile, _Held]:
    """The zip at `url` and the file it is read through: by range when it can be (a plain URL, a stored member of
    an outer zip), else staged whole (a deflated member of an outer zip, a server without Range)."""
    try:
        try:                        # a server that ignores Range says so at the first read, of the zip's directory
            f = _Held(io.open(url))
            return ZipFile(f), f    # zipfile needs seek, tell and read of its file, no more
        except NeedsFetch:
            f = _Held(open(io.fetch(url), "rb"))
            return ZipFile(f), f
    except BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e}): a url names the zip that holds the TIFF files, and the "
                         "pattern for the files inside it goes in params.glob") from None


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob, for an error message: its folders with the number of files in each and the first
    of them. Where there are more than LISTED, the deepest folders are counted into their parents until the list is
    that short."""
    count: dict[tuple[str, ...], tuple[int, str]] = {}      # folder -> (files, the first of them by name)
    for n in sorted(z.namelist()):
        if not n.endswith("/"):
            folder = tuple(n.split("/")[:-1])
            count[folder] = (count[folder][0] + 1, count[folder][1]) if folder in count else (1, n)
    merged: set[tuple[str, ...]] = set()
    while len(count) > LISTED and max(map(len, count)) > 1:
        depth = max(map(len, count))
        for folder in sorted(f for f in count if len(f) == depth):
            n, first = count.pop(folder)
            up = count.get(folder[:-1], (0, first))
            count[folder[:-1]] = (up[0] + n, min(up[1], first))
            merged.add(folder[:-1])
    shown = [f"{'/'.join(f) + '/' if f else '(top level)'} ({n} files{', subfolders included' * (f in merged)}, "
             f"e.g. {first})" for f, (n, first) in sorted(count.items())]
    return ", ".join(shown[:LISTED]) + (f", ... ({len(shown)} folders)" if len(shown) > LISTED else "")


def _ifd(head: bytes) -> dict[int, tuple] | None:
    """The tags named above from the first IFD of a classic TIFF, as {tag: values}; None when `head`, the start of
    the file, is not such a file (BigTIFF) or ends before the IFD or one of those values does."""
    order = {b"II*\x00": "<", b"MM\x00*": ">"}.get(head[:4])
    if order is None or len(head) < 8:
        return None
    at = struct.unpack(order + "I", head[4:8])[0]
    if at + 2 > len(head):
        return None
    entries = struct.unpack(order + "H", head[at:at + 2])[0]
    if at + 2 + 12 * entries > len(head):
        return None
    tags: dict[int, tuple] = {}
    for k in range(entries):
        entry = head[at + 2 + 12 * k:at + 14 + 12 * k]
        tag, kind, n = struct.unpack(order + "HHI", entry[:8])
        if tag not in (WIDTH, HEIGHT, BITS, DESCRIPTION, SAMPLES, FORMAT):
            continue
        if kind not in FIELD:
            return None
        size = n * struct.calcsize(FIELD[kind])                 # all four types are whole bytes, unaligned
        start = at + 10 + 12 * k if size <= 4 else struct.unpack(order + "I", entry[8:])[0]   # inline, or an offset
        if start + size > len(head):
            return None
        tags[tag] = struct.unpack(f"{order}{n}{FIELD[kind]}", head[start:start + size])
    return tags


def _size_from_head(head: bytes) -> Size | None:
    """A file's size from its first IFD alone, for a file as tifffile writes an array: a description `{"shape":
    [pages, height, width]}` (or `[height, width]` for one page) that states the array's shape, stored as grey
    pages or, where the width is 3 or 4, as one page of that many samples. None for any other file, which is then
    read whole."""
    tags = _ifd(head)
    if tags is None or not {WIDTH, HEIGHT, DESCRIPTION} <= set(tags):
        return None
    w, h, samples = tags[WIDTH][0], tags[HEIGHT][0], tags.get(SAMPLES, (1,))[0]
    bits, kinds = set(tags.get(BITS, (1,))), set(tags.get(FORMAT, (1,)))
    if len(bits) != 1 or len(kinds) != 1:
        return None
    try:
        shape = json.loads(tags[DESCRIPTION][0].rstrip(b"\x00"))["shape"]
    except (ValueError, KeyError, TypeError):
        return None
    if not (isinstance(shape, list) and shape and all(type(v) is int and v > 0 for v in shape)):
        return None
    dtype = f"{KIND.get(kinds.pop())}{bits.pop()}"
    if dtype not in DTYPES:
        return None
    if samples == 1 and shape in ([h, w], [shape[0], h, w]):
        return 1 if len(shape) == 2 else shape[0], h, w, dtype, False
    if samples in (3, 4) and shape == [h, w, samples]:     # the image is `pages` high and `height` wide
        return h, w, samples, dtype, True
    return None


def _pages(data: bytes, name: str) -> tuple[Size, tifffile.TiffFile]:
    """A whole file's size as tifffile reads it, and the opened file. Raises for a file that is not a stack of grey
    pages, saying what it is."""
    if data[:4] not in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
        raise ValueError(f"{name} is not a TIFF file (starts {data[:8]!r}); anchor params.glob at the folder of "
                         "the TIFF files, so that it matches nothing else (macOS sidecars such as __MACOSX/._x.tif)")
    try:
        tif = tifffile.TiffFile(BytesIO(data))
        s = tif.series[0]
        axes, shape, dtype = s.axes, tuple(s.shape), np.dtype(s.dtype).newbyteorder("=").name
        packed = len(tif.series) == 1 and axes == "YXS" and s.kind == "shaped"      # an array saved as one RGB page
    except Exception as e:      # tifffile raises its own errors, struct.error and others on a damaged file
        raise ValueError(f"{name}: tifffile cannot read it: {type(e).__name__}: {e}") from None
    grey = axes == "YX" or (len(axes) == 3 and axes[0] in PAGE_AXES and axes[1:] == "YX")
    if len(tif.series) != 1 or not (grey or packed):
        raise ValueError(f"{name}: tifffile reads {len(tif.series)} series, the first with axes {axes!r} {shape}; "
                         "this snippet reads files of one series whose pages are grey planes of one size (YX, or "
                         "QYX, IYX or CYX for several pages), which it returns as channels. Pages that the file "
                         "calls Z or T are not read as channels here, and RGB samples (S) only in a file whose "
                         "description gives the shape of the array tifffile saved")
    if dtype not in DTYPES:
        raise ValueError(f"{name}: dtype {dtype} is not one of {DTYPES}")
    return (1 if len(shape) == 2 else shape[0], shape[-2], shape[-1], dtype, packed), tif


def _measure(z: ZipFile, f: _Held, infos: list[ZipInfo], url: str) -> list[Size]:
    """The Size of each member, from the first HEAD bytes of its data (the whole member where they do not say).
    Members that lie close together in the zip are read in one piece: a request for a long run is cheaper than one
    per member, and small members stored one after another cost their part of the zip either way."""
    span = {id(i): 30 + len(i.filename.encode()) + SLACK + SPAN for i in infos}
    sizes: dict[int, Size] = {}
    order = sorted(infos, key=lambda i: i.header_offset)
    k = 0
    while k < len(order):
        start = order[k].header_offset
        end, j = start + span[id(order[k])], k + 1
        while j < len(order) and order[j].header_offset - end < GAP and order[j].header_offset - start < RUN:
            end, j = max(end, order[j].header_offset + span[id(order[j])]), j + 1
        f.hold(start, end)
        for info in order[k:j]:
            with z.open(info) as member:        # zipfile reads the local header and inflates a deflated member
                size = _size_from_head(member.read(HEAD))
            if size is None:
                size, tif = _pages(z.read(info), f"{url}::{info.filename}")
                tif.close()
            sizes[id(info)] = size
        k = j
    f.drop()
    return [sizes[id(i)] for i in infos]


def _sizes(found: list[Found]) -> str:
    """What the files offer a canvas: the range of their heights and widths, how many fit each square, and the
    smallest canvas that holds them all."""
    hs, ws = [f[4] for f in found], [f[5] for f in found]
    kh, kw = int(np.argmax(hs)), int(np.argmax(ws))
    fits = []
    for s in SQUARES:
        n = sum(h <= s and w <= s for h, w in zip(hs, ws))
        if n:
            fits.append(f"{n} fit {s}x{s}")
        if n == len(found):
            break
    return (f"the {len(found)} files are {min(hs)} to {hs[kh]} pixels high and {min(ws)} to {ws[kw]} wide (height "
            f"x width; {', '.join(fits)}); the tallest is {found[kh][2]} ({hs[kh]}x{ws[kh]}), the widest "
            f"{found[kw][2]} ({hs[kw]}x{ws[kw]}); the smallest canvas that holds them all is canvas: "
            f"[{hs[kh]}, {ws[kw]}]")


def _one(found: list[Found], at: int, what: str) -> int | str:
    """The one value all files have at index `at` of their entry (pages, dtype); raises when they differ, with the
    number of files of each value and a file of each."""
    seen = Counter(f[at] for f in found)
    if len(seen) > 1:
        first = {v: next(f"{f[1]}::{f[2]}" for f in found if f[at] == v) for v in seen}
        raise ValueError(f"the files of one array must have one {what}, but " + ", ".join(
            f"{n} have {v} (e.g. {first[v]})" for v, n in seen.most_common()) + "; give params.glob a pattern that "
            "chooses the files of one kind")
    return found[0][at]


class _Canvas:
    """One file per z plane, its pages along c, in the centre of a canvas of zeros. A file is inflated and decoded
    when a region that meets it is read; the last one is kept, so the channels and patches of one file cost one
    decoding."""
    axes = "zcyx"
    access = "plane"            # one file per z plane: any region that meets the file costs inflating it whole
    voxel_size_nm = None        # such crops state no pixel size (the example's resolution tags are 1/1, no unit)

    def __init__(self, planes: list[Found], canvas: tuple[int, int]):
        self._planes, self._canvas = planes, canvas
        self.shape = (len(planes), planes[0][3], *canvas)
        self.dtype = np.dtype(planes[0][6])
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        zs, cs, ys, xs = (np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape))
        planes, chans, rows, cols = (np.atleast_1d(v) for v in (zs, cs, ys, xs))
        out = np.zeros((len(planes), len(chans), len(rows), len(cols)), self.dtype)
        H, W = self._canvas
        for i, k in enumerate(planes.tolist()):
            h, w = self._planes[k][4:6]
            top, left = (H - h) // 2, (W - w) // 2
            on_y, on_x = (rows >= top) & (rows < top + h), (cols >= left) & (cols < left + w)
            if len(chans) and on_y.any() and on_x.any():        # a region on the fill reads no file
                out[i][:, np.flatnonzero(on_y)[:, None], np.flatnonzero(on_x)] = \
                    self._file(k)[np.ix_(chans, rows[on_y] - top, cols[on_x] - left)]
        return out[tuple(0 if np.ndim(v) == 0 else slice(None) for v in (zs, cs, ys, xs))]

    def _file(self, k: int) -> np.ndarray:
        """File k as stored, (pages, h, w)."""
        if self._last is None or self._last[0] != k:
            z, url, member, *size = self._planes[k]
            name = f"{url}::{member}"
            found, tif = _pages(z.read(member), name)       # zipfile inflates the member and checks its CRC
            with tif:
                if found != tuple(size):
                    raise ValueError(f"{name}: read as {found[0]} pages of {found[1]}x{found[2]} {found[3]}, but its "
                                     f"first IFD stated {size[0]} pages of {size[1]}x{size[2]} {size[3]} at open")
                a = np.asarray(tif.series[0].asarray())
            self._last = (k, a.reshape(found[:3]).astype(self.dtype, copy=False))    # the same values, native order
        return self._last[1]


def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, canvas, count, samples = p.get("glob"), p.get("canvas"), p.get("count"), p.get("samples")
    skip_larger, skip_fitting = p.get("skip_larger", False), p.get("skip_fitting")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'crops/*/*.tif', got {glob!r}")
    for key, value in (("canvas", canvas), ("skip_fitting", skip_fitting)):
        if value is not None and not _size(value):
            raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if not isinstance(skip_larger, bool):
        raise ValueError(f"params.skip_larger must be true or false, got {skip_larger!r}")
    if samples not in (None, "pages"):
        raise ValueError(f"params.samples must be 'pages' (or absent), got {samples!r}")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls:
        raise ValueError("the urls name no zip")
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")

    found: list[Found] = []
    for url in urls:
        z, f = _open_zip(url, io)
        if glob is None:
            raise ValueError("params.glob is required: the member name pattern of the TIFF files, such as "
                             f"'crops/*/*.tif'; {url} has {_folders(z)}")
        # a name the directory lists twice is read as zipfile reads it, from its last entry
        infos = {i.filename: i for i in z.infolist() if not i.is_dir() and fnmatchcase(i.filename, glob)}
        if not infos:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; the zip has {_folders(z)}")
        names = sorted(infos)
        found += [(z, url, n, *size) for n, size in zip(names, _measure(z, f, [infos[n] for n in names], url))]
    channels, dtype = _one(found, 3, "number of pages (channels)"), _one(found, 6, "dtype")

    rest = found
    left = ""               # what skip_fitting left out, for the errors below
    if skip_fitting is not None:
        rest = [f for f in found if f[4] > skip_fitting[0] or f[5] > skip_fitting[1]]
        left = (f"; of the {len(found)} files the glob matches, {len(found) - len(rest)} fit params.skip_fitting "
                f"{skip_fitting[0]}x{skip_fitting[1]} and are left out")
        if not rest:
            raise ValueError(f"no file is left: all fit params.skip_fitting {skip_fitting[0]}x{skip_fitting[1]}; "
                             f"{_sizes(found)}")
    what = f"each file has {channels} pages (the c axis) of {dtype}"
    if canvas is None:
        raise ValueError("params.canvas is required: [height, width] of every plane; "
                         f"{_sizes(rest)}{left}; {what}. Files larger than the canvas raise, or are left out with "
                         "skip_larger: true")
    H, W = canvas
    larger = [f for f in rest if f[4] > H or f[5] > W]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of the files are larger than params.canvas {H}x{W}, e.g. {larger[0][1]}::"
                         f"{larger[0][2]} ({larger[0][4]}x{larger[0][5]}); {_sizes(rest)}{left}. Nothing is "
                         "cropped: give a canvas that holds them, or skip_larger: true to leave them out of the "
                         "array")
    chosen = [f for f in rest if f[4] <= H and f[5] <= W]
    if not chosen:
        raise ValueError(f"no file is left: all {len(larger)} are larger than params.canvas {H}x{W}; "
                         f"{_sizes(rest)}{left}")
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but the urls, params.glob and the size params choose "
                         f"{len(chosen)} files (of {len(found)} the glob matches)")
    packed = [f for f in chosen if f[7]]
    if packed and samples is None:
        raise ValueError(f"{len(packed)} of the array's {len(chosen)} files hold one page with 3 or 4 samples "
                         "per pixel (tifffile axes YXS) and a description that gives the shape of the array saved: "
                         + ", ".join(f"{f[1]}::{f[2]} {list(f[3:6])}" for f in packed[:LISTED])
                         + (", ..." * (len(packed) > LISTED))
                         + ". tifffile stores an array whose last axis has 3 or 4 entries as one RGB page, so such a "
                         "file is an array of [pages, height, width] that is 3 or 4 pixels wide, or an RGB picture. "
                         "Give samples: pages to read it as the first, the array that was saved with its first axis "
                         "as the pages like the other files', or a glob without these files")
    if samples is not None and not packed:
        raise ValueError(f"params.samples is 'pages', but none of the array's {len(chosen)} files is stored "
                         "as one page with 3 or 4 samples per pixel; drop it")
    return _Canvas(chosen, (H, W))
