"""A 2D time series kept as one single-page grey TIFF per frame, as ONE array with a t axis (tyx), and the particle
tracks of such a series, from a track XML, as points on the same tyx grid.

The urls decide what is read. Frame files only (a glob over a zip's members or an HTTP directory, or plain urls):
the raw. One `.xml` and the frame files: the label, on the frames' grid.

The frames are ordered by the number in their names, compared as a number: the names of one series differ in
exactly one run of digits (`frame0051.tif`, `image_020.tif`, `<S> snr 7 density low t000 z0.tif`), and frame i of
the array is the file with the i-th lowest number.

The track XML is one of two documents, told apart by the root element, both a list of `<particle>` holding
`<detection t x y z/>` in pixels:

  <root><TrackContestISBI2012 ...>   the ISBI 2012 Particle Tracking Challenge format: `t` is the number in a
                                     frame file's name
  <Tracks ... from="TrackMate ...">  TrackMate's track export: `t` counts the frames TrackMate opened from 0, so
                                     it is the index of the frame in number order

A detection marks the pixel its position lies nearest to (a pixel's centre is at its index) with the track's id:
the 1-based place of its `<particle>` in the document.

`open_array` lists the files, reads the first frame's header and, for a label, the XML. A read of the raw reads
the one frame file it is asked for; a read of the label reads nothing.
"""
import math
import re
import xml.etree.ElementTree as ElementTree
from array import array
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

LISTED = 8                  # names, patterns or numbers an error lists
RUN = 8 << 20               # a file wanted whole is read through in requests of this size (the transport's piece)
BLOCK = 1 << 20             # the XML is parsed in blocks of this size
DIGITS = re.compile(r"(\d+)")
ISBI, TRACKMATE = "root", "Tracks"      # the root elements of the two documents
READS = ("this snippet reads a track XML whose root is <root> holding <TrackContestISBI2012> (ISBI 2012 Particle "
         "Tracking Challenge) or <Tracks> (TrackMate's track export), each a list of <particle> holding "
         "<detection t x y z/> in pixels")


class _Layout(NamedTuple):
    """What the one page of a frame file holds."""
    height: int
    width: int
    dtype: np.dtype                 # native byte order
    offset: int | None              # where the pixels start when they are stored raw in one run, rows in order

    def offer(self) -> str:
        return f"{self.dtype.name} {self.height}x{self.width} (height x width)"


def _name(url: str) -> str:
    """The file name of a plain or member url: what follows its last `/` (or the `::` of a top-level member)."""
    return url.rsplit("/", 1)[-1].rsplit("::", 1)[-1]


def _listed(names: list[str]) -> str:
    return ", ".join(repr(n) for n in names[:LISTED]) + (f", ... ({len(names)} in all)" if len(names) > LISTED else "")


def _runs(numbers: list[int]) -> str:
    """Sorted whole numbers as runs: 51..100, or 0..19, 21..38."""
    runs: list[list[int]] = []
    for n in numbers:
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    shown = ", ".join(str(a) if a == b else f"{a}..{b}" for a, b in runs[:LISTED])
    return shown + (f", ... ({len(runs)} runs)" if len(runs) > LISTED else "")


# ---------------------------------------------------------------------------------------------------------------
# which file is which frame


