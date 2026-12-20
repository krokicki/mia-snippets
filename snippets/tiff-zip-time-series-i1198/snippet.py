"""A single-channel time series kept as TIFF, as one array with a t axis (`tzyx`, or `tyx` where a frame is one
plane). The urls name the files of one series, zip members (`<zip url>::<member>`, or one glob url over them) or
plain urls:

- one TIFF that holds every frame (an ImageJ hyperstack, an OME-TIFF with T): frame i is time point i of the file;
- one TIFF per frame, none with a time axis of its own: the frame of a file is the last number in its name
  (`man_track018.tif` is frame 18), whatever order the names sort in.

`params.frames` ('18-72') keeps a run of frames, counted as the source counts them, so that a raw that holds the
whole recording and a label that has a file for some of its frames open with the same extent along t.

A file that `io.open` reads by range is read in part; a deflated zip member cannot be, and is staged whole with
`io.fetch`: the one file of a series when the array is opened, a frame's file on the first read of that frame."""
import io as stdio
import re
import threading
from collections import OrderedDict
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zip-time-series-i1198"
OPEN = 8                # files of a file-per-frame series that stay open at once
KEPT = 64 << 20         # bytes of decoded pages kept, so a box of several reads decodes a page once
SHOWN = 40              # names, folders or numbers quoted in an error
GLOB = "*?["
NUMBER = re.compile(r"\d+")
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form


