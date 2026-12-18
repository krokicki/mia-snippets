"""Single-page grey TIFF images of differing height and width in one HTTP folder and their label TIFFs in
another, paired by file stem where the two names differ at the end (`Images/<stem>.tif` with
`Labels/<stem>_labeled.tif`) and where pairing is partial. One pair per z plane, as zyx.

The planes of both arrays are the stems that both folders hold, ordered by stem as strings, so plane k of the label
array is the label of plane k of the image array whatever the two listings hold and however they sort. A file
without a partner is no plane; open names every such file until the binding states the number of planes (`count`).

The files differ in size and an array has one shape, so every plane is `params.canvas` (height, width): a file's
pixels sit unchanged in the centre of its plane and the rest of the plane is 0, an image and its label at the same
place. Nothing is cropped or resampled: a file larger than the canvas raises. Without `canvas` open measures it
from the headers of the label files and raises with the canvas to give.

`open_array` lists both folders and reads the first file's header. `read` reads, of each file it needs, the header
and the rows of the region: by range where the pixels are stored raw in one run, else the strips that the region
meets. A label array also reads the header of the plane's image and raises unless both have one height and width.
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

ARRAYS = ("images", "labels")
GLOB_CHARS = "*?["
LISTED = 40                 # file names an error lists
NAMED = 6                   # sizes the canvas error names
RUNGS = (90, 95, 98, 99, 100)   # the canvases the canvas error offers: these percentiles of the heights and widths
RUN = 8 << 20               # a file wanted whole is read through in requests of this size (the transport's piece)
PARALLEL = 4                # headers read side by side when the canvas is measured


class _Layout(NamedTuple):
    """What the one page of a file holds."""
    height: int
    width: int
    dtype: np.dtype                 # native byte order
    offset: int | None              # where the pixels start when they are stored raw in one run, rows in order

    def offer(self) -> str:
        return f"{self.dtype.name} {self.height}x{self.width} (height x width)"


class _Pair(NamedTuple):
    stem: str
    own: str                        # the url of this array's file
    partner: str                    # the url of the other array's file


def _name(url: str) -> str:
    """The file name of a plain or member url: what follows its last `/` (or the `::` of a top-level member)."""
    return url.rsplit("/", 1)[-1].rsplit("::", 1)[-1]


def _listed(names: list[str]) -> str:
    return ", ".join(names[:LISTED]) + (f", ... ({len(names)} in all)" if len(names) > LISTED else "")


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


def _layout(tif: tifffile.TiffFile, url: str, labels: bool) -> _Layout:
    """The layout of a file that holds one grey plane; any other file raises with what tifffile reads in it."""
    page = tif.pages[0]
    several = tif.pages.is_multipage        # the first two IFDs at most
    series = tif.series[0]
    h, w = page.imagelength, page.imagewidth
    one = (not several and len(tif.series) == 1 and page.samplesperpixel == 1 and series.axes == "YX"
           and tuple(series.shape) == (h, w))
    if not one:
        raise ValueError(
            f"{url}: a TIFF of {'several pages' if several else '1 page'} and {len(tif.series)} series; tifffile "
            f"reads series 0 ({series.kind}) as axes {series.axes!r} {tuple(series.shape)} and page 0 as "
            f"{page.axes!r} {tuple(page.shape)}. This snippet reads files that hold ONE grey plane: one page of "
            "one sample per pixel (YX). A stack or a colour image is another snippet's; a single such file among "
            "the others is left out with its stem in params.skip")
    dtype = np.dtype(page.dtype).newbyteorder("=")
    kinds = "ui" if labels else "uif"
    if int(page.photometric) != 1 or dtype.kind not in kinds:
        raise ValueError(f"{url}: one page of {page.dtype}, photometric {page.photometric!r}; this snippet reads "
                         + ("label planes of whole numbers" if labels else "grey planes of whole or real numbers")
                         + " whose 0 is black (MINISBLACK), as stored: a palette's indices and an inverted grey "
                           "scale are not that")
    return _Layout(h, w, dtype, _raw_offset(page))


def _open(io: IO, url: str, whole: bool = False) -> tifffile.TiffFile:
    """The TIFF at url, opened by range. With `whole` the file is read through first: all of it is wanted, so
    header and pixels come in one request (kept in the job's block cache) and not in one each."""
    try:
        try:
            fh = io.open(url)
            if whole:
                while fh.read(RUN):
                    pass
                fh.seek(0)
            return tifffile.TiffFile(fh)
        except NeedsFetch:          # a server without Range: stage the whole file
            return tifffile.TiffFile(io.fetch(url))
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url} is not a TIFF file ({e}); give urls that match the TIFF files only, or leave the "
                         "pair out with its stem in params.skip") from None