def _ordered(files: list[str]) -> list[tuple[int, str]]:
    """The frame files as (number, url) in the order of the number in their names.

    The names of one series are one pattern with one run of digits that changes from file to file; that run, read
    as a number, is the frame's number. Any other set of names raises with what the names offer."""
    split = [DIGITS.split(_name(u)) for u in files]             # text, digits, text, digits, ..., text
    patterns: dict[str, list[str]] = {}
    for parts, url in zip(split, files):
        patterns.setdefault("#".join(parts[0::2]), []).append(_name(url))
    if len(patterns) > 1:
        offer = "; ".join(f"{p!r} ({len(names)} files, e.g. {names[0]!r})"
                          for p, names in sorted(patterns.items())[:LISTED])
        raise ValueError(
            f"the urls stand for {len(files)} files whose names follow {len(patterns)} patterns (# is a run of "
            f"digits): {offer}. The frames of one series are named alike but for the frame's number: give urls "
            "that match the frames of ONE series, e.g. '<zip url>::<folder>/*.tif'")
    pattern = next(iter(patterns))
    fields = [[int(d) for d in column] for column in zip(*(parts[1::2] for parts in split))]
    if not fields:
        raise ValueError(f"the file names hold no number ({_listed([_name(u) for u in files])}): the order of the "
                         "frames is taken from the number in their names, and nothing else says it")
    changing = [j for j, column in enumerate(fields) if len(set(column)) > 1]
    if len(files) == 1 and len(fields) == 1:
        changing = [0]
    if len(changing) != 1:
        spans = ", ".join(f"number {j + 1} is {min(c)}" + (f"..{max(c)}" if max(c) != min(c) else "")
                          for j, c in enumerate(fields))
        raise ValueError(
            f"the {len(files)} file names follow the pattern {pattern!r} (# is a run of digits), in which {spans}: "
            + ("no number changes from file to file" if not changing else
               f"{len(changing)} numbers change from file to file")
            + ". The frames of one series differ in ONE number, the frame's: give urls that match the files of one "
              "series (several frames, and one position, plane and channel)")
    numbers = fields[changing[0]]
    by_number: dict[int, list[str]] = {}
    for n, url in zip(numbers, files):
        by_number.setdefault(n, []).append(_name(url))
    twice = [names for names in by_number.values() if len(names) > 1]
    if twice:
        raise ValueError(f"{len(twice)} frame numbers are the number of several files, e.g. {_listed(twice[0])}: a "
                         "frame is one file. Give urls that match each frame once")
    return sorted(zip(numbers, files))


# ---------------------------------------------------------------------------------------------------------------
# the frames


def _raw_offset(page: tifffile.TiffPage) -> int | None:
    """File offset of the pixel block when it is stored raw in one run, so that rows can be read by range."""
    if page.compression != 1 or page.predictor != 1 or page.fillorder != 1 or page.is_tiled:
        return None
    offsets, counts = page.dataoffsets, page.databytecounts         # strips, in row order
    size = page.imagelength * page.imagewidth * np.dtype(page.dtype).itemsize
    if not offsets or len(offsets) != len(counts) or sum(counts) != size:
        return None
    if any(o + c != nxt for o, c, nxt in zip(offsets, counts, offsets[1:])):
        return None
    return int(offsets[0])


def _resolution(page: tifffile.TiffPage) -> tuple[float, float]:
    """XResolution and YResolution of a page, pixels per unit; 0 where the tag is absent or states none."""
    values = []
    for key in ("XResolution", "YResolution"):
        tag = page.tags.get(key)
        try:
            n, d = tag.value if tag is not None else (0, 1)
            values.append(float(n) / float(d) if d else 0.0)
        except (TypeError, ValueError):
            values.append(0.0)
    return values[0], values[1]


def _layout(tif: tifffile.TiffFile, url: str) -> _Layout:
    """The layout of a file that holds one grey frame; any other file raises with what tifffile reads in it."""
    page = tif.pages[0]
    several = tif.pages.is_multipage        # the first two IFDs at most: a long stack is not walked
    series = tif.series[0]
    h, w = page.imagelength, page.imagewidth
    lead = tuple(series.shape)[:-2]
    one = (not several and len(tif.series) == 1 and page.samplesperpixel == 1 and series.axes[-2:] == "YX"
           and tuple(series.shape)[-2:] == (h, w) and all(n == 1 for n in lead))
    if not one:
        raise ValueError(
            f"{url}: a TIFF of {'several pages' if several else '1 page'} and {len(tif.series)} series; tifffile "
            f"reads series 0 ({series.kind}) as axes {series.axes!r} {tuple(series.shape)} and page 0 as "
            f"{page.axes!r} {tuple(page.shape)}. This snippet reads a series of files that hold ONE grey frame "
            "each: one page of one sample per pixel, whose series is YX or has only axes of length 1 before YX. "
            "A file of several frames, planes or channels, or a colour image, is read by another snippet")
    dtype = np.dtype(page.dtype).newbyteorder("=")
    if int(page.photometric) != 1 or dtype.kind not in "uif":
        raise ValueError(f"{url}: one page of {page.dtype}, photometric {page.photometric!r}; this snippet reads "
                         "grey frames of whole or real numbers whose 0 is black (MINISBLACK), as stored: a "
                         "palette's indices and an inverted grey scale are not that")
    return _Layout(h, w, dtype, _raw_offset(page))