def _quote(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _split(url: str) -> tuple[str, str | None]:
    """(container, member) as `io` splits a url: at the first '::' of its path."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return (url, None) if at < 0 else (url[:at], url[at + 2:])


def _is_tiff(name: str) -> bool:
    return name.rpartition("/")[2].lower().endswith((".tif", ".tiff"))


def _sidecar(name: str) -> bool:
    """A macOS resource fork (`__MACOSX/...`, `._x.tif`): never an image."""
    return name.startswith("__MACOSX/") or name.rpartition("/")[2].startswith("._")


def _offers(container: str, io: IO) -> str:
    """What a zip or a directory index holds, for an error: its TIFF files, by folder when there are many."""
    try:
        names = sorted(n for n in io.list(container) if not n.endswith("/") and not _sidecar(n))
    except Exception as e:      # the error this text is added to is the finding; the listing is a help
        return f"(listing {container} failed: {type(e).__name__}: {e})"
    tiffs = [n for n in names if _is_tiff(n)]
    if not tiffs:
        return f"{container} holds no .tif or .tiff file; it holds: {_quote([repr(n) for n in names])}"
    if len(tiffs) <= SHOWN:
        return f"the TIFF files of {container} are: {', '.join(repr(n) for n in tiffs)}"
    folders: dict[str, list[str]] = {}
    for n in tiffs:
        folders.setdefault(n.rpartition("/")[0], []).append(n)
    return f"{container} holds {len(tiffs)} TIFF files, by folder: " + _quote(
        [f"{(d + '/') if d else '(top level)'!r} {len(m)} (e.g. {m[0].rpartition('/')[2]!r})"
         for d, m in folders.items()])


def _expand(urls: tuple[str, ...], io: IO) -> list[str]:
    """The files the urls stand for: a glob url as its matches, without macOS sidecars."""
    if not urls:
        raise ValueError(f"{NAME} takes the files of one series as urls: '<zip url>::<member>' of the TIFF that "
                         "holds every frame, or '<zip url>::<glob>' over the TIFFs that hold a frame each; got no url")
    out: list[str] = []
    for url in urls:
        container, member = _split(url)
        if member is None and not container.endswith(".zip"):
            out.append(url)
            continue
        if member is None:
            raise ValueError(f"{url} is a zip, and the url names the TIFFs in it: '<zip url>::<member>' or "
                             f"'<zip url>::<glob>' (fnmatch; `*` also crosses `/`); {_offers(container, io)}")
        if any(ch in member for ch in GLOB):
            try:
                found = [u for u in io.expand(url) if not _sidecar(_split(u)[1] or "")]
            except ValueError:
                found = []
            if not found:
                raise ValueError(f"the glob {member!r} matches no file of {container}; {_offers(container, io)}")
            out += found
        else:
            out.append(url)
    if len(set(out)) != len(out):
        raise ValueError(f"the urls name a file twice: {_quote(sorted({u for u in out if out.count(u) > 1}))}")
    return out


def _numbered(urls: list[str]) -> dict[int, str]:
    """The files of a file-per-frame series by the frame each one's name gives: the last number in the name, the
    rest of which every file shares."""
    if len(urls) == 1:
        found = NUMBER.findall(urls[0].rpartition("/")[2].rpartition(".")[0])
        return {int(found[-1]) if found else 0: urls[0]}
    shapes: dict[str, list[tuple[int, str]]] = {}
    for url in urls:
        folder, _, name = url.rpartition("/")
        stem, dot, ext = name.rpartition(".")
        found = list(NUMBER.finditer(stem))
        if not found:
            raise ValueError(f"{len(urls)} files make a series of a file per frame, and a file's frame is the last "
                             f"number in its name: {url} has none, so the order of the frames is not known")
        m = found[-1]
        shape = f"{folder}/{stem[:m.start()]}<n>{stem[m.end():]}{dot}{ext}"
        shapes.setdefault(shape, []).append((int(m.group()), url))
    if len(shapes) > 1:
        kinds = [f"{shape} ({len(us)} file{'s' * (len(us) > 1)})" for shape, us in shapes.items()]
        raise ValueError("the urls name files of several series, which do not make one array: "
                         f"{_quote(kinds)}; name the files of one (one array per series)")
    frames: dict[int, str] = {}
    for n, url in sorted(shapes.popitem()[1]):
        if n in frames:
            raise ValueError(f"two files give frame {n}: {frames[n]} and {url}")
        frames[n] = url
    return frames


def _voxel(tif: tifffile.TiffFile, first: tifffile.TiffPage) -> dict[str, float]:
    """nm per pixel as the file states it: OME PhysicalSize*, or ImageJ's unit with X/YResolution and spacing. A
    plain TIFF's resolution tags are a print size, not a pixel size."""
    out: dict[str, float] = {}
    if tif.is_ome:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        for a in "zyx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if v and unit in NM and float(v) > 0:
                out[a] = float(v) * NM[unit]
    elif tif.is_imagej and (tif.imagej_metadata or {}).get("unit") in NM:
        scale = NM[tif.imagej_metadata["unit"]]
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = first.tags[tag].value if tag in first.tags else (0, 0)
            if num and den:
                out[a] = den / num * scale
        spacing = tif.imagej_metadata.get("spacing")
        if isinstance(spacing, (int, float)) and spacing > 0:
            out["z"] = float(spacing) * scale
    return out


class _File:
    """One open TIFF: `t` time points of `z` planes of `page` (ny, nx), by its own header. `pages[ti, zi]` is the
    place of a plane in the file's run of planes; `start` is where that run begins when the planes are stored as
    they are returned, one after the other (plane k at `start + k * plane bytes`), else a plane is a page of
    tifffile's series 0, decoded by tifffile."""

    def __init__(self, url: str, io: IO):
        self.url = url
        try:
            fh: BinaryIO = io.open(url)
            self.whole = False
        except NeedsFetch:              # a deflated zip member, a server without Range: the file cannot be read in part
            fh = open(io.fetch(url), "rb")
            self.whole = True
        if isinstance(fh, stdio.RawIOBase):     # range reads: one buffer of a block serves tifffile's small reads
            fh = stdio.BufferedReader(fh, 1 << 20)
        self.fh = fh
        try:
            try:
                self.tif = tifffile.TiffFile(fh)
            except tifffile.TiffFileError as e:
                raise ValueError(f"{url} is not a TIFF file ({e})") from None
            self._scan()
        except BaseException:
            fh.close()
            raise

    def _scan(self) -> None:
        tif, url = self.tif, self.url
        first = tif.pages.first
        if first.dtype is None or len(first.shape) != 2:
            raise ValueError(f"{url}: its pages are {first.shape} (axes {first.axes!r}, {first.samplesperpixel} "
                             f"samples a pixel); {NAME} reads single-channel (grey or palette-indexed) pages")
        s = tif.series[0]
        keep = [(a, int(n)) for a, n in zip(s.axes, s.shape) if n > 1 or a in "YX"]
        axes, shape = "".join(a for a, _ in keep), tuple(n for _, n in keep)
        self.said = f"{'ImageJ ' if tif.is_imagej else 'OME ' if tif.is_ome else ''}axes {s.axes!r} shape {tuple(s.shape)}"
        outer = axes[:-2]
        self.page = (int(first.shape[0]), int(first.shape[1]))
        if axes[-2:] != "YX" or shape[-2:] != self.page or outer.count("T") > 1 or len(outer) > 2 or (
                len(outer) == 2 and "T" not in outer) or any(a in "CS" for a in outer):
            raise ValueError(f"{url}: {self.said}; {NAME} reads single-channel files of at most a time axis (T) and "
                             "one plane axis before y and x")
        grid = np.arange(int(np.prod(shape[:-2], dtype=np.int64))).reshape(shape[:-2])
        if outer in ("T", "TZ", "TI", "TQ"):
            self.t = shape[0]
        elif len(outer) == 2:               # the time axis is the fast one
            self.t, grid = shape[1], grid.T
        else:                               # no time axis: planes, or pages the file does not name
            self.t = 1
        self.pages = grid.reshape(self.t, -1)
        self.z = self.pages.shape[1]
        self.stored = np.dtype(first.dtype).newbyteorder("<" if tif.byteorder == "<" else ">")
        self.dtype = np.dtype(first.dtype).newbyteorder("=")
        self.voxel = _voxel(tif, first)
        planes, nbytes = self.pages.size, int(first.nbytes)
        size = tif.filehandle.size
        offset = s.dataoffset if first.is_final else None       # uncompressed, and the planes in one run
        if offset is not None and offset + planes * nbytes <= size:
            self.start: int | None = int(offset)
        elif len(s.pages) == planes and all(p is not None for p in s.pages):
            self.start = None
        else:
            raise ValueError(f"{url}: {self.said}, {planes} planes, but {len(s.pages)} pages in the file and no "
                             f"run of {planes} uncompressed planes ({size:,} B); {NAME} reads a page per plane")

    def kind(self) -> tuple:
        return (self.z, self.page, self.dtype)

    def close(self) -> None:
        self.tif.close()
        self.fh.close()


class _Series:
    """Frames `first` to `first + n - 1` of a series: of one file's time points, or of the files `numbered`."""

    def __init__(self, io: IO, head: _File, numbered: dict[int, str] | None, first: int, n: int):
        self._io, self._head, self._numbered, self._first = io, head, numbered, first
        self.axes = "tzyx" if head.z > 1 else "tyx"
        self.shape = (n, head.z, *head.page) if head.z > 1 else (n, *head.page)
        self.dtype = head.dtype
        voxel = {a: v for a, v in head.voxel.items() if a in self.axes}
        self.voxel_size_nm = voxel or None
        # what a read costs: the file where it cannot be read in part (a frame's file is its frame); else the
        # rows of a plane stored as it is, or the page of a compressed one
        self.access = ("file" if numbered is None else "frame") if head.whole else (
            "chunk" if head.start is not None else "plane")
        self._lock = threading.Lock()
        self._open: OrderedDict[int, _File] = OrderedDict()
        self._kept: OrderedDict[tuple[int, int], np.ndarray] = OrderedDict()    # decoded pages by (frame, page)

    def __del__(self):          # the harness never closes arrays
        for f in getattr(self, "_open", {}).values():
            f.close()
        self._head.close()

    def _file(self, frame: int) -> tuple[_File, int]:
        """(the file that holds frame `frame`, the time point of that file it is)."""
        if self._numbered is None:
            return self._head, frame
        if self._numbered[frame] == self._head.url:
            return self._head, 0
        f = self._open.pop(frame, None)
        if f is None:
            f = _File(self._numbered[frame], self._io)
            if f.t != 1 or f.kind() != self._head.kind():
                said = f.said
                f.close()
                raise ValueError(f"{self._numbered[frame]} (frame {frame}) is not a frame like {self._head.url}: "
                                 f"{said}, {f.dtype.name}, against {self._head.said}, {self._head.dtype.name}; the "
                                 "files of one series share a shape and a dtype and have no time axis")
        self._open[frame] = f
        while len(self._open) > OPEN:
            self._open.popitem(last=False)[1].close()
        return f, 0

    def _rows(self, frame: int, plane: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of plane `plane` of frame `frame`."""
        f, t = self._file(frame)
        ny, nx = f.page
        k = int(f.pages[t, plane])
        if f.start is not None:
            row = nx * f.stored.itemsize
            f.fh.seek(f.start + k * ny * row + lo * row)
            data = f.fh.read((hi - lo) * row)
            if len(data) != (hi - lo) * row:
                raise OSError(f"{f.url}: plane {k} ends after {len(data)} of {(hi - lo) * row} bytes")
            return np.frombuffer(data, f.stored).reshape(hi - lo, nx)
        key = (frame, k)
        pixels = self._kept.pop(key, None)
        if pixels is None:
            pixels = np.asarray(f.tif.series[0].pages[k].asarray()).reshape(ny, nx)
        self._kept[key] = pixels
        while len(self._kept) > 1 and sum(p.nbytes for p in self._kept.values()) > KEPT:
            self._kept.popitem(last=False)
        return pixels[lo:hi]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sizes = dict(zip(self.axes, self.shape))
        t = region.get("t", 0)
        if isinstance(t, slice) or not -sizes["t"] <= t < sizes["t"]:
            raise IndexError(f"t {t!r}: a read names one frame, 0 to {sizes['t'] - 1}")
        frame = self._first + int(t) % sizes["t"]
        zs = np.arange(sizes["z"])[region.get("z", slice(None))] if "z" in sizes else np.int64(0)
        ys = np.arange(sizes["y"])[region.get("y", slice(None))]
        xs = region.get("x", slice(None))
        shape = np.empty((sizes["y"], sizes["x"]), bool)[region.get("y", slice(None)), xs].shape
        if np.size(zs) == 0 or np.size(ys) == 0:
            return np.empty(np.shape(zs) + shape, self.dtype)
        lo, hi = int(np.min(ys)), int(np.max(ys)) + 1
        planes = []
        with self._lock:        # a file has one place, and the kept pages one order
            for z in np.ravel(zs):
                rows = self._rows(frame, int(z), lo, hi)
                planes.append(rows[ys - lo][..., xs].astype(self.dtype, copy=False))
        if np.ndim(zs) == 0:
            return np.array(planes[0])          # a copy: never a view of a kept page
        return np.stack(planes)


def _span(frames: object, low: int, high: int, have: str) -> tuple[int, int]:
    """(first, last) of params.frames within the frames [low, high] the source has."""
    if frames is None:
        return low, high
    m = re.fullmatch(r"\s*(\d+)\s*-\s*(\d+)\s*", frames) if isinstance(frames, str) else None
    first, last = (int(m.group(1)), int(m.group(2))) if m else (0, -1)
    if not m or first > last or first < low or last > high:
        raise ValueError(f"params.frames {frames!r} is not a run of frames of this source: it is '<first>-<last>', "
                         f"both kept, counted as the source counts them; the source has {have}. Leave it out to "
                         "have them all")
    return first, last


def open_array(src: Source, io: IO) -> Array:
    urls = _expand(src.urls, io)
    frames = src.params.get("frames")
    numbered: dict[int, str] | None = None
    if len(urls) == 1:
        head = _File(urls[0], io)
        if head.t == 1:                 # a file without a time axis is one frame, the one its name gives
            numbered = _numbered(urls)
    else:
        numbered = _numbered(urls)
    try:
        if numbered is None:
            low, high = 0, head.t - 1
            have = f"frames 0 to {high}, the time points of {urls[0]} ({head.said})"
        else:
            low, high = min(numbered), max(numbered)
            names = f"{numbered[low].rpartition('/')[2]} to {numbered[high].rpartition('/')[2]}"
            have = (f"frames {low} to {high}, the last number in the names of {len(numbered)} "
                    f"file{'s' * (len(numbered) > 1)} ({names})")
        first, last = _span(frames, low, high, have)
        if numbered is not None:
            missing = [n for n in range(first, last + 1) if n not in numbered]
            if missing:
                raise ValueError(f"the series has no file for frame{'s' * (len(missing) > 1)} "
                                 f"{_quote([str(n) for n in missing])}: the source has {have}, and a series has "
                                 "every frame from its first to its last; params.frames ('<first>-<last>') keeps a "
                                 "run that is whole")
            if len(urls) > 1:
                head = _File(numbered[first], io)
                if head.t != 1:
                    said = head.said
                    head.close()
                    raise ValueError(f"the urls name {len(urls)} files, and {numbered[first]} has a time axis of its "
                                     f"own ({said}): each such file is a series, one array each; a series of several "
                                     "files has a file per frame")
    except BaseException:
        if len(urls) == 1:
            head.close()
        raise
    return _Series(io, head, numbered, first, last - first + 1)
