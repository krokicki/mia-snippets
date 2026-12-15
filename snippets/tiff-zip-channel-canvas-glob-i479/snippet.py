"""TIFF files of differing height and width, one per field of view, chosen by glob: one file per z plane on a
canvas, in one of three forms.

- raw (no `channel`, no `classes`): a file's grey pages are its channels, `zcyx`;
- one channel (`channel`, a 0-based page or a channel name from the file's description): `zyx`, for a mask stack
  whose pages are different annotations;
- class ids (`classes`, a list of [r, g, b]): an RGB class map as `zyx` uint8, each listed colour its 1-based
  place in the list and black 0, matched exactly; any other colour raises.

An array has one shape, so every plane is a canvas (height, width): a file's pixels sit unchanged in the centre of
its plane, at row (height - h) // 2 and column (width - w) // 2, and the rest of the plane is 0.

`open_array` reads the directory of the zip and the first image file directory (IFD) of the FIRST file only, when
`params.canvas` is given: the start of a deflated member is inflated through a range read of the zip, so no member
is fetched. The other files are checked as they are read. Without `canvas` it reads the first IFD of every file
and takes the largest height and width. `read` fetches the one member a plane needs (`io.fetch` of
`<zip>::<member>`, never the zip) and decodes only the strips or tiles that the region meets.
"""
import json
from io import BytesIO
from typing import NamedTuple
from zipfile import ZipFile

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

HEAD = 1 << 16              # bytes from the start of a file that are read for its first IFD
GLOB_CHARS = "*?["
PAGE_AXES = ("YX", "CYX", "QYX", "IYX")     # tifffile's axes of a file whose pages are unnamed (Q, I) or channels
LISTED = 12                 # names or colours an error lists


class _Layout(NamedTuple):
    """What a file holds: `pages` grey planes of height x width, or one RGB picture (`rgb`)."""
    pages: int
    height: int
    width: int
    dtype: str
    rgb: bool
    names: tuple[str, ...] | None       # the channel names the description gives, one per page

    def offer(self) -> str:
        if self.rgb:
            return f"one RGB picture of {self.height}x{self.width} (height x width), {self.dtype}"
        names = ("channels " + ", ".join(f"{i} {n!r}" for i, n in enumerate(self.names)) if self.names
                 else f"channels 0 to {self.pages - 1}, which the file does not name")
        return f"{self.pages} grey pages of {self.height}x{self.width} (height x width), {self.dtype}: {names}"


def _layout(tif: tifffile.TiffFile, name: str, whole: bool) -> _Layout | None:
    """The layout of an opened TIFF. With `whole` false, `tif` is the start of a file only: None when the first IFD
    does not say how many pages there are (the file is then fetched). A file this snippet does not read raises."""
    page = tif.pages[0]
    h, w, samples, photometric = page.imagelength, page.imagewidth, page.samplesperpixel, int(page.photometric)
    dtype = np.dtype(page.dtype).newbyteorder("=")
    meta: dict = {}
    try:        # tifffile's description of the array it saved: {"shape": [...], "axes": ..., and what the writer added}
        found = json.loads(page.description) if page.description[:1] == "{" else None
        meta = found if isinstance(found, dict) else {}
    except ValueError:
        pass
    shape, axes = meta.get("shape"), meta.get("axes")
    if dtype.kind not in "uif" or dtype.itemsize > 8:
        raise ValueError(f"{name}: samples of {dtype} are not read")
    if samples == 3 and photometric == 2 and dtype == np.uint8 and shape in (None, [h, w, 3]):
        if whole and len(tif.pages) != 1:
            raise ValueError(f"{name}: {len(tif.pages)} RGB pages; this snippet reads one RGB picture per file")
        return _Layout(1, h, w, dtype.name, True, None) if whole or shape else None
    if samples != 1 or photometric != 1:
        raise ValueError(f"{name}: a page of {samples} samples per pixel, {dtype}, photometric "
                         f"{page.photometric!r}; this snippet reads grey pages (MINISBLACK, no palette) and RGB "
                         "pictures of 8 bits a sample")
    if isinstance(axes, str) and axes not in PAGE_AXES:
        raise ValueError(f"{name}: its description gives the axes {axes!r}; this snippet reads the pages of a file "
                         f"as channels, in files whose axes are one of {', '.join(PAGE_AXES)}")
    if shape == [h, w] or (isinstance(shape, list) and len(shape) == 3 and shape[1:] == [h, w]
                           and type(shape[0]) is int and shape[0] > 0):
        pages = 1 if len(shape) == 2 else shape[0]
        if whole and len(tif.pages) != pages:
            raise ValueError(f"{name}: its description states {pages} pages, but it has {len(tif.pages)}")
    elif not whole:
        return None
    else:
        series = tif.series[0]
        if len(tif.series) != 1 or series.axes not in PAGE_AXES:
            raise ValueError(f"{name}: tifffile reads {len(tif.series)} series, the first with axes "
                             f"{series.axes!r} {tuple(series.shape)}; this snippet reads the pages of a file as "
                             f"channels, in files of one series whose axes are one of {', '.join(PAGE_AXES)}")
        pages = len(tif.pages)
    channels = meta.get("channels")
    names = None
    if isinstance(channels, list) and len(channels) == pages:
        got = [c.get("name") if isinstance(c, dict) else c for c in channels]
        if all(isinstance(n, str) and n for n in got) and len(set(got)) == pages:
            names = tuple(got)
    return _Layout(pages, h, w, dtype.name, False, names)


