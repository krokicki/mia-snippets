"""A movie kept as one picture file per frame (PNG or single-page TIFF, members of a zip chosen by glob, or plain
urls), as one array with a time axis: `tyx`.

The frames are put in the order of the number in their names, never in the order of the names:

- where the files have different names (`<movie>_000.png`, `<movie>_001.png`), the number is the digits that end
  the file's stem;
- where every file has the same name (`<movie>_000/handCorrection.tif`, `<movie>_001/handCorrection.tif`), it is
  the digits that end the name of the folder that holds the file.

Frame i of the array is the file whose number is the lowest number + i, so a raw and a label taken from the same
numbers are the same frames. The numbers must be one run without a gap or a repeat, and the names must be equal
once the number is cut out of them (one series); `first` and `last` narrow the run.

A file is one grey plane: a grey PNG or TIFF as stored, a colour file (RGB, with or without an opaque alpha) as
the one value its three samples share. Colour samples that differ raise at the frame's read, and `samples` says
what to take instead: one sample (`red`, `green`, `blue`) or the whole colour as one number (`rgb24`, an id per
colour, for a label painted with a colour per object). Of such a label `background` names the colours that are
no object (the lines drawn between the objects), and `edge_background` takes away, frame by frame, every colour
that touches the picture's edge: the regions around the sample, whose colours are no objects' and may differ from
frame to frame, and with them the objects the edge cuts.

`open_array` expands the urls and reads the header of the first frame's file; `read` takes the file of the frame
it is asked for, whole (a file per frame: access `plane`), decodes it once and keeps it for the next box of the
same frame.
"""
import re
import struct
from io import BytesIO
from typing import BinaryIO

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 33               # a PNG's signature (8) and its IHDR chunk (length 4, type 4, data 13, CRC 4)
PNG_KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
PHOTOMETRIC = {0: "MINISWHITE", 1: "MINISBLACK", 2: "RGB", 3: "PALETTE", 5: "SEPARATED", 6: "YCBCR", 8: "CIELAB"}
SAMPLES = {"red": 0, "green": 1, "blue": 2}
RGB24 = "rgb24"
DIGITS = re.compile(r"\d+$")
# what a frame's file must share with the first frame's: (height, width, dtype of a sample, colour samples 1 or 3)
Layout = tuple[int, int, np.dtype, int]


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    """The name a frame number is read from: a zip member's name, a plain file's url without its query."""
    return _split(url)[1] or url.partition("?")[0]


def _folders(names: list[str]) -> str:
    """What a zip offers a glob: its folders with the number of files directly in each, for an error message."""
    count: dict[str, int] = {}
    for n in names:
        if not n.endswith("/"):
            folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
            count[folder] = count.get(folder, 0) + 1
    shown = [f"{folder} ({n} files)" for folder, n in sorted(count.items())]
    return ", ".join(shown[:20]) + (f", ... ({len(shown)} folders)" if len(shown) > 20 else "")


def _expand(url: str, io: IO) -> list[str]:
    """The files a url stands for (`io.expand`); a zip glob that matches nothing says what the zip holds."""
    try:
        return io.expand(url)
    except ValueError as e:
        container, member = _split(url)
        if member is None or container.endswith("/"):
            raise
        raise ValueError(f"{e}; the zip has {_folders(io.list(container))}") from e


def _runs(numbers: list[int]) -> str:
    """Sorted numbers as their runs, '0-56, 58-159', for an error message."""
    runs: list[list[int]] = []
    for n in numbers:
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    shown = [str(a) if a == b else f"{a}-{b}" for a, b in runs]
    return ", ".join(shown[:40]) + (f", ... ({len(shown)} runs)" if len(shown) > 40 else "")