def _header(io: IO, url: str, labels: bool) -> _Layout:
    """The layout of the file at url; the file is closed again."""
    with _open(io, url) as tif:
        return _layout(tif, url, labels)


def _strips(page: tifffile.TiffPage, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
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


class _Planes:
    axes = "zyx"                # also for one pair
    # one file per z plane. A plane small enough to hold the harness reads whole, which is one file in one piece;
    # a region is served from the rows of the file that it meets
    access = "plane"
    # the files of one array state different pixel sizes (ImageJ files with their own XResolution each), and an
    # array has one: none is given
    voxel_size_nm = None

    def __init__(self, io: IO, pairs: list[_Pair], canvas: tuple[int, int], labels: bool):
        self._io, self._pairs, self._canvas, self._labels = io, pairs, canvas, labels
        self._last: tuple[int, tifffile.TiffFile, _Layout] | None = None    # the last file read, kept open
        self._checked: set[int] = set()         # label planes whose image was found to have the label's size
        self.shape = (len(pairs), *canvas)
        self.dtype = _header(io, pairs[0].own, labels).dtype        # the first file's; every other must have it

    def __del__(self) -> None:          # the harness never closes arrays; the last file's handle goes with it
        last = getattr(self, "_last", None)
        if last is not None:
            last[1].close()

    def _file(self, k: int, whole: bool) -> tuple[tifffile.TiffFile, _Layout]:
        """File k opened and checked against the array's dtype and canvas (and, a label, against the size of its
        image); it stays open until another file is read."""
        if self._last is not None and self._last[0] == k:
            return self._last[1], self._last[2]
        if self._last is not None:
            self._last[1].close()
            self._last = None
        pair = self._pairs[k]
        tif = _open(self._io, pair.own, whole)
        try:
            layout = _layout(tif, pair.own, self._labels)
            if layout.dtype != self.dtype:
                raise ValueError(f"{pair.own} is {layout.offer()} and the first file {self._pairs[0].own} is "
                                 f"{self.dtype.name}: the files of one array must have one dtype. Leave the pair "
                                 f"out with params.skip: ['{pair.stem}'] on both arrays, or bind the files of "
                                 "each dtype as an array of their own")
            (h, w), (H, W) = layout[:2], self._canvas
            if h > H or w > W:
                raise ValueError(f"{pair.own} is {h}x{w} (height x width), larger than params.canvas {H}x{W}; "
                                 "nothing is cropped. Leave params.canvas out once: open then measures the files "
                                 "and names the canvases to choose from, with the stems that do not fit each")
            if self._labels and k not in self._checked:
                image = _header(self._io, pair.partner, False)
                if (image.height, image.width) != (h, w):
                    raise ValueError(f"the label {pair.own} is {h}x{w} (height x width) and its image "
                                     f"{pair.partner} is {image.height}x{image.width}: the two do not lie on one "
                                     "grid, so the label would not land on its image. Leave the pair out with "
                                     f"params.skip: ['{pair.stem}'] on both arrays")
                self._checked.add(k)
        except BaseException:
            tif.close()
            raise
        self._last = (k, tif, layout)
        return tif, layout

    def _rows(self, k: int, tif: tifffile.TiffFile, layout: _Layout, y0: int, y1: int, x0: int,
              x1: int) -> np.ndarray:
        """Rows y0:y1 and columns x0:x1 of file k, in the file's own coordinates."""
        if layout.offset is None:
            return _strips(tif.pages[0], y0, y1, x0, x1)
        stored = layout.dtype.newbyteorder(tif.byteorder)
        row = layout.width * stored.itemsize
        fh = tif.filehandle
        fh.seek(layout.offset + y0 * row)
        buf = fh.read((y1 - y0) * row)      # whole rows: the transport reads in 1 MiB blocks, so columns save nothing
        if len(buf) != (y1 - y0) * row:
            raise ValueError(f"{self._pairs[k].own}: the file ends inside its pixel data")
        return np.frombuffer(buf, stored).reshape(y1 - y0, layout.width)[:, x0:x1].astype(layout.dtype, copy=False)

    def _box(self, k: int, y0: int, y1: int, x0: int, x1: int, out: np.ndarray) -> None:
        """Rows y0:y1 and columns x0:x1 of plane k into `out`: file k unchanged in the centre of the canvas, 0
        around it."""
        H, W = self._canvas
        tif, layout = self._file(k, (y0, y1, x0, x1) == (0, H, 0, W))      # the whole plane is the whole file
        h, w = layout.height, layout.width
        top, left = (H - h) // 2, (W - w) // 2
        out[...] = 0
        ya, yb, xa, xb = max(y0, top), min(y1, top + h), max(x0, left), min(x1, left + w)
        if ya < yb and xa < xb:
            out[ya - y0:yb - y0, xa - x0:xb - x0] = self._rows(k, tif, layout, ya - top, yb - top, xa - left,
                                                               xb - left)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        zs, rows, cols = (np.atleast_1d(a) for a in asked)
        out = np.empty((len(zs), len(rows), len(cols)), self.dtype)
        if out.size:
            y0, y1, x0, x1 = int(rows.min()), int(rows.max()) + 1, int(cols.min()), int(cols.max()) + 1
            box = len(rows) == y1 - y0 and len(cols) == x1 - x0 and rows[0] == y0 and cols[0] == x0
            for i, k in enumerate(zs.tolist()):
                if box:                 # rows and columns in order, none left out: written in place
                    self._box(k, y0, y1, x0, x1, out[i])
                else:
                    whole = np.empty((y1 - y0, x1 - x0), self.dtype)
                    self._box(k, y0, y1, x0, x1, whole)
                    out[i] = whole[np.ix_(rows - y0, cols - x0)]
        return out[tuple(0 if a.ndim == 0 else slice(None) for a in asked)]


def _expand(urls: list[str], io: IO, what: str) -> list[str]:
    """The files that urls stand for, in the urls' order, a glob's files sorted by name."""
    files: list[str] = []
    for url in urls:
        try:
            files += io.expand(url)
        except ValueError as e:     # a glob that matches nothing
            raise ValueError(f"{what}: {e}") from None
    if len(set(files)) != len(files):
        raise ValueError(f"{what}: the urls (after glob expansion) name the same file twice")
    return files


def _stems(files: list[str], suffix: str, what: str, key: str) -> dict[str, str]:
    """The files by stem: their file name without `suffix`."""
    names = [_name(u) for u in files]
    wrong = [n for n in names if not n.endswith(suffix) or n == suffix]
    if wrong:
        raise ValueError(f"params.{key} {suffix!r} is not the end of {len(wrong)} of the {len(files)} files that "
                         f"{what} stand for: {_listed(wrong)}. It is what follows the shared stem in every file "
                         "name, e.g. '.tif' for 'Case1-0.tif' and '_labeled.tif' for 'Case1-0_labeled.tif'; give "
                         "urls that match those files only")
    stems = [n[:-len(suffix)] for n in names]
    twice = sorted(s for s, n in Counter(stems).items() if n > 1)
    if twice:
        raise ValueError(f"{what} stand for several files of one stem ({_listed(twice)}): a stem must be one "
                         "file, so bind one folder per array")
    return dict(zip(stems, files))


def _pairs(own: dict[str, str], partner: dict[str, str], suffix: str, partner_suffix: str, skip: list[str],
           only: list[str] | None, count: int | None) -> list[_Pair]:
    """The array's planes: the stems both sides hold (of `only`, when given), minus `skip`, ordered by stem.
    Raises unless `count` is their number, naming the files that have no partner."""
    unknown = [s for s in skip if s not in own and s not in partner]
    if unknown:
        raise ValueError(f"params.skip {unknown!r}: not the stem of a file of this array or of params.partner. A "
                         f"stem is a file name without its suffix ({suffix!r} here, {partner_suffix!r} there); "
                         f"the stems here: {_listed(sorted(own))}")
    if only is not None:
        unpaired = [s for s in only if s not in own or s not in partner]
        if unpaired:
            raise ValueError(f"params.only {unpaired!r}: not stems that both this array and params.partner hold. A "
                             f"stem is a file name without its suffix ({suffix!r} here, {partner_suffix!r} "
                             f"there); the stems on both sides: {_listed(sorted(own.keys() & partner.keys()))}")
        own, partner = {s: own[s] for s in only}, {s: partner[s] for s in only}
    left = set(skip)
    stems = sorted((own.keys() & partner.keys()) - left)
    lone = sorted(own.keys() - partner.keys() - left)
    missing = sorted(partner.keys() - own.keys() - left)
    found = (f"the {len(own)} files of this array (<stem>{suffix}) and the {len(partner)} of params.partner "
             f"(<stem>{partner_suffix}){'' if only is None else ' that params.only names'} pair by stem into "
             f"{len(stems)} planes" + (f", params.skip leaving out {len(left)} stems" if left else "")
             + (f"; {len(lone)} files here have no partner: {_listed([_name(own[s]) for s in lone])}" if lone else "")
             + (f"; {len(missing)} partner files have no file here: "
                f"{_listed([_name(partner[s]) for s in missing])}" if missing else ""))
    if not stems:
        raise ValueError(f"{found}. No stem is on both sides: check params.suffix and params.partner_suffix "
                         f"against the names, e.g. {_name(next(iter(own.values())))} here and "
                         f"{_name(next(iter(partner.values())))} there")
    if count is None:
        raise ValueError(f"params.count is needed: {found}. Files without a partner are planes of neither array. "
                         "Read the lists: if those files do pair under another name, the suffixes are wrong. Else "
                         f"give count: {len(stems)} on this array and on the one it pairs with")
    if count != len(stems):
        raise ValueError(f"{found}, not params.count {count}: a listing changed or came back incomplete (try "
                         "again), or the binding is wrong")
    return [_Pair(s, own[s], partner[s]) for s in stems]


def _measured(io: IO, pairs: list[_Pair], labels: bool) -> str:
    """The sizes of the array's planes, read from the header of every pair's label file, and the canvases to
    choose from: the one that holds every file, and smaller ones with the stems that do not fit them."""
    urls = [p.own if labels else p.partner for p in pairs]
    with ThreadPoolExecutor(PARALLEL) as pool:
        heads = list(pool.map(lambda url: _header(io, url, True), urls))
    hs, ws = np.array([h.height for h in heads]), np.array([h.width for h in heads])
    kh, kw = int(np.argmax(hs)), int(np.argmax(ws))
    sizes = Counter((h.height, h.width) for h in heads).most_common()
    rungs: dict[tuple[int, int], str] = {}
    for q in RUNGS:
        fit = (hs <= np.percentile(hs, q, method="higher")) & (ws <= np.percentile(ws, q, method="higher"))
        H, W = int(hs[fit].max()), int(ws[fit].max())       # the smallest canvas for the files that fit
        out = [p.stem for p, f in zip(pairs, fit.tolist()) if not f]
        share = float((hs[fit] * ws[fit]).mean()) / (H * W)
        rungs[H, W] = (f"canvas: [{H}, {W}] holds {'all' if not out else int(fit.sum())} planes, a file filling "
                       f"{share:.0%} of its plane on average"
                       + (f", with count: {int(fit.sum())} and {len(out)} more stems in skip: [{', '.join(out)}]"
                          if out else ""))
    return (f"the {len(urls)} label files of the array's planes are {hs.min()} to {hs[kh]} pixels high and "
            f"{ws.min()} to {ws[kw]} wide, in {len(sizes)} different sizes (height x width: "
            + ", ".join(f"{h}x{w} x{n}" for (h, w), n in sizes[:NAMED]) + (", ..." if len(sizes) > NAMED else "")
            + f"); the tallest is {_name(urls[kh])} ({hs[kh]}x{ws[kh]}), the widest {_name(urls[kw])} "
            f"({hs[kw]}x{ws[kw]}). Every plane is the canvas, a file in its centre and 0 around it, so a smaller "
            "canvas holds fewer files and less fill. Choose one of: " + "; ".join(rungs.values()))


def _suffix(value: object, key: str) -> str:
    if not isinstance(value, str) or not value or "/" in value or any(ch in value for ch in GLOB_CHARS):
        raise ValueError(f"params.{key} is needed: the end of the file names that follows the stem an image "
                         "shares with its label, such as '.tif' or '_labeled.tif', without '/' or glob "
                         f"characters; got {value!r}")
    return value


def _strings(value: object, key: str, what: str) -> list[str]:
    if not (isinstance(value, list) and value and all(isinstance(v, str) and v for v in value)
            and len(set(value)) == len(value)):
        raise ValueError(f"params.{key} must be a list of different {what}, got {value!r}")
    return list(value)


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    array, count, canvas = p.get("array"), p.get("count"), p.get("canvas")
    if array not in ARRAYS:
        raise ValueError(f"params.array must be one of {ARRAYS}: 'images' on the array whose urls are the images "
                         f"(the raw), 'labels' on the array whose urls are their labels; got {array!r}")
    if not src.urls:
        raise ValueError("no urls: each url is a file or a glob over this array's folder, e.g. "
                         "'<dir url>/Labels/::*_labeled.tif'")
    if p.get("partner") is None:
        raise ValueError("params.partner is needed: the urls of the array this one pairs with, as a list, e.g. "
                         "['<dir url>/Labels/::*_labeled.tif'] on the images and ['<dir url>/Images/::*.tif'] on "
                         "the labels")
    partner_urls = _strings(p["partner"], "partner", "urls (files or globs)")
    suffix, partner_suffix = _suffix(p.get("suffix"), "suffix"), _suffix(p.get("partner_suffix"), "partner_suffix")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(
            isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    stems = "stems (file names without their suffix)"
    skip = _strings(p["skip"], "skip", stems) if p.get("skip") is not None else []
    only = _strings(p["only"], "only", stems) if p.get("only") is not None else None
    own_files = _expand(list(src.urls), io, "urls")
    partner_files = _expand(partner_urls, io, "params.partner")
    both = sorted(set(own_files) & set(partner_files))
    if both:
        raise ValueError(f"the urls and params.partner stand for the same {len(both)} files "
                         f"({_listed([_name(u) for u in both])}): a file is an image or a label. Give each side "
                         "urls that match its own files only")
    labels = array == "labels"
    pairs = _pairs(_stems(own_files, suffix, "the urls", "suffix"),
                   _stems(partner_files, partner_suffix, "the urls of params.partner", "partner_suffix"),
                   suffix, partner_suffix, skip, only, count)
    if canvas is None:
        raise ValueError(f"params.canvas is needed: {_measured(io, pairs, labels)}. Give the canvas, and the count "
                         "and skip that go with it, on this array and on the one it pairs with; the stems left "
                         "out can be bound as a further array with params.only")
    return _Planes(io, pairs, (canvas[0], canvas[1]), labels)
