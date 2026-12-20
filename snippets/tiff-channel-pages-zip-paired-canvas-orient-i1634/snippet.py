"""TIFFs of differing height and width, chosen by glob from the members of a zip, one file per z plane on a centred
canvas: files whose pages are channels (an OME-TIFF of 46 float32 pages: zcyx) and files of one grey page (masks:
zyx), ordered by a key taken from each name and, with `pairs`, held to the same images as the paired sets.

One of the sets may be stored with its rows and columns laid out differently from the other (here the images are
1001x1000 where their masks are 1000x1001). `orient` names the operation that puts this array's files on the
grid of the others, and `pairs_orient` the operation of each paired set, so that a file's height and width can be
checked against its partners' after both were oriented. Which operation it is cannot be told from the shapes; the
README says how it was proven for the tested record.

A deflated member is staged whole with `io.fetch`, a stored one is read by range. Of a staged file only the strips
under the region asked for are decoded, of the channel pages asked for.
"""
import re
import struct
from fnmatch import fnmatchcase
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

# An operation, as how pixel (row, column) of the oriented image is found in the stored one of h x w:
# (rows and columns exchanged, the stored row counted from the last, the stored column counted from the last).
# With the exchange, oriented [r, c] is stored [c, r], each index then counted from the end where the flag says so.
ORIENT = {
    "none": (False, False, False),              # a
    "transpose": (True, False, False),          # a.T                 oriented [r, c] = stored [c, r]
    "rot90-ccw": (True, False, True),           # numpy.rot90(a, 1)   oriented [r, c] = stored [c, w-1-r]
    "rot90-cw": (True, True, False),            # numpy.rot90(a, -1)  oriented [r, c] = stored [h-1-c, r]
    "anti-transpose": (True, True, True),       # a[::-1, ::-1].T     oriented [r, c] = stored [h-1-c, w-1-r]
}
OFFER_MAX = 40
PIXELS = re.compile(r"<(?:\w+:)?Pixels\b[^>]*>")       # an OME-XML's first Pixels element
READS = ("this snippet reads TIFFs of one series, one sample a pixel: one page (axes YX), or pages that the file "
         "calls channels (tifffile reads its axes as CYX, or its OME-XML has a Pixels element whose SizeC is the "
         "number of pages and whose SizeZ and SizeT are 1)")
Key = tuple[str, ...]