def _numbered(urls: list[str]) -> list[tuple[int, str]]:
    """(frame number, url) of every file, sorted by number. The number ends the file's stem where the files'
    names differ, and the name of the folder that holds the file where every file has the same name. Raises when
    a file has no such number, when two files have one number, or when the names differ in more than it."""
    parts = [_name(u).split("/") for u in urls]
    same = len({p[-1] for p in parts}) == 1
    in_folder = same and (len(urls) > 1 or not DIGITS.search(parts[0][-1].rpartition(".")[0] or parts[0][-1]))
    where = "the name of the folder that holds the file (every file is named " \
            f"{parts[0][-1]!r})" if in_folder else "the file's stem (its name without the extension)"
    rule = "this snippet takes a frame's place in the series from the digits that end " + where
    found: list[tuple[int, str]] = []
    series: dict[str, list[str]] = {}
    for url, p in zip(urls, parts):
        if in_folder and len(p) < 2:
            raise ValueError(f"{url}: the file is in no folder, and {rule}")
        stem = p[-1].rpartition(".")[0] or p[-1]
        # files of several names, each in a folder per frame: numbered by their folders, they are several series
        folder = in_folder or (not DIGITS.search(stem) and len(p) > 1 and DIGITS.search(p[-2]) is not None)
        numbered = p[-2] if folder else stem
        m = DIGITS.search(numbered)
        if not m:
            raise ValueError(f"{url}: {numbered!r} does not end in a number; {rule}. A series numbered elsewhere "
                             "in its names is not read")
        cut = numbered[:m.start()] + "#"
        rest = "/".join(p[:-2] + [cut, p[-1]] if folder else p[:-1] + [cut + p[-1][len(stem):]])
        series.setdefault(rest, []).append(_name(url))
        found.append((int(m.group()), url))
    if len(series) > 1:
        shown = [f"{rest} ({len(names)} files, e.g. {names[0]})" for rest, names in sorted(series.items())]
        raise ValueError(f"the urls name the files of {len(series)} series, with # where the frame number is: "
                         f"{'; '.join(shown[:12])}{' ...' if len(shown) > 12 else ''}. One array is one series: "
                         "narrow the glob to one of them")
    found.sort(key=lambda f: f[0])
    for (a, ua), (b, ub) in zip(found, found[1:]):
        if a == b:
            raise ValueError(f"two files have the frame number {a}: {_name(ua)} and {_name(ub)}; {rule}")
    return found


def _select(found: list[tuple[int, str]], first: int | None, last: int | None) -> list[tuple[int, str]]:
    """The frames numbered first..last (each the series' own end when absent), which must be a run without a gap."""
    numbers = [n for n, _ in found]
    offer = f"the files are numbered {_runs(numbers)} ({len(numbers)} files)"
    for key, value in (("first", first), ("last", last)):
        if value is not None and value not in numbers:
            raise ValueError(f"params.{key} {value} is not the number of a file: {offer}")
    low, high = numbers[0] if first is None else first, numbers[-1] if last is None else last
    if low > high:
        raise ValueError(f"params.first {low} is after params.last {high}: {offer}")
    kept = [(n, u) for n, u in found if low <= n <= high]
    missing = sorted(set(range(low, high + 1)) - {n for n, _ in kept})
    if missing:
        raise ValueError(f"no file has the frame number {_runs(missing)}: {offer}. Frame i of the array is the "
                         "file numbered first + i, so a series with a gap is not presented; params.first and "
                         "params.last (numbers, inclusive) take one run of it, the same for a raw and its label")
    return kept


def _png_layout(head: bytes, url: str) -> Layout:
    if len(head) < PNG_HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{url}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind == 3:
        raise ValueError(f"{url}: a palette PNG ({depth} bit). Its pixels are indices into a colour table, and "
                         "whether the index or the colour is the value is not something the file says; this "
                         "snippet reads grey and RGB PNGs, with or without alpha")
    if kind not in PNG_KINDS or depth not in (8, 16):
        raise ValueError(f"{url}: a {depth} bit {PNG_KINDS.get(kind, f'colour type {kind}')} PNG; this snippet "
                         "reads 8 and 16 bit files (the decoder rescales 1, 2 and 4 bit values to 0..255, so the "
                         "stored values would be lost)")
    return height, width, np.dtype("uint8" if depth == 8 else "uint16"), 3 if kind in (2, 6) else 1


def _tiff_page(tif: tifffile.TiffFile, url: str) -> tuple[tifffile.TiffPage, Layout]:
    """The one page of a frame's TIFF and its layout, from the tags alone."""
    if len(tif.pages) != 1:
        raise ValueError(f"{url}: a TIFF of {len(tif.pages)} pages; this snippet reads a series kept as one "
                         "single-page file per frame")
    page = tif.pages[0]
    photometric = PHOTOMETRIC.get(int(page.photometric), f"{int(page.photometric)}")
    if photometric not in ("MINISBLACK", "RGB"):
        raise ValueError(f"{url}: a TIFF with photometric {photometric}; this snippet reads grey (MINISBLACK) and "
                         "RGB pages, whose stored samples are the values")
    if page.axes not in ("YX", "YXS", "SYX"):
        raise ValueError(f"{url}: a TIFF page with axes {page.axes!r} {tuple(page.shape)}; this snippet reads a "
                         "grey (YX) or RGB (YXS) page")
    colours = 1 if page.axes == "YX" else 3
    if (photometric == "RGB") != (colours == 3) or (colours == 3 and page.samplesperpixel not in (3, 4)):
        raise ValueError(f"{url}: a {photometric} TIFF page with {page.samplesperpixel} samples per pixel, axes "
                         f"{page.axes!r}; this snippet reads one grey sample, or RGB with or without alpha")
    return page, (int(page.imagelength), int(page.imagewidth), np.dtype(page.dtype), colours)