def _box(page: tifffile.TiffPage, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """Rows y0:y1 and columns x0:x1 of a grey page: only the strips or tiles that meet the box are read and
    decoded."""
    out = np.zeros((y1 - y0, x1 - x0), np.dtype(page.dtype).newbyteorder("="))
    fh = page.parent.filehandle
    for i, (offset, count) in enumerate(zip(page.dataoffsets, page.databytecounts)):
        _, (_, _, y, x, _), (_, h, w, _) = page.decode(None, i)     # where segment i lies; nothing is decoded
        ya, yb, xa, xb = max(y, y0), min(y + h, y1), max(x, x0), min(x + w, x1)
        if ya >= yb or xa >= xb or not count:
            continue
        fh.seek(offset)
        seg = page.decode(fh.read(count), i)[0]                     # (1, rows, columns, 1)
        out[ya - y0:yb - y0, xa - x0:xb - x0] = seg[0, ya - y:yb - y, xa - x:xb - x, 0]
    return out


def _asked(region: dict[str, int | slice], axes: str, shape: tuple[int, ...]) -> list[np.ndarray]:
    """The indices asked for on each axis, as numpy takes them (IndexError when out of range)."""
    unknown = sorted(set(region) - set(axes))
    if unknown:
        raise ValueError(f"the region names the axes {unknown}; the array has {axes!r}")
    return [np.arange(n)[region.get(a, slice(None))] for a, n in zip(axes, shape)]


class _Frames:
    """The raw: frame t is the file with the t-th lowest number."""
    axes = "tyx"                # also for one file
    # one file per frame of a movie. The harness asks for one frame a read (t is an index); a plane of this access
    # it reads whole when it is small enough to hold, which is one file, and a larger one by region, which `read`
    # serves from the rows of the region
    access = "plane"
    voxel_size_nm = None        # the files state no pixel size (a resolution of 1/1 without a unit, or none)

    def __init__(self, io: IO, frames: list[tuple[int, str]]):
        self._io = io
        self.numbers = [n for n, _ in frames]
        self._urls = [u for _, u in frames]
        self._last: tuple[int, tifffile.TiffFile, _Layout] | None = None    # the last file read, kept open
        self._first: _Layout | None = None
        tif, first = self._file(0, False)
        self._first = first
        self.resolution = _resolution(tif.pages[0])     # of the first frame; only a TrackMate label asks for it
        self.shape = (len(frames), first.height, first.width)
        self.dtype = first.dtype

    def __del__(self) -> None:          # the harness never closes arrays; the last file's handle goes with it
        last = getattr(self, "_last", None)
        if last is not None:
            last[1].close()

    def _file(self, k: int, whole: bool) -> tuple[tifffile.TiffFile, _Layout]:
        """File k opened and checked against the first file; it stays open until another file is read. With
        `whole`, a file that is not open yet is read through first: its one frame is wanted, which is the file, so
        header and pixels come in one request (kept in the job's block cache) and not in one each."""
        if self._last is not None and self._last[0] == k:
            return self._last[1], self._last[2]
        if self._last is not None:
            self._last[1].close()
            self._last = None
        url = self._urls[k]
        try:
            try:
                fh = self._io.open(url)
                if whole:
                    while fh.read(RUN):
                        pass
                    fh.seek(0)
                tif = tifffile.TiffFile(fh)
            except NeedsFetch:      # a deflated zip member, or a server without Range: stage the whole file
                tif = tifffile.TiffFile(self._io.fetch(url))
        except tifffile.TiffFileError as e:
            raise ValueError(f"{url} is not a TIFF file ({e}); give urls that match the frames' TIFF files only "
                             "(and, for a label, the one track .xml)") from None
        try:
            layout = _layout(tif, url)
            first = self._first
            if first is not None and (layout.height, layout.width, layout.dtype) != first[:3]:
                raise ValueError(f"{url} is {layout.offer()} and the first frame {self._urls[0]} is "
                                 f"{first.offer()}: the frames of one series agree, since an array has one shape "
                                 "and dtype. Give urls that match the frames of one series, one array per series")
        except BaseException:
            tif.close()
            raise
        self._last = (k, tif, layout)
        return tif, layout

    def _rows(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0:y1 and columns x0:x1 of frame k."""
        first = self._first
        tif, layout = self._file(k, first is not None and (y0, y1, x0, x1) == (0, first.height, 0, first.width))
        if layout.offset is None:
            return _box(tif.pages[0], y0, y1, x0, x1)
        stored = layout.dtype.newbyteorder(tif.byteorder)
        row = layout.width * stored.itemsize
        fh = tif.filehandle
        fh.seek(layout.offset + y0 * row)
        buf = fh.read((y1 - y0) * row)      # whole rows: the transport reads in 1 MiB blocks, so columns save nothing
        if len(buf) != (y1 - y0) * row:
            raise ValueError(f"{self._urls[k]}: the file ends inside its pixel data")
        return np.frombuffer(buf, stored).reshape(y1 - y0, layout.width)[:, x0:x1].astype(layout.dtype, copy=False)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        asked = _asked(region, self.axes, self.shape)
        ts, rows, cols = (np.atleast_1d(a) for a in asked)
        out = np.empty((len(ts), len(rows), len(cols)), self.dtype)
        if out.size:
            y0, y1, x0, x1 = int(rows.min()), int(rows.max()) + 1, int(cols.min()), int(cols.max()) + 1
            for i, k in enumerate(ts.tolist()):         # the harness asks for one frame a read
                out[i] = self._rows(k, y0, y1, x0, x1)[np.ix_(rows - y0, cols - x0)]
        return out[tuple(0 if a.ndim == 0 else slice(None) for a in asked)]


# ---------------------------------------------------------------------------------------------------------------
# the tracks


def _number(text: str | None) -> float | None:
    """A plain finite number, or None."""
    try:
        value = float(text) if text is not None else math.nan
    except ValueError:
        return None
    return value if math.isfinite(value) else None


class _Document:
    """The target of the XML parser: the detections of every particle, kept as flat columns."""

    def __init__(self, url: str):
        self.url = url
        self.path: list[str] = []
        self.kind = ""                              # the root element's tag
        self.root_attrib: dict[str, str] = {}
        self.children: dict[str, int] = {}          # the elements under the root, by tag
        self.particles = 0
        self.ids = array("q")
        self.ts = array("q")
        self.xs = array("d")
        self.ys = array("d")
        self.zs: set[float] = set()

    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise ValueError(f"{self.url}: the document declares a DOCTYPE ({name!r}), which a track XML has no use "
                         f"for; it is not read. {READS}")

    def start(self, tag: str, attrib: dict[str, str]) -> None:
        self.path.append(tag)
        depth = len(self.path)
        if depth == 1:
            if tag not in (ISBI, TRACKMATE):
                raise ValueError(f"{self.url}: the root element is <{tag[:60]}>; {READS}")
            self.kind, self.root_attrib = tag, dict(attrib)
            return
        if depth == 2:
            self.children[tag] = self.children.get(tag, 0) + 1
        particle = [ISBI, "TrackContestISBI2012", "particle"] if self.kind == ISBI else [TRACKMATE, "particle"]
        if self.path == particle:
            self.particles += 1
        elif self.path == [*particle, "detection"]:
            t, x, y, z = (_number(attrib.get(key)) for key in "txyz")
            if t is None or t < 0 or t != int(t) or x is None or y is None:
                shown = {key: str(attrib.get(key))[:40] for key in "txyz"}
                raise ValueError(f"{self.url}: a <detection> of particle {self.particles} has {shown}; a detection "
                                 "has a frame t, a whole number from 0, and plain numbers x and y")
            self.ids.append(self.particles)
            self.ts.append(int(t))
            self.xs.append(x)
            self.ys.append(y)
            self.zs.add(0.0 if z is None else z)

    def end(self, tag: str) -> None:
        self.path.pop()

    def data(self, text: str) -> None:
        pass

    def close(self) -> None:
        pass


def _open(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:              # a deflated zip member: staged whole
        return open(io.fetch(url), "rb")


def _document(io: IO, url: str) -> _Document:
    """The track XML, parsed as a stream and checked to be one of the two documents this snippet reads."""
    doc = _Document(url)
    parser = ElementTree.XMLParser(target=doc)
    try:
        with _open(io, url) as fh:
            for block in iter(lambda: fh.read(BLOCK), b""):
                parser.feed(block)
        parser.close()
    except ElementTree.ParseError as e:
        raise ValueError(f"{url}: does not parse as XML ({e}); {READS}") from None
    kind = doc.kind
    found = ", ".join(f"<{tag[:40]}> ({n})" for tag, n in sorted(doc.children.items())[:LISTED]) or "no elements"
    if not doc.particles:
        raise ValueError(f"{url}: the root <{kind}> holds {found} and no <particle>"
                         f"{' in a <TrackContestISBI2012>' if kind == ISBI else ''}; {READS}")
    if not len(doc.ts):
        raise ValueError(f"{url}: its {doc.particles} <particle> hold no <detection>; {READS}")
    planes = sorted(doc.zs)
    if planes != [0.0]:
        raise ValueError(f"{url}: the detections have z {planes[0]:g} to {planes[-1]:g} ({len(planes)} values); "
                         "the frames are single planes, so the tracks of a 2D series all have z 0. Tracks through "
                         "a volume are read by another snippet")
    return doc


class _Points:
    """The label: every detection marks one pixel of its frame with its track's id."""
    axes = "tyx"
    access = "plane"            # a read costs no bytes (the document is read at open): the harness may search a plane
    voxel_size_nm = None
    dtype = np.dtype(np.uint32)

    def __init__(self, url: str, doc: _Document, numbers: list[int], height: int, width: int,
                 resolution: tuple[float, float]):
        self.shape = (len(numbers), height, width)
        units = doc.root_attrib.get("spaceUnits", "")
        if doc.kind == TRACKMATE and any(r not in (0.0, 1.0) for r in resolution):
            # ImageJ, in which TrackMate runs, takes a TIFF's pixel as 1 / resolution of the tag's unit, and as 1
            # where the resolution is 0; TrackMate's positions are lengths in that unit
            raise ValueError(
                f"{url}: a TrackMate track export (spaceUnits {units!r}), and the frame files state a resolution "
                f"of {resolution[0]:g} x {resolution[1]:g} pixels per unit: its positions are then lengths, not "
                "pixels. This snippet reads an export made on frames without a calibration (XResolution and "
                "YResolution 1 or 0, whatever the unit), whose positions count pixels")
        ids = np.frombuffer(doc.ids, np.int64)
        ts = np.frombuffer(doc.ts, np.int64)
        # a pixel's centre is at its index (pixel 0 covers -0.5 to 0.5), so a position marks the nearest index
        cols = np.floor(np.frombuffer(doc.xs, np.float64) + 0.5).astype(np.int64)
        rows = np.floor(np.frombuffer(doc.ys, np.float64) + 0.5).astype(np.int64)
        held = sorted(set(ts.tolist()))
        if doc.kind == ISBI:        # t is the number in a frame file's name
            index = {n: i for i, n in enumerate(numbers)}
            lost = [t for t in held if t not in index]
            if lost:
                raise ValueError(
                    f"{url}: its detections are on the frames t {_runs(held)}, and the frame files have the "
                    f"numbers {_runs(numbers)}: {len(lost)} frames of the tracks have no file ({_runs(lost)}). In "
                    "this document t is the number in a frame's file name (<name> t007 z0.tif is t 7). Give the "
                    "frame files of the series the document was made for, all of them")
            frames = np.array([index[t] for t in ts.tolist()], np.int64)
        else:                       # t counts the frames TrackMate opened from 0: the index in number order
            if held[-1] >= len(numbers):
                raise ValueError(
                    f"{url}: its detections are on the frames t {_runs(held)}, and there are {len(numbers)} frame "
                    f"files (numbers {_runs(numbers)}, frames 0..{len(numbers) - 1}). In a TrackMate track export "
                    "t counts the frames it was made on from 0, whatever number the first file has. Give the "
                    "frame files of the series the document was made for, all of them")
            frames = ts
        inside = (rows >= 0) & (rows < height) & (cols >= 0) & (cols < width)
        # a position off the frame is not marked: a simulated particle may leave the field. A detector finds its
        # spots on pixels, so a TrackMate position off the frame says the positions are not pixels of these frames
        self.outside = int((~inside).sum())
        if self.outside and doc.kind == TRACKMATE:
            raise ValueError(
                f"{url}: {self.outside} of its {len(ts)} detections lie off the frames, which are {width} columns "
                f"by {height} rows: x spans {min(doc.xs):g}..{max(doc.xs):g} and y {min(doc.ys):g}..{max(doc.ys):g} "
                f"(spaceUnits {units!r}). TrackMate finds its spots on the pixels, so these positions do not count "
                "the pixels of these frames: the document belongs to other frames, or its positions are lengths")
        # by frame, and within a frame the lowest id last, so that it is the one a shared pixel keeps
        order = np.lexsort((-ids[inside], frames[inside]))
        self._frames = frames[inside][order]
        self._rows, self._cols, self._ids = rows[inside][order], cols[inside][order], ids[inside][order]
        if int(ids.max()) > np.iinfo(self.dtype).max:
            raise ValueError(f"{url}: {int(ids.max())} particles; the ids are painted as uint32")

    def _frame(self, t: int, rows: np.ndarray, cols: np.ndarray) -> np.ndarray:
        out = np.zeros((len(rows), len(cols)), self.dtype)
        a, b = np.searchsorted(self._frames, [t, t + 1])
        if a == b or not out.size:
            return out
        y0, x0 = int(rows.min()), int(cols.min())
        plane = np.zeros((int(rows.max()) + 1 - y0, int(cols.max()) + 1 - x0), self.dtype)
        ys, xs, ids = self._rows[a:b] - y0, self._cols[a:b] - x0, self._ids[a:b]
        keep = (ys >= 0) & (ys < plane.shape[0]) & (xs >= 0) & (xs < plane.shape[1])
        plane[ys[keep], xs[keep]] = ids[keep]       # in order: the last written, the lowest id, stays
        return plane[np.ix_(rows - y0, cols - x0)]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        asked = _asked(region, self.axes, self.shape)
        ts, rows, cols = (np.atleast_1d(a) for a in asked)
        out = np.zeros((len(ts), len(rows), len(cols)), self.dtype)
        for i, t in enumerate(ts.tolist()):
            out[i] = self._frame(t, rows, cols)
        return out[tuple(0 if a.ndim == 0 else slice(None) for a in asked)]


# ---------------------------------------------------------------------------------------------------------------


def _expand(urls: list[str], io: IO) -> list[str]:
    """The files that urls stand for, in the urls' order, a glob's files sorted by name."""
    files: list[str] = []
    for url in urls:
        try:
            files += io.expand(url)
        except ValueError as e:     # a glob that matches nothing
            raise ValueError(f"urls: {e}") from None
    if len(set(files)) != len(files):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return files


def open_array(src: Source, io: IO) -> Array:
    if src.params:
        raise ValueError(f"this snippet takes no params, got {sorted(src.params)}: the urls decide what is read "
                         "(the frame files: the raw; one track .xml and the frame files: the label)")
    if not src.urls:
        raise ValueError("no urls: give the frame files of one series, e.g. '<zip url>::<folder>/*.tif', and for a "
                         "label the series' track .xml as well")
    files = _expand(list(src.urls), io)
    tracks = [u for u in files if _name(u).lower().endswith(".xml")]
    frames = [u for u in files if not _name(u).lower().endswith(".xml")]
    if len(tracks) > 1:
        raise ValueError(f"the urls stand for {len(tracks)} .xml files ({_listed([_name(u) for u in tracks])}); a "
                         "label is the tracks of ONE document. Name one, and match the frames with a glob that "
                         "leaves the .xml files out, e.g. '<folder>/*.tif'")
    if not frames:
        raise ValueError(f"the urls stand for {_name(tracks[0])!r} and no frame file: the tracks are marked on the "
                         "grid of their frames, whose number, order, height and width come from the frame files. "
                         "Give the urls of the raw this label pairs with as well, e.g. '<zip url>::<folder>/*.tif'")
    series = _Frames(io, _ordered(frames))
    if not tracks:
        return series
    points = _Points(tracks[0], _document(io, tracks[0]), series.numbers, series.shape[1], series.shape[2],
                     series.resolution)
    del series                      # its first frame's file is closed with it; the label reads no frame
    return points