def _box(page: tifffile.TiffPage, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """Rows y0:y1 and columns x0:x1 of a page as (rows, columns, samples): only the strips or tiles that meet the
    box are read and decoded."""
    out = np.zeros((y1 - y0, x1 - x0, page.samplesperpixel), np.dtype(page.dtype).newbyteorder("="))
    fh = page.parent.filehandle
    for i, (offset, count) in enumerate(zip(page.dataoffsets, page.databytecounts)):
        _, (s, _, y, x, _), (_, h, w, _) = page.decode(None, i)     # where segment i lies; nothing is decoded
        ya, yb, xa, xb = max(y, y0), min(y + h, y1), max(x, x0), min(x + w, x1)
        if ya >= yb or xa >= xb or not count:
            continue
        fh.seek(offset)
        seg = page.decode(fh.read(count), i)[0]                     # (1, rows, columns, samples of this segment)
        out[ya - y0:yb - y0, xa - x0:xb - x0, s:s + seg.shape[3]] = seg[0, ya - y:yb - y, xa - x:xb - x]
    return out


def _codes(rgb: np.ndarray) -> np.ndarray:
    """An (..., 3) uint8 array's colours as one number each."""
    return (rgb[..., 0].astype(np.uint32) << 16) | (rgb[..., 1].astype(np.uint32) << 8) | rgb[..., 2]


def _colours(codes: np.ndarray) -> str:
    """The colours of an array of codes with their pixel counts, the most frequent first, for an error."""
    values, counts = np.unique(codes, return_counts=True)
    order = np.argsort(-counts)
    shown = [f"[{v >> 16}, {(v >> 8) & 255}, {v & 255}] ({n} pixels)"
             for v, n in zip(values[order][:LISTED].tolist(), counts[order][:LISTED].tolist())]
    return ", ".join(shown) + (f", ... ({len(values)} colours)" if len(values) > LISTED else "")


class _Canvas:
    access = "plane"            # a region of a plane costs fetching its file, a deflated zip member, whole
    voxel_size_nm = None        # no pixel size is read: the example's files state a resolution of 1/1, no unit

    def __init__(self, io: IO, urls: list[str], channel: int | str | None, classes: list[tuple[int, ...]] | None):
        self._io, self._urls, self._channel = io, urls, channel
        self._classes = None if classes is None else [(r << 16) | (g << 8) | b for r, g, b in classes]
        self._zips: dict[str, ZipFile] = {}
        self._layouts: dict[int, _Layout] = {}              # the layout of each file read so far
        self._last: tuple[int, tifffile.TiffFile] | None = None
        self._canvas: tuple[int, int] | None = None         # set once it is known; files are checked from then on
        self._first = self._measure(0)
        self._check_params()
        self.axes = "zyx" if channel is not None or classes is not None else "zcyx"
        self.dtype = np.dtype(np.uint8 if classes is not None else self._first.dtype)
        self.shape: tuple[int, ...] = ()

    def set_canvas(self, canvas: tuple[int, int] | None) -> None:
        """The canvas the binding gives, or, without one, the largest height and width among the files, each
        file's first IFD being read for it."""
        measured = canvas is None
        if canvas is None:
            sizes = [self._measure(k)[1:3] for k in range(len(self._urls))]
            canvas = (max(h for h, _ in sizes), max(w for _, w in sizes))
        self._canvas = canvas
        for k in range(len(self._urls) if measured else 1):
            self._check(k, self._layouts[k])
        channels = () if self.axes == "zyx" else (self._first.pages,)
        self.shape = (len(self._urls), *channels, *canvas)

    # -- headers

    def _head(self, url: str) -> bytes | None:
        """The first HEAD bytes of the file at url without fetching it, or None where that cannot be done."""
        try:
            with self._io.open(url) as fh:      # a plain file, a stored member, or a member in the raw cache
                return fh.read(HEAD)
        except NeedsFetch:
            pass
        at = url.find("::", url.find("/", url.find("://") + 3))
        if at < 0:
            return None                         # a server without Range
        zip_url, member = url[:at], url[at + 2:]
        try:    # a deflated member: its start is inflated from a range read of the zip
            if zip_url not in self._zips:
                self._zips[zip_url] = ZipFile(self._io.open(zip_url))
            with self._zips[zip_url].open(member) as fh:
                return fh.read(HEAD)
        except NeedsFetch:
            return None

    def _measure(self, k: int) -> _Layout:
        """File k's layout from its first IFD; from the whole file where the IFD is not at its start or does not
        say how many pages there are (a TIFF without tifffile's shape description)."""
        if k not in self._layouts:
            head, layout = self._head(self._urls[k]), None
            if head:
                try:
                    with tifffile.TiffFile(BytesIO(head)) as tif:
                        layout = _layout(tif, self._urls[k], False)
                except tifffile.TiffFileError:      # no TIFF by its first bytes: the whole file's error says so
                    layout = None
                except ValueError:                  # a TIFF that this snippet does not read
                    raise
                except Exception:                   # cut short inside its first IFD
                    layout = None
            if layout is None:
                return self._file(k)[1]
            self._layouts[k] = layout
        return self._layouts[k]

    def _file(self, k: int) -> tuple[tifffile.TiffFile, _Layout]:
        """File k fetched and opened; the last one stays open, so the channels and patches of a file cost one
        fetch."""
        if self._last is None or self._last[0] != k:
            if self._last is not None:
                self._last[1].close()
                self._last = None
            url = self._urls[k]
            try:
                tif = tifffile.TiffFile(self._io.fetch(url))
            except tifffile.TiffFileError as e:
                raise ValueError(f"{url} is not a TIFF file ({e}); give urls that match the TIFF files only "
                                 "(macOS sidecars such as __MACOSX/._x.tiff match a bare '*.tiff')") from None
            try:
                layout = _layout(tif, url, True)
                if layout != self._layouts.setdefault(k, layout):
                    raise ValueError(f"{url}: read whole it is {layout.offer()}, but its first IFD stated "
                                     f"{self._layouts[k].offer()}")
                if self._canvas is not None:
                    self._check(k, layout)
            except BaseException:
                tif.close()
                raise
            self._last = (k, tif)
        return self._last[1], self._layouts[k]

    # -- checks

    def _check_params(self) -> None:
        """`channel` and `classes` against the first file; what does not fit raises with what the file offers."""
        first, url, channel = self._first, self._urls[0], self._channel
        if first.rgb and self._classes is None:
            codes = _codes(_box(self._file(0)[0].pages[0], 0, first.height, 0, first.width))
            raise ValueError(f"{url} is {first.offer()}, a colour-coded class map: give params.classes, the "
                             "colours [r, g, b] of the classes in the order of their ids 1, 2, ... (black "
                             f"[0, 0, 0] is 0). This first file has the colours {_colours(codes)}; another file "
                             "may have others, and a colour that is not listed raises when it is read")
        if not first.rgb and self._classes is not None:
            raise ValueError(f"params.classes is for RGB class maps, but {url} is {first.offer()}; give "
                             "params.channel for one of them as a label, or neither param for all as channels")
        if channel is None or self._classes is not None:
            return
        if isinstance(channel, int) and not 0 <= channel < first.pages:
            raise ValueError(f"params.channel {channel} is not a page of {url}, which is {first.offer()}")
        if isinstance(channel, str) and channel not in (first.names or ()):
            raise ValueError(f"params.channel {channel!r} is not a channel name of {url}, which is {first.offer()}; "
                             "give one of these names, or a 0-based page number")

    def _check(self, k: int, layout: _Layout) -> None:
        """File k against the canvas and the first file: an array has one canvas, dtype and set of channels."""
        url, first = self._urls[k], self._first
        H, W = self._canvas or (layout.height, layout.width)
        if layout.height > H or layout.width > W:
            raise ValueError(f"{url}: the image is {layout.height}x{layout.width} (height x width), larger than "
                             f"params.canvas {H}x{W}; nothing is cropped, so give a canvas that holds the largest "
                             "file, or leave params.canvas out once and the snippet measures every file itself "
                             "(the shape that `harness smoke` then reports ends with it)")
        if (layout.rgb, layout.pages, layout.dtype) != (first.rgb, first.pages, first.dtype):
            raise ValueError(f"the files of one array must be of one kind, but {url} is {layout.offer()} and "
                             f"{self._urls[0]} is {first.offer()}; give urls that match the files of one kind")
        if isinstance(self._channel, str):
            if self._channel not in (layout.names or ()):
                raise ValueError(f"params.channel {self._channel!r} is not a channel name of {url}, which is "
                                 f"{layout.offer()}")
        elif not layout.rgb and layout.names != first.names:
            raise ValueError(f"the channels of {url} are not those of {self._urls[0]}: {layout.offer()} against "
                             f"{first.offer()}. A page number means one thing only where every file names its pages "
                             "alike: give params.channel as a name (a label), or urls that match the files of one "
                             "set of channels")

    # -- pixels

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        H, W = self.shape[-2:]
        full = {"z": len(self._urls), "c": self._first.pages, "y": H, "x": W}
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = {a: np.arange(full[a])[region.get(a, slice(None))] if a in self.axes else np.arange(1) for a in "zcyx"}
        zs, cs, rows, cols = (np.atleast_1d(asked[a]) for a in "zcyx")
        out = np.zeros((len(zs), len(cs), len(rows), len(cols)), self.dtype)
        for i, k in enumerate(zs.tolist() if out.size else []):
            if k not in self._layouts:      # its first IFD, one range read: a region on the fill fetches no file
                self._check(k, self._measure(k))
            layout = self._layouts[k]
            top, left = (H - layout.height) // 2, (W - layout.width) // 2
            on_y = (rows >= top) & (rows < top + layout.height)
            on_x = (cols >= left) & (cols < left + layout.width)
            if not (on_y.any() and on_x.any()):         # a region on the fill reads no file
                continue
            ys, xs = rows[on_y] - top, cols[on_x] - left
            y0, y1, x0, x1 = int(ys.min()), int(ys.max()) + 1, int(xs.min()), int(xs.max()) + 1
            tif = self._file(k)[0]
            at = (np.flatnonzero(on_y)[:, None], np.flatnonzero(on_x))     # where the file's part of the region lies
            if self._classes is not None:
                out[(i, 0, *at)] = self._ids(_box(tif.pages[0], y0, y1, x0, x1), k)[np.ix_(ys - y0, xs - x0)]
                continue
            if self._channel is None:
                pages = cs.tolist()
            else:
                pages = [layout.names.index(self._channel) if isinstance(self._channel, str) else self._channel]
            for j, page in enumerate(pages):
                out[(i, j, *at)] = _box(tif.pages[page], y0, y1, x0, x1)[..., 0][np.ix_(ys - y0, xs - x0)]
        return out[tuple(0 if np.ndim(asked[a]) == 0 or a not in self.axes else slice(None) for a in "zcyx")]

    def _ids(self, rgb: np.ndarray, k: int) -> np.ndarray:
        """Class ids of an RGB box: a listed colour's 1-based place, black 0; any other colour raises."""
        codes = _codes(rgb)
        ids = np.zeros(codes.shape, np.uint8)
        for n, code in enumerate(self._classes or [], 1):
            ids[codes == code] = n
        other = codes[(ids == 0) & (codes != 0)]
        if other.size:
            raise ValueError(f"{self._urls[k]} has colours that params.classes does not list: {_colours(other)}. "
                             "Colours are matched exactly and nothing is rounded to the nearest: list every colour "
                             "of the class maps, in the order of the ids")
        return ids


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _files(urls: list[str], io: IO, what: str) -> list[str]:
    """The files that urls stand for; a url that names or matches no file raises."""
    files: list[str] = []
    for url in urls:
        at = url.find("::", url.find("/", url.find("://") + 3))
        if at >= 0 and not url[:at].endswith("/") and not any(ch in url[at:] for ch in GLOB_CHARS):
            if url[at + 2:] not in io.list(url[:at]):
                raise ValueError(f"{what}: {url[:at]} has no member {url[at + 2:]!r}")
            files.append(url)
        else:
            try:
                files += io.expand(url)
            except ValueError as e:     # a glob that matches nothing
                raise ValueError(f"{what}: {e}") from None
    if len(set(files)) != len(files):
        raise ValueError(f"{what}: the urls name a file twice")
    return files


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    canvas, channel, classes = p.get("canvas"), p.get("channel"), p.get("classes")
    suffix, pairs_suffix = p.get("suffix"), p.get("pairs_suffix")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2
                                   and all(_whole(v) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if channel is not None and not ((_whole(channel) and channel >= 0) or (isinstance(channel, str) and channel)):
        raise ValueError(f"params.channel must be a 0-based page number or a channel name, got {channel!r}")
    if classes is not None:
        if channel is not None:
            raise ValueError("params.channel (one grey page as a label) and params.classes (an RGB class map as "
                             "ids) are two forms; give one")
        ok = isinstance(classes, list) and 0 < len(classes) < 256 and all(
            isinstance(c, list) and len(c) == 3 and all(_whole(v) and 0 <= v <= 255 for v in c) for c in classes)
        if not ok or len({tuple(c) for c in classes}) != len(classes) or [0, 0, 0] in classes:
            raise ValueError("params.classes must be a list of distinct colours [r, g, b] (0 to 255), in the order "
                             f"of the ids 1, 2, ...; black [0, 0, 0] is the background 0 and is not listed; got "
                             f"{classes!r}")
    for key, value in (("suffix", suffix), ("pairs_suffix", pairs_suffix)):
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"params.{key} must be the end of the file names, such as '_raw.tiff', got {value!r}")
    if pairs_suffix is not None and suffix is None:
        raise ValueError("params.pairs_suffix needs params.suffix: the files' own ending, which it stands in for")
    if not src.urls:
        raise ValueError("no urls: each url is a file or a glob, e.g. '<zip url>::images/*/*_raw.tiff'")

    files = _files(list(src.urls), io, "urls")
    if suffix is not None:
        for url in [*src.urls, *files]:
            if not url.endswith(suffix):
                raise ValueError(f"params.suffix {suffix!r} is not the end of {url}; it is what follows an image's "
                                 "name in every url and file, e.g. '_raw.tiff' for '<zip url>::images/*/*_raw.tiff'")
        files.sort(key=lambda url: url[:-len(suffix)])      # by image name, so a raw and its labels agree
    if pairs_suffix is not None:
        partners = [url[:-len(suffix)] + pairs_suffix for url in src.urls]
        have = set(_files(partners, io, f"params.pairs_suffix {pairs_suffix!r}"))
        want = {url[:-len(suffix)] + pairs_suffix for url in files}
        if have != want:
            lone = sorted(u[:-len(pairs_suffix)] + suffix for u in want - have)
            raise ValueError(
                f"the {len(files)} files do not pair with the {len(have)} files that {', '.join(partners)} "
                f"stand for (params.pairs_suffix {pairs_suffix!r} in place of params.suffix {suffix!r}): "
                f"{len(lone)} have no partner" + (f" (e.g. {lone[0]})" if lone else "")
                + f", and {len(have - want)} partners have no file here"
                + (f" (e.g. {sorted(have - want)[0]})" if have - want else "")
                + ". The planes of the two arrays would not be the same images; give urls that match paired files")

    array = _Canvas(io, files, channel, None if classes is None else [tuple(c) for c in classes])
    array.set_canvas(None if canvas is None else (canvas[0], canvas[1]))
    return array
