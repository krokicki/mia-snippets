"""Grey TIFF files that hold ONE plane each, chosen by glob (or listed one by one), one file per z plane, as zyx.

A file is one page of one sample per pixel. Its series may be plain `YX`, or carry axes of length 1 before YX: a
tifffile 'shaped' file written from an array of shape (1, Y, X) describes itself as `ZYX (1, Y, X)`, and that
size-1 axis is dropped, since the file holds one page and so one plane. A file with more than one plane (several
pages, or one page that stands for several planes) raises.

`suffix` and `pairs_suffix` pair a raw and its labels by name where both lie in one folder (`<stem>.tif` and
`<stem>_mask.tif`): open then checks that the two sets hold the same stems and orders the planes by stem, so
plane k of the label is the mask of plane k of the raw. A file without a partner raises with its name; `skip`
leaves it out, and `count` pins the number of planes.

`open_array` lists the files and reads the first file's header. `read` reads, of each file it needs, the header
and the rows of the region: by range where the pixels are stored raw in one run, else the strips or tiles that
the region meets. A whole plane is the whole file, and is asked for in one piece.
"""
from typing import NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

GLOB_CHARS = "*?["
LISTED = 12                 # file names an error lists
RUN = 8 << 20               # a file wanted whole is read through in requests of this size (the transport's piece)


class _Layout(NamedTuple):
    """What the one page of a file holds."""
    height: int
    width: int
    dtype: np.dtype                 # native byte order
    offset: int | None              # where the pixels start when they are stored raw in one run, rows in order

    def offer(self) -> str:
        return f"{self.dtype.name} {self.height}x{self.width} (height x width)"


def _name(url: str) -> str:
    """The file name of a plain or member url: what follows its last `/` (or the `::` of a top-level member)."""
    return url.rsplit("/", 1)[-1].rsplit("::", 1)[-1]


def _listed(urls: list[str]) -> str:
    names = [_name(u) for u in urls[:LISTED]]
    return ", ".join(names) + (f", ... ({len(urls)} in all)" if len(urls) > LISTED else "")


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