def _layout(fh: BinaryIO, url: str) -> Layout:
    """The layout of a frame's file from its header: no pixel is read."""
    head = fh.read(PNG_HEAD)
    if head[:8] == PNG:
        return _png_layout(head, url)
    if head[:4] not in TIFF:
        raise ValueError(f"{url} is neither a PNG nor a TIFF (starts {head[:8]!r})")
    fh.seek(0)
    with tifffile.TiffFile(fh) as tif:
        return _tiff_page(tif, url)[1]


def _pixels(data: bytes, url: str) -> tuple[np.ndarray, Layout]:
    """A frame's file decoded to (Y, X, S): S is 1 (grey), 3 (RGB), or one more where it has an alpha sample."""
    if data[:8] == PNG:
        layout = _png_layout(data[:PNG_HEAD], url)
        try:
            a = np.asarray(imagecodecs.png_decode(data))
        except imagecodecs.PngError as e:
            raise ValueError(f"{url}: the PNG does not decode: {e}") from e
    elif data[:4] in TIFF:
        with tifffile.TiffFile(BytesIO(data)) as tif:
            page, layout = _tiff_page(tif, url)
            a = np.asarray(page.asarray())
            if page.axes == "SYX":          # separate sample planes
                a = np.moveaxis(a, 0, -1)
    else:
        raise ValueError(f"{url} is neither a PNG nor a TIFF (starts {data[:8]!r})")
    height, width, dtype, colours = layout
    a = a.reshape(*a.shape, 1) if a.ndim == 2 else a
    # an alpha sample follows the colours when the file stores one, and when a PNG names a transparent colour in a
    # tRNS chunk: the decoder then makes the sample, 0 on the pixels of that colour
    if a.ndim != 3 or a.shape[:2] != (height, width) or a.dtype != dtype or a.shape[2] not in (colours, colours + 1):
        raise ValueError(f"{url}: a {dtype} file of {height}x{width} with {colours} colour sample(s) decoded to "
                         f"{a.dtype} {a.shape}, which is not what its header says")
    return a, layout


def _edge_ids(ids: np.ndarray, lines: np.ndarray) -> np.ndarray:
    """The ids on the picture's edge: its outermost rows and columns, inside any frame of background colours drawn
    around it (rows and columns that hold nothing else)."""
    rows, columns = np.nonzero(~lines.all(axis=1))[0], np.nonzero(~lines.all(axis=0))[0]
    if not rows.size:
        return np.empty(0, ids.dtype)
    inner = ids[rows[0]:rows[-1] + 1, columns[0]:columns[-1] + 1]
    return np.unique(np.concatenate([inner[0], inner[-1], inner[:, 0], inner[:, -1]]))