class _File:
    """One TIFF of a zip, read as its `orient` says. `load` reads its header; the pixels come with `box`."""

    def __init__(self, io: IO, url: str, orient: str):
        self._io, self.url, self.orient = io, url, orient
        self.size: tuple[int, int] | None = None    # (height, width) once oriented, known after `load`
        self._tif: tifffile.TiffFile | None = None
        self._fh: BinaryIO | None = None

    def load(self) -> None:
        """Open the file and read its header: what it holds, never its pixels."""
        if self._tif is not None:
            return
        try:
            fh, self.ranged = self._io.open(self.url), True         # a stored member: read by range
        except NeedsFetch:                                          # a deflated one: staged whole
            fh, self.ranged = open(self._io.fetch(self.url), "rb"), False
        try:
            try:
                tif = tifffile.TiffFile(fh)
            except (tifffile.TiffFileError, struct.error) as e:
                fh.seek(0)
                raise ValueError(f"{self.url} is not a TIFF ({e}; its first bytes are {fh.read(8)!r}); {READS}") from e
            if not len(tif.pages) or not len(tif.series):
                raise ValueError(f"{self.url} starts like a TIFF but holds no image")
            page, series = tif.pages[0], tif.series[0]
            kept = [(a, int(n)) for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX"]
            axes = "".join(a for a, _ in kept)
            said = PIXELS.search(page.description or "")
            sizes = {k: int(v) for k, v in re.findall(r'\bSize([CZT])\s*=\s*"(\d+)"', said[0])} if said else {}
            channels = len(kept) == 3 and axes[1:] == "YX" and (
                axes[0] == "C" or (sizes.get("C") == kept[0][1] and sizes.get("Z", 1) == sizes.get("T", 1) == 1))
            pages = list(series.pages)
            if (len(tif.series) != 1 or not (axes == "YX" or channels) or int(page.samplesperpixel) != 1
                    or len(pages) != (kept[0][1] if channels else 1) or any(p is None for p in pages)):
                raise ValueError(f"{self.url}: a TIFF of {len(tif.pages)} pages in {len(tif.series)} series, the "
                                 f"first with axes {series.axes!r} {tuple(series.shape)} in {len(pages)} pages, "
                                 f"{series.dtype} samples, {page.samplesperpixel} a pixel, OME-XML Pixels sizes "
                                 f"{sizes or 'none'}; {READS}")
        except BaseException:
            fh.close()
            raise
        self._tif, self._fh, self._pages = tif, fh, pages
        self.paged, self.dtype = bool(channels), np.dtype(series.dtype)
        self.stored = (kept[-2][1], kept[-1][1])
        self.size = self.stored[::-1] if ORIENT[self.orient][0] else self.stored

    def release(self) -> None:
        """Close the file; what `load` learnt of it stays."""
        if self._tif is not None:
            self._tif.close()
            self._fh.close()        # type: ignore[union-attr]
            self._tif = self._fh = None

    def measure(self) -> tuple[int, int]:
        """(height, width) of the oriented image, from the header."""
        if self.size is None:
            self.load()
            self.release()
        return self.size        # type: ignore[return-value]

    def said(self) -> str:
        """The size for an error: oriented, and as stored where that differs."""
        (h, w), (sh, sw) = self.measure(), self.stored
        return f"{h}x{w}" + (f" after orient {self.orient} (stored {sh}x{sw})" if self.orient != "none" else "")

    def box(self, chans: np.ndarray, rows: np.ndarray, cols: np.ndarray) -> np.ndarray:
        """The oriented image at the channel pages, rows and columns given: (chans, rows, cols)."""
        self.load()
        (h, w), (swap, last_y, last_x) = self.stored, ORIENT[self.orient]
        ys, xs = (cols, rows) if swap else (rows, cols)     # where in the stored image they lie
        ys, xs = (h - 1 - ys if last_y else ys), (w - 1 - xs if last_x else xs)
        y0, y1 = int(ys.min()), int(ys.max()) + 1
        out = np.empty((chans.size, rows.size, cols.size), self.dtype)
        for i, c in enumerate(chans.tolist()):
            part = self._rows(self._pages[c], y0, y1)[ys - y0][:, xs]
            out[i] = part.T if swap else part
        return out

    def _rows(self, page: tifffile.TiffPage | tifffile.TiffFrame, y0: int, y1: int) -> np.ndarray:
        """Rows [y0, y1) of a page as stored: the strips that hold them are read and decoded, and no others."""
        key, (h, w) = page.keyframe, self.stored
        per = int(key.rowsperstrip or 0)
        offsets, counts = page.dataoffsets, page.databytecounts
        if key.is_tiled or per < 1 or len(offsets) != -(-h // per) or len(counts) != len(offsets):
            return np.asarray(page.asarray()).reshape(h, w)[y0:y1]      # no strips of whole rows: the page
        out = np.zeros((y1 - y0, w), self.dtype)
        fh = self._tif.filehandle       # type: ignore[union-attr]
        for s in range(y0 // per, (y1 - 1) // per + 1):
            top = s * per
            n = min(per, h - top)
            fh.seek(offsets[s])
            strip = key.decode(fh.read(counts[s]), s)[0]
            if strip is None:           # a strip without bytes: nothing was written there
                continue
            if strip.size != n * w:
                raise ValueError(f"{self.url}: strip {s} of a page decodes to {strip.size} samples, not the "
                                 f"{n} rows of {w} its header says")
            a, b = max(y0, top), min(y1, top + n)
            out[a - y0:b - y0] = strip.reshape(n, w)[a - top:b - top]
        return out


class _Canvas:
    voxel_size_nm = None        # the files of one array need not share a pixel size, and a plane has one grid

    def __init__(self, files: list[_File], partners: list[list[_File]], canvas: tuple[int, int], measured: bool):
        self._files, self._partners, self._canvas, self._measured = files, partners, canvas, measured
        first = self._first = files[0]
        first.load()
        self._open: _File | None = first        # the one file held open
        self._paged, self._pages, self.dtype = first.paged, len(first._pages), first.dtype
        # a stored member is read by range, a box costing the strips under it; a deflated one is staged whole
        self.access = "chunk" if first.ranged else "plane"
        self.axes = "zcyx" if self._paged else "zyx"
        self.shape = (len(files), self._pages, *canvas) if self._paged else (len(files), *canvas)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # each axis as the indices it takes: an int gives a 0-d array (IndexError when out of range, like numpy)
        index = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        planes, rows, cols = index[0].ravel(), index[-2].ravel(), index[-1].ravel()
        chans = index[1].ravel() if self._paged else np.zeros(1, int)
        out = np.zeros((planes.size, chans.size, rows.size, cols.size), self.dtype)
        for i, k in enumerate(planes.tolist()):
            if not (chans.size and rows.size and cols.size):
                break
            file = self._file(k)            # its header is read whatever the region: its size says where the fill is
            (h, w), (H, W) = file.measure(), self._canvas
            top, left = (H - h) // 2, (W - w) // 2
            inside_y = np.flatnonzero((rows >= top) & (rows < top + h))
            inside_x = np.flatnonzero((cols >= left) & (cols < left + w))
            if inside_y.size and inside_x.size:
                out[i][:, inside_y[:, None], inside_x] = file.box(chans, rows[inside_y] - top, cols[inside_x] - left)
        return out.reshape(tuple(n for axis in index for n in axis.shape))

    def _file(self, k: int) -> _File:
        """File k, open and checked against the array and against its partners."""
        file = self._files[k]
        if self._open is not file:
            if self._open is not None:
                self._open.release()
            self._open = file
        file.load()
        (h, w), (H, W) = file.measure(), self._canvas
        if file.paged != self._paged or len(file._pages) != self._pages or file.dtype != self.dtype:
            raise ValueError(
                f"{file.url} holds {len(file._pages)} {'channel pages' if file.paged else 'page'} of {file.dtype}, "
                f"and the array is {self._pages} {'channel pages' if self._paged else 'page'} of {self.dtype} a "
                f"file, as {self._first.url} is; an array holds files of one kind, so choose them apart with "
                "params.glob")
        if h > H or w > W:
            hint = ("the file changed since open" if self._measured else
                    "nothing is cropped, so give a canvas that holds the largest image as it is oriented")
            raise ValueError(f"{file.url}: the image is {file.said()} (height x width), larger than the canvas "
                             f"{H}x{W}; {hint}")
        for theirs in self._partners:
            other = theirs[k]
            if other.measure() != (h, w):
                turned = other.measure() == (w, h)
                raise ValueError(
                    f"{file.url} is {file.said()} (height x width) and its partner {other.url} is {other.said()}: "
                    "each would sit in the centre of its plane by itself, and the files do not say how one lies on "
                    "the other. " + ("Their height and width are exchanged: params.orient on one of the two sets "
                                     f"(one of {', '.join(o for o in ORIENT if o != 'none')}) and the same word "
                                     "in the other array's params.pairs_orient make them one grid; the shapes do "
                                     "not say which of the four it is" if turned else
                                     "No operation of params.orient makes these two sizes one"))
        return file


def _natural(key: Key) -> list[list[tuple[int, int | str]]]:
    """Sort key under which digit runs compare as numbers (ROI 9 before ROI 10), and before any other text."""
    return [[(0, int(t)) if t.isdigit() else (1, t) for t in re.split(r"(\d+)", part) if t] for part in key]


def _some(items: list, limit: int = OFFER_MAX, sep: str = ", ") -> str:
    return sep.join(str(i) for i in items[:limit]) + (f"{sep}... ({len(items)} in all)" if len(items) > limit else "")


def _offer(names: list[str]) -> str:
    """What a zip holds, as file counts by folder and extension: an error's reader chooses a glob from it."""
    counts: dict[str, dict[str, int]] = {}
    for name in names:
        folder, _, base = name.rpartition("/")
        ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
        by_ext = counts.setdefault(folder + "/" if folder else "(top level)", {})
        by_ext[ext] = by_ext.get(ext, 0) + 1
    lines = [f"{folder!r}: " + ", ".join(f"{n} {ext}" for ext, n in sorted(by_ext.items()))
             for folder, by_ext in sorted(counts.items())]
    return f"it holds {len(names)} files: " + _some(lines, sep="; ")


def _keyed(io: IO, zips: dict[str, list[str]], glob: str, rx: re.Pattern | None, orient: str,
           param: str) -> dict[Key, _File]:
    """The files a glob chooses in the zips, by key; no match, a name the key does not fit and two files of one
    key raise."""
    by_key: dict[Key, _File] = {}
    for url, names in zips.items():
        matched = sorted(n for n in names if fnmatchcase(n, glob))
        if not matched:
            raise ValueError(f"no member of {url} matches {param} {glob!r}; {_offer(names)}")
        for name in matched:
            file = _File(io, f"{url}::{name}", orient)
            base = name.rpartition("/")[2]
            if rx is None:
                k: Key = (base.rpartition(".")[0] or base,)
            else:
                m = rx.fullmatch(base)
                if m is None:
                    raise ValueError(f"params.key {rx.pattern!r} does not match the base name {base!r} of "
                                     f"{file.url}; it is matched against the whole base name of every file, "
                                     f"extension included. {param} matches: "
                                     f"{_some([n.rpartition('/')[2] for n in matched], 12)}")
                k = tuple(g or "" for g in m.groups())
            if k in by_key:
                raise ValueError(f"{by_key[k].url} and {file.url} have the same key {k}; "
                                 + ("params.key must tell the files of one array apart" if rx is not None else
                                    "without params.key the key is the base name without its extension"))
            by_key[k] = file
    return by_key


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, key, canvas, pairs = (p.get(k) for k in ("glob", "key", "canvas", "pairs"))
    orient, pairs_orient = p.get("orient", "none"), p.get("pairs_orient")
    words = ", ".join(ORIENT)
    if not src.urls:
        raise ValueError("no urls: each url names a zip that holds the images, and params.glob the images inside it")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if not isinstance(orient, str) or orient not in ORIENT:
        raise ValueError(f"params.orient must be one of {words}, got {orient!r}")
    if pairs is not None and not (isinstance(pairs, list) and pairs and all(
            isinstance(s, str) and s.rpartition("::")[0] and s.rpartition("::")[2] for s in pairs)):
        raise ValueError(f"params.pairs must be a list of '<zip url>::<glob>', the other file sets of the same "
                         f"images (a raw's masks, a mask's raw and the other masks), got {pairs!r}")
    if pairs_orient is None:
        pairs_orient = ["none"] * len(pairs or [])
    if not (isinstance(pairs_orient, list) and len(pairs_orient) == len(pairs or [])
            and all(isinstance(o, str) and o in ORIENT for o in pairs_orient)):
        raise ValueError(f"params.pairs_orient must name the operation of each set of params.pairs, in their order "
                         f"({len(pairs or [])} of {words}: what that set's own array has as params.orient), got "
                         f"{pairs_orient!r}")
    rx = None
    if key is not None:
        if not isinstance(key, str) or not key:
            raise ValueError(f"params.key must be a regular expression with a capture group, got {key!r}")
        try:
            rx = re.compile(key)
        except re.error as e:
            raise ValueError(f"params.key {key!r} is not a regular expression: {e}") from None
        if not rx.groups:
            raise ValueError(f"params.key {key!r} has no capture group; a file's key is what its groups capture")
    if len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls name the same zip twice")
    listed: dict[str, list[str]] = {}

    def members(url: str) -> list[str]:
        if url not in listed:
            listed[url] = [n for n in io.list(url) if not n.endswith("/")]
        return listed[url]

    zips = {url: members(url) for url in src.urls}
    if not isinstance(glob, str) or not glob:
        offer = "; ".join(f"{url}: {_offer(names)}" for url, names in zips.items())
        raise ValueError(f"params.glob must be a member name pattern such as 'images/*.tif', got {glob!r}. {offer}")
    by_key = _keyed(io, zips, glob, rx, orient, "params.glob")
    sets = [_keyed(io, {s.rpartition("::")[0]: members(s.rpartition("::")[0])}, s.rpartition("::")[2], rx, o,
                   f"params.pairs {s!r}") for s, o in zip(pairs or [], pairs_orient)]
    common = set(by_key).intersection(*sets)
    lone = [(what, sorted((k for k in keys if k not in common), key=_natural), keys)
            for what, keys in [("params.glob", by_key), *((f"params.pairs {s!r}", t) for s, t in zip(pairs or [], sets))]]
    if any(missing for _, missing, _ in lone):
        raise ValueError(
            f"the file sets do not hold the same images: {len(common)} keys are in all of them; "
            + "; ".join(f"{what} chooses {len(keys)} files, {len(missing)} of them without a partner in every "
                        f"other set" + (f" ({_some([keys[k].url.rpartition('::')[2] for k in missing], 8)})"
                                        if missing else "")
                        for what, missing, keys in lone)
            + ". Every array of a binding takes the same sets (its own glob and params.pairs), params.key holds "
              "what a file shares with its partners, and the globs choose the files that have partners")
    order = sorted(common, key=_natural)
    files = [by_key[k] for k in order]
    partners = [[t[k] for k in order] for t in sets]
    if canvas is not None:
        size, measured = (canvas[0], canvas[1]), False
    else:       # every file's header: a deflated member is staged whole for it
        sizes = [f.measure() for f in files]
        size, measured = (max(s[0] for s in sizes), max(s[1] for s in sizes)), True
    array = _Canvas(files, partners, size, measured)
    h, w = files[0].measure()
    if h > size[0] or w > size[1]:
        raise ValueError(f"{files[0].url}: the image is {files[0].said()} (height x width), larger than "
                         f"params.canvas {size[0]}x{size[1]}; nothing is cropped, so give a canvas that holds the "
                         "largest image as it is oriented")
    return array