def _layout(tif: tifffile.TiffFile, url: str) -> _Layout:
    """The layout of a file that holds one grey plane; any other file raises with what tifffile reads in it."""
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
            f"{page.axes!r} {tuple(page.shape)}. This snippet reads a file that holds ONE grey plane: one page of "
            "one sample per pixel, whose series is YX or has only axes of length 1 before YX (ZYX (1, Y, X)). A "
            "stack of several planes or channels is one array per file, and a colour image needs a c axis: bind "
            "those with a snippet that reads stacks or RGB")
    dtype = np.dtype(page.dtype).newbyteorder("=")
    if int(page.photometric) != 1 or dtype.kind not in "uif":
        raise ValueError(f"{url}: one page of {page.dtype}, photometric {page.photometric!r}; this snippet reads "
                         "grey planes of whole or real numbers whose 0 is black (MINISBLACK), as stored: a "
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


class _Planes:
    axes = "zyx"                # also for one file
    # one file per z plane. The harness reads a plane of this access whole when it is small enough to hold, which
    # is one file in one piece, and searches a whole label plane for an annotation to place a crop on; a larger
    # plane it reads by region, which `read` serves from the rows of the region
    access = "plane"
    voxel_size_nm = None        # such files state no pixel size (tifffile writes a resolution of 1/1, no unit)

    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        self._last: tuple[int, tifffile.TiffFile, _Layout] | None = None    # the last file read, kept open
        self._first: _Layout | None = None
        first = self._file(0, False)[1]
        self._first = first
        self.shape = (len(urls), first.height, first.width)
        self.dtype = first.dtype

    def __del__(self) -> None:          # the harness never closes arrays; the last file's handle goes with it
        last = getattr(self, "_last", None)
        if last is not None:
            last[1].close()

    def _file(self, k: int, whole: bool) -> tuple[tifffile.TiffFile, _Layout]:
        """File k opened and checked against the first file; it stays open until another file is read. With
        `whole`, a file that is not open yet is read through first: its one plane is wanted, which is the file, so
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
            raise ValueError(f"{url} is not a TIFF file ({e}); give urls that match the TIFF files only, or name "
                             "it in params.skip") from None
        try:
            layout = _layout(tif, url)
            first = self._first
            if first is not None and (layout.height, layout.width, layout.dtype) != first[:3]:
                raise ValueError(f"{url} is {layout.offer()} and the first file {self._urls[0]} is "
                                 f"{first.offer()}: the files of one array must agree, since an array has one "
                                 "shape and dtype. Give urls that match the files of one size, one array per size")
        except BaseException:
            tif.close()
            raise
        self._last = (k, tif, layout)
        return tif, layout

    def _rows(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0:y1 and columns x0:x1 of file k."""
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
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        zs, rows, cols = (np.atleast_1d(a) for a in asked)
        out = np.empty((len(zs), len(rows), len(cols)), self.dtype)
        if out.size:
            y0, y1, x0, x1 = int(rows.min()), int(rows.max()) + 1, int(cols.min()), int(cols.max()) + 1
            for i, k in enumerate(zs.tolist()):
                out[i] = self._rows(k, y0, y1, x0, x1)[np.ix_(rows - y0, cols - x0)]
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


def _files(urls: list[str], io: IO, suffix: str | None, pairs_suffix: str | None, skip: list[str],
           count: int | None) -> list[str]:
    """The array's files in plane order: what the urls stand for, minus `skip`; with `suffix` ordered by the name
    without it, and with `pairs_suffix` checked to pair, stem by stem, with the files of the other suffix."""
    own = _expand(urls, io, "urls")
    partner: list[str] = []
    if suffix is not None:
        for url in [*urls, *own]:
            if not url.endswith(suffix):
                raise ValueError(f"params.suffix {suffix!r} is not the end of {url}; it is what follows an image's "
                                 "name in every url and file, e.g. '_mask.tif' for '<dir url>/::*_mask.tif'")
    if suffix is not None and pairs_suffix is not None:
        if len(pairs_suffix) > len(suffix) and pairs_suffix.endswith(suffix):
            other = [u for u in own if u.endswith(pairs_suffix)]
            if other:
                raise ValueError(
                    f"the urls match {len(other)} files that end with params.pairs_suffix {pairs_suffix!r} "
                    f"({_listed(other)}): they are files of the array this one pairs with. Give urls that do not "
                    f"match them (a glob such as '*[0-9]{suffix}' where the names end in a digit)")
        partner_urls = [url[:-len(suffix)] + pairs_suffix for url in urls]
        partner = _expand(partner_urls, io, f"params.pairs_suffix {pairs_suffix!r}")
        if len(suffix) > len(pairs_suffix) and suffix.endswith(pairs_suffix):
            # '<glob>.tif' matches '<stem>_mask.tif' too: a file of this array's own kind is not a partner
            partner = [u for u in partner if not u.endswith(suffix)]
    for s in skip:
        hits = [sum(_name(u) == s for u in side) for side in (own, partner)]
        if max(hits) > 1:
            raise ValueError(f"params.skip {s!r} is the name of several files; bind one folder per array, so "
                             "that a name is one file")
        if not any(hits):
            raise ValueError(f"params.skip {s!r} is not the name of a file of this array"
                             + (" or of the files it pairs with" if pairs_suffix is not None else "")
                             + f"; the urls stand for {len(own)} files: {_listed(own)}")
    kept = [u for u in own if _name(u) not in skip]
    if suffix is not None:
        kept.sort(key=lambda url: url[:-len(suffix)])       # by image name, so a raw and its labels agree
    if suffix is not None and pairs_suffix is not None:
        have = {u[:-len(pairs_suffix)]: u for u in partner if _name(u) not in skip}
        want = {u[:-len(suffix)]: u for u in kept}
        lone = [want[s] for s in sorted(want.keys() - have.keys())]
        missing = [have[s] for s in sorted(have.keys() - want.keys())]
        if lone or missing:
            raise ValueError(
                f"the {len(want)} files of this array do not pair by name with the {len(have)} files of the "
                f"other kind (<name>{suffix} with <name>{pairs_suffix}, after params.skip)"
                + (f"; {len(lone)} here have no partner: {_listed(lone)}" if lone else "")
                + (f"; {len(missing)} partners have no file here: {_listed(missing)}" if missing else "")
                + ". Plane k of the two arrays would not be the same image. Name the files to leave out in "
                  "params.skip, the same list on this array and on the one it pairs with, or give urls that "
                  "match paired files only")
    if not kept:
        raise ValueError("no file is left after params.skip")
    if count is not None and len(kept) != count:
        raise ValueError(f"the urls stand for {len(kept)} files after params.skip, not params.count {count}: the "
                         "listing changed, or the binding is wrong")
    return kept


def _strings(value: object, what: str) -> list[str]:
    if not (isinstance(value, list) and all(isinstance(v, str) and v for v in value)
            and len(set(value)) == len(value)):
        raise ValueError(f"params.{what} must be a list of different file names, got {value!r}")
    return list(value)


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    suffix, pairs_suffix, count = p.get("suffix"), p.get("pairs_suffix"), p.get("count")
    for key, value in (("suffix", suffix), ("pairs_suffix", pairs_suffix)):
        if value is not None and (not isinstance(value, str) or not value or "/" in value
                                  or any(ch in value for ch in GLOB_CHARS)):
            raise ValueError(f"params.{key} must be the end of the file names, such as '_mask.tif', without '/' "
                             f"or glob characters, got {value!r}")
    if pairs_suffix is not None and suffix is None:
        raise ValueError("params.pairs_suffix needs params.suffix: the files' own ending, which it stands in for")
    if pairs_suffix is not None and pairs_suffix == suffix:
        raise ValueError(f"params.pairs_suffix {pairs_suffix!r} is params.suffix: it is the ending of the OTHER "
                         "array's files, e.g. '.tif' on an array of '_mask.tif' files")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    skip = _strings(p["skip"], "skip") if p.get("skip") is not None else []
    if not src.urls:
        raise ValueError("no urls: each url is a file or a glob, e.g. '<dir url>/::*_mask.tif'")
    return _Planes(io, _files(list(src.urls), io, suffix, pairs_suffix, skip, count))