class _Frames:
    """One file per frame. The last file decoded is kept, so the boxes of one frame cost one decoding."""
    axes = "tyx"
    access = "plane"            # a file per frame of a movie: any box of a frame costs fetching and decoding its file
    voxel_size_nm = None        # not read: a PNG's pHYs chunk is a print resolution, and so are most TIFF tags

    def __init__(self, io: IO, frames: list[tuple[int, str]], samples: str | None, background: list[int],
                 edge: bool):
        self._io, self._samples, self._background, self._edge = io, samples, background, edge
        self._urls = [u for _, u in frames]
        self.frame_numbers = [n for n, _ in frames]     # the number in the name of each frame's file, for a reader
        try:
            with io.open(self._urls[0]) as fh:
                self._layout = _layout(fh, self._urls[0])
        except NeedsFetch:      # a deflated member, a server without Range: the file is staged whole
            with open(io.fetch(self._urls[0]), "rb") as fh:
                self._layout = _layout(fh, self._urls[0])
        height, width, dtype, colours = self._layout
        if samples is not None and colours == 1:
            raise ValueError(f"params.samples {samples!r} names a colour sample, but {self._urls[0]} is a grey "
                             f"file ({dtype}, one sample); leave params.samples out and its values are read as "
                             "stored")
        if samples == RGB24 and dtype != np.dtype("uint8"):
            raise ValueError(f"params.samples 'rgb24' packs three 8 bit samples into one number, but "
                             f"{self._urls[0]} is {dtype}; params.samples can be {list(SAMPLES)} here")
        self.shape = (len(frames), height, width)
        self.dtype = np.dtype("uint32") if samples == RGB24 else dtype
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        t = region.get("t", slice(None))
        if not isinstance(t, slice):
            return self._frame(range(len(self._urls))[t])[idx].copy()   # IndexError when out of range, like numpy
        frames = [self._frame(k)[idx] for k in range(len(self._urls))[t]]
        if not frames:          # an empty range of frames, as numpy
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[idx].shape), self.dtype)
        return np.stack(frames)

    def _bytes(self, k: int) -> bytes:
        """The file of frame k: by range where it can be read so (a stored member, a plain url), else from the
        staged file (a deflated member, a server without Range)."""
        try:
            with self._io.open(self._urls[k]) as fh:
                return fh.read()
        except NeedsFetch:
            with open(self._io.fetch(self._urls[k]), "rb") as fh:
                return fh.read()

    def _frame(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._plane(k))
        return self._last[1]

    def _plane(self, k: int) -> np.ndarray:
        """Frame k as its one plane (Y, X), checked against the first frame's file and the params."""
        url, first = self._urls[k], self._urls[0]
        a, layout = _pixels(self._bytes(k), url)
        height, width, dtype, colours = layout
        if layout != self._layout:
            h0, w0, d0, c0 = self._layout
            raise ValueError(f"{url} (frame {k}, number {self.frame_numbers[k]}) is {height}x{width} {dtype} with "
                             f"{colours} colour sample(s), but the frames of the array are {h0}x{w0} {d0} with "
                             f"{c0}, as its first file {first} is; the frames of one series have one layout. "
                             "params.first and params.last take a run of frames that have")
        if a.shape[2] > colours:
            clear = a[..., -1] != (np.iinfo(dtype).max if dtype.kind in "ui" else 1)
            if clear.any():
                raise ValueError(f"{url}: {int(clear.sum())} of the {height * width} pixels are not opaque (alpha "
                                 f"{int(a[..., -1][clear].min())}..{int(a[..., -1][clear].max())}), so the "
                                 "picture is not its colour samples alone; this snippet reads a frame whose alpha "
                                 "sample, if it has one, is opaque everywhere")
        if colours == 1:
            return np.ascontiguousarray(a[..., 0])
        if self._samples == RGB24:
            ids = (a[..., 0].astype(np.uint32) << 16) | (a[..., 1].astype(np.uint32) << 8) | a[..., 2]
            lines = np.isin(ids, self._background)
            if self._edge:
                ids[np.isin(ids, _edge_ids(ids, lines))] = 0
            ids[lines] = 0
            return ids
        if self._samples is not None:
            return np.ascontiguousarray(a[..., SAMPLES[self._samples]])
        differ = (a[..., 0] != a[..., 1]) | (a[..., 0] != a[..., 2])
        if differ.any():
            y, x = (int(v[0]) for v in np.nonzero(differ))
            raise ValueError(
                f"{url}: R, G and B differ on {int(differ.sum())} of the {height * width} pixels (first at y {y}, "
                f"x {x}: {', '.join(str(int(v)) for v in a[y, x, :3])}), so this is not a grey picture saved as "
                f"RGB. params.samples can be {', '.join(repr(s) for s in SAMPLES)} (that one sample as stored) or "
                f"'{RGB24}' (the colour as one number, R*65536 + G*256 + B, uint32: an id per colour, for a label "
                "painted with a colour per object)")
        return np.ascontiguousarray(a[..., 0])


def open_array(src: Source, io: IO) -> Array:
    samples, first, last = src.params.get("samples"), src.params.get("first"), src.params.get("last")
    background, edge = src.params.get("background"), src.params.get("edge_background")
    if samples not in (None, *SAMPLES, RGB24):
        raise ValueError(f"params.samples must be one of {[*SAMPLES, RGB24]} or absent (a grey file is read as "
                         f"stored, a colour file as the value its three samples share), got {samples!r}")
    for key, value in (("first", first), ("last", last)):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
            raise ValueError(f"params.{key} must be a frame number as the file names have it (an integer), got "
                             f"{value!r}")
    if background is not None and not (isinstance(background, list) and background and all(
            isinstance(c, int) and not isinstance(c, bool) and 0 <= c <= 0xFFFFFF for c in background)):
        raise ValueError("params.background must be a list of colours as rgb24 numbers (R*65536 + G*256 + B, 0 to "
                         f"16777215; white is 16777215), got {background!r}")
    if edge not in (None, True, False):
        raise ValueError(f"params.edge_background must be true or false, got {edge!r}")
    if (background or edge) and samples != RGB24:
        raise ValueError("params.background and params.edge_background say which colours of a painted label "
                         f"are no object, and need params.samples '{RGB24}' (got samples {samples!r})")
    if not src.urls:
        raise ValueError("the binding gives no url")
    urls = [u for url in src.urls for u in _expand(url, io)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return _Frames(io, _select(_numbered(urls), first, last), samples, background or [], bool(edge))
