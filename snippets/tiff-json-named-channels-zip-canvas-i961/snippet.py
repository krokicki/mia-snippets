"""TIFF frames of differing height, width and channel layout, one per field of view, chosen by glob, each with a
JSON file beside it that names its channels: one file per z plane on a canvas, the channels chosen by name.

- raw (`channels`, a list of names): `zcyx`. A frame's planes are the pages of a grey multi-page TIFF or the
  samples of one page (tifffile stores 3 or 4 channels so, as planar "RGB"); `<name>.json` names them in file order
  (`"channels": [...]`), and channel j of the array is each file's own plane of the j-th name, wherever it lies.
- one grey image per file (no `channels`): `zyx`, no JSON is read. This is the form of the masks
  (`<name>_labelled.tif`).

An array has one shape, so every plane is a canvas (height, width): a file's pixels sit unchanged at the top left
of its plane, so a pixel's row and column are the file's own, and the rest of the plane is 0.

`open_array` reads the zip's directory, the first image file directory (IFD) of the FIRST file and, in the raw form,
its JSON, when `params.canvas` is given; every other file is checked when it is read. Without `canvas` it reads the
first IFD (and the JSON) of every file, checks them all, and takes the largest height and width. `read` fetches the
one member a plane needs (`io.fetch` of `<zip>::<member>`, never the zip) and decodes only the strips or tiles of
the planes and the region asked for.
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
SMALL = 1 << 18             # a member deflated to no more than this is fetched whole for its IFD: one exact request
GLOB_CHARS = "*?["
LISTED = 12                 # names an error lists


class _Layout(NamedTuple):
    """What a file holds: `planes` grey images of height x width, as pages or as the samples of one page."""
    planes: int | None      # None: pages, whose number the first IFD does not state
    samples: bool           # the planes are the samples of one page
    height: int
    width: int
    dtype: str

    def offer(self) -> str:
        what = ("grey pages, how many its first IFD does not say" if self.planes is None
                else f"{self.planes} samples of one page" if self.samples
                else f"{self.planes} grey page{'s' if self.planes != 1 else ''}")
        return f"{what} of {self.height}x{self.width} (height x width), {self.dtype}"


class _Sidecar(NamedTuple):
    """What a frame's JSON says."""
    url: str
    names: tuple[str, ...]              # its channels, in file order
    calibration: float | None           # spatial_calibration, micrometres a pixel

    def offer(self) -> str:
        shown = ", ".join(f"{i} {n!r}" for i, n in enumerate(self.names[:LISTED]))
        return f"the channels {shown}{', ...' if len(self.names) > LISTED else ''}"


def _split(url: str) -> tuple[str, str | None]:
    """A url as (zip url, member), or (url, None) for a plain file."""
    at = url.find("::", url.find("/", url.find("://") + 3))
    return (url, None) if at < 0 else (url[:at], url[at + 2:])


def _layout(tif: tifffile.TiffFile, name: str, whole: bool) -> _Layout:
    """The layout of an opened TIFF; with `whole` false, `tif` is the start of a file only. A file this snippet
    does not read raises, saying what it is."""
    page = tif.pages[0]
    h, w, samples, photometric = page.imagelength, page.imagewidth, page.samplesperpixel, int(page.photometric)
    dtype = np.dtype(page.dtype).newbyteorder("=")
    if dtype.kind not in "uif" or dtype.itemsize > 8:
        raise ValueError(f"{name}: samples of {dtype} are not read")
    if photometric not in (1, 2) or (samples == 1 and photometric != 1):
        raise ValueError(f"{name}: a page of {samples} samples per pixel, photometric {page.photometric!r}; this "
                         "snippet reads grey pages (MINISBLACK, no palette) and the samples of one page as planes")
    if samples > 1:
        if whole and len(tif.pages) != 1:
            raise ValueError(f"{name}: {len(tif.pages)} pages of {samples} samples each; this snippet reads the "
                             "pages of a grey file, or the samples of a file of one page, as its planes")
        return _Layout(samples, True, h, w, dtype.name)
    if whole:
        for i in range(1, len(tif.pages)):
            p = tif.pages[i]
            p = p if isinstance(p, tifffile.TiffPage) else p.aspage()
            got = (p.imagelength, p.imagewidth, p.samplesperpixel, int(p.photometric), np.dtype(p.dtype).name)
            if got != (h, w, 1, 1, np.dtype(page.dtype).name):
                raise ValueError(f"{name}: page {i} is not a grey page of the first page's size and type "
                                 f"({h}x{w}, {dtype}); this snippet reads pages that are the planes of one image")
        return _Layout(len(tif.pages), False, h, w, dtype.name)
    pages = None
    text = page.description or ""
    if text[:1] == "{":         # tifffile's description of the array it saved: {"shape": [pages, height, width]}
        try:
            shape = json.loads(text).get("shape")
        except (ValueError, AttributeError):
            shape = None
        if shape == [h, w]:
            pages = 1
        elif isinstance(shape, list) and len(shape) == 3 and shape[1:] == [h, w] and type(shape[0]) is int:
            pages = shape[0]
    elif text.startswith("ImageJ="):    # ImageJ's: images=N, left out for one image
        found = [line[7:] for line in text.splitlines() if line.startswith("images=")]
        pages = int(found[0]) if found and found[0].isdigit() else 1 if not found else None
    return _Layout(pages if pages and pages > 0 else None, False, h, w, dtype.name)


def _box(page: tifffile.TiffPage, y0: int, y1: int, x0: int, x1: int, wanted: set[int]) -> np.ndarray:
    """Rows y0:y1 and columns x0:x1 of a page as (rows, columns, samples): only the strips or tiles that meet the
    box are read and decoded, and of samples stored apart (planar) only those in `wanted`."""
    out = np.zeros((y1 - y0, x1 - x0, page.samplesperpixel), np.dtype(page.dtype).newbyteorder("="))
    fh, apart = page.parent.filehandle, int(page.planarconfig) == 2
    for i, (offset, count) in enumerate(zip(page.dataoffsets, page.databytecounts)):
        _, (s, _, y, x, _), (_, h, w, _) = page.decode(None, i)     # where segment i lies; nothing is decoded
        ya, yb, xa, xb = max(y, y0), min(y + h, y1), max(x, x0), min(x + w, x1)
        if ya >= yb or xa >= xb or not count or (apart and s not in wanted):
            continue
        fh.seek(offset)
        seg = page.decode(fh.read(count), i)[0]                     # (1, rows, columns, samples of this segment)
        out[ya - y0:yb - y0, xa - x0:xb - x0, s:s + seg.shape[3]] = seg[0, ya - y:yb - y, xa - x:xb - x]
    return out


class _Canvas:
    access = "plane"            # a region of a plane costs fetching its file, a deflated zip member, whole

    def __init__(self, io: IO, urls: list[str], sidecars: list[str] | None, channels: list[str] | None,
                 dtype: str | None):
        self._io, self._urls, self._json_urls, self._channels = io, urls, sidecars, channels
        self._zips: dict[str, ZipFile] = {}
        self._layouts: dict[int, _Layout] = {}              # the layout of each file seen so far
        self._sidecars: dict[int, _Sidecar] = {}            # the JSON of each file seen so far (raw form)
        self._whole: set[int] = set()                       # the files checked from the whole file
        self._last: tuple[int, tifffile.TiffFile] | None = None
        self._canvas: tuple[int, int] | None = None
        self.shape: tuple[int, ...] = ()                    # set by set_canvas; files are checked from then on
        self.axes = "zyx" if channels is None else "zcyx"
        first = self._measure(0)
        self.dtype = np.dtype(dtype or first.dtype)
        self._first = self._sidecar(0) if channels is not None else None
        calibration = self._first.calibration if self._first else None
        # the JSON's spatial_calibration is micrometres a pixel, the same along y and x
        nm = None if calibration is None else round(calibration * 1000.0, 6)
        self.voxel_size_nm = None if nm is None else {"y": nm, "x": nm}

    def set_canvas(self, canvas: tuple[int, int] | None) -> None:
        """The canvas the binding gives, or, without one, the largest height and width among the files, each
        file's first IFD (and JSON) being read and checked for it."""
        measured = canvas is None
        if canvas is None:
            sizes = [self._measure(k)[2:4] for k in range(len(self._urls))]
            canvas = (max(h for h, _ in sizes), max(w for _, w in sizes))
        self._canvas = canvas
        for k in range(len(self._urls) if measured else 1):
            self._check(k)
        channels = () if self._channels is None else (len(self._channels),)
        self.shape = (len(self._urls), *channels, *canvas)

    # -- headers and JSON

    def _start(self, url: str) -> bytes | None:
        """The first HEAD bytes of the file at url without fetching it; None where fetching it whole is the one
        way, or the cheaper (a small member is one exact request, and a read needs it whole anyway)."""
        try:
            with self._io.open(url) as fh:      # a plain file, a stored member, or a member in the raw cache
                return fh.read(HEAD)
        except NeedsFetch:
            pass
        zip_url, member = _split(url)
        if member is None:
            return None                         # a server without Range
        try:    # a deflated member: its start is inflated from a range read of the zip
            if zip_url not in self._zips:
                self._zips[zip_url] = ZipFile(self._io.open(zip_url))
            if self._zips[zip_url].getinfo(member).compress_size <= SMALL:
                return None
            with self._zips[zip_url].open(member) as fh:
                return fh.read(HEAD)
        except NeedsFetch:
            return None

    def _measure(self, k: int) -> _Layout:
        """File k's layout from its first IFD; from the whole file where that is the way to it (`_start`)."""
        if k not in self._layouts:
            head, layout = self._start(self._urls[k]), None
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
                self._file(k)
            else:
                self._layouts[k] = layout
        return self._layouts[k]

    def _sidecar(self, k: int) -> _Sidecar:
        """What file k's JSON says: its channel names in file order and its pixel size."""
        if k not in self._sidecars:
            url, at = self._urls[k], self._json_urls[k]
            zip_url, member = _split(at)
            if member is not None and member not in self._io.list(zip_url):
                raise ValueError(f"{url} has no {member!r} beside it, the JSON that names its channels; "
                                 "params.channels is for frames that have one. Without params.channels a file is "
                                 "read as one grey image (a mask)")
            try:
                found = json.loads(self._io.fetch(at).read_text(encoding="utf-8"))
            except ValueError as e:
                raise ValueError(f"{at} is not JSON ({e})") from None
            names = found.get("channels") if isinstance(found, dict) else None
            if not (isinstance(names, list) and names and all(isinstance(n, str) and n for n in names)):
                raise ValueError(f"{at} does not name the channels of {url}: this snippet reads "
                                 '{"channels": [<a name for each plane, in file order>], ...}, and found '
                                 f"{str(found)[:200]}")
            size = found.get("spatial_calibration")
            ok = isinstance(size, (int, float)) and not isinstance(size, bool) and size > 0
            self._sidecars[k] = _Sidecar(at, tuple(names), float(size) if ok else None)
        return self._sidecars[k]

    def _file(self, k: int) -> tifffile.TiffFile:
        """File k fetched, opened and checked; the last one stays open, so the channels and patches of a file
        cost one fetch."""
        if self._last is None or self._last[0] != k:
            if self._last is not None:
                self._last[1].close()
                self._last = None
            url = self._urls[k]
            try:
                tif = tifffile.TiffFile(self._io.fetch(url))
            except tifffile.TiffFileError as e:
                raise ValueError(f"{url} is not a TIFF file ({e}); give urls that match the TIFF files only "
                                 "(macOS sidecars such as __MACOSX/._x.tif match a bare '*.tif')") from None
            try:
                layout, stated = _layout(tif, url, True), self._layouts.get(k)
                if stated is not None and layout != stated._replace(planes=stated.planes or layout.planes):
                    raise ValueError(f"{url}: read whole it is {layout.offer()}, but its first IFD stated "
                                     f"{stated.offer()}")
                self._layouts[k] = layout
                self._whole.add(k)
                if self.shape:
                    self._check(k)
            except BaseException:
                tif.close()
                raise
            self._last = (k, tif)
        return self._last[1]

    # -- checks

    def _check(self, k: int) -> None:
        """File k against the canvas, the array's dtype and, in the raw form, its JSON and the first file's
        pixel size. What does not fit raises with what the file offers."""
        url, layout = self._urls[k], self._layouts[k]
        if self._canvas is not None and (layout.height > self._canvas[0] or layout.width > self._canvas[1]):
            raise ValueError(f"{url}: the image is {layout.height}x{layout.width} (height x width), larger than "
                             f"params.canvas {self._canvas[0]}x{self._canvas[1]}; nothing is cropped, so give a "
                             "canvas that holds the largest file, or leave params.canvas out once and the snippet "
                             "measures every file itself (the shape that `harness smoke` then reports ends with it)")
        if not np.can_cast(np.dtype(layout.dtype), self.dtype, "safe"):
            raise ValueError(f"{url} is {layout.offer()}, which the array's {self.dtype} does not hold exactly"
                             + (f" (the type of the first file, {self._urls[0]})" if k else " (params.dtype)")
                             + ". Give params.dtype, a type that holds every file's values (float32 holds uint16 "
                             "and int16), or urls that match the files of one type")
        if self._channels is None:
            if layout.planes not in (None, 1):
                names = ""
                if self._json_urls is not None:
                    zip_url, member = _split(self._json_urls[k])
                    if member is None or member in self._io.list(zip_url):
                        names = f"; {self._json_urls[k]} lists {self._sidecar(k).offer()}"
                raise ValueError(f"{url} is {layout.offer()}{names}. Without params.channels a file is read as one "
                                 "grey image (a mask); give params.channels, the names of the channels to read, "
                                 "in the order the array is to have them")
            return
        sidecar = self._sidecar(k)
        if layout.planes is not None and layout.planes != len(sidecar.names):
            raise ValueError(f"{url} is {layout.offer()}, but {sidecar.url} lists {len(sidecar.names)} names, "
                             f"{sidecar.offer()}: which plane a name stands for is not known")
        for name in self._channels:
            if sidecar.names.count(name) != 1:
                raise ValueError(f"params.channels names {name!r}, which {sidecar.url} lists "
                                 f"{sidecar.names.count(name)} times: the frame {url} has {sidecar.offer()}. Give "
                                 "names that every file of the array has once, or urls that match the files that "
                                 "have them (one array for each set of channels)")
        if sidecar.calibration != self._first.calibration:
            raise ValueError(f"{sidecar.url} states spatial_calibration {sidecar.calibration} (micrometres a "
                             f"pixel), but {self._first.url}, the first file's, states {self._first.calibration}. "
                             "An array has one pixel size: give urls that match the frames of one pixel size "
                             "(one array for each)")

    # -- pixels

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        H, W = self.shape[-2:]
        full = {"z": len(self._urls), "c": len(self._channels or [""]), "y": H, "x": W}
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = {a: np.arange(full[a])[region.get(a, slice(None))] if a in self.axes else np.arange(1) for a in "zcyx"}
        zs, cs, rows, cols = (np.atleast_1d(asked[a]) for a in "zcyx")
        out = np.zeros((len(zs), len(cs), len(rows), len(cols)), self.dtype)
        for i, k in enumerate(zs.tolist() if out.size else []):
            known = self._layouts.get(k)
            if known is not None and k in self._whole and (rows.min() >= known.height or cols.min() >= known.width):
                continue                                # on the fill of a file already checked: nothing to fetch
            tif = self._file(k)
            layout = self._layouts[k]
            on_y, on_x = rows < layout.height, cols < layout.width
            if not (on_y.any() and on_x.any()):         # a region on the fill
                continue
            ys, xs = rows[on_y], cols[on_x]
            y0, y1, x0, x1 = int(ys.min()), int(ys.max()) + 1, int(xs.min()), int(xs.max()) + 1
            at = (np.flatnonzero(on_y)[:, None], np.flatnonzero(on_x))     # where the file's part of the region lies
            names = self._sidecars[k].names if self._channels is not None else None
            planes = [names.index(self._channels[c]) if names else 0 for c in cs.tolist()]
            inner = np.ix_(ys - y0, xs - x0)
            if layout.samples:
                box = _box(tif.pages[0], y0, y1, x0, x1, set(planes))
                for j, plane in enumerate(planes):
                    out[(i, j, *at)] = box[..., plane][inner]
                continue
            for j, plane in enumerate(planes):
                page = tif.pages[plane]
                page = page if isinstance(page, tifffile.TiffPage) else page.aspage()
                out[(i, j, *at)] = _box(page, y0, y1, x0, x1, {0})[..., 0][inner]
        return out[tuple(0 if np.ndim(asked[a]) == 0 or a not in self.axes else slice(None) for a in "zcyx")]


def _whole_number(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _files(urls: list[str], io: IO, what: str) -> list[str]:
    """The files that urls stand for; a url that names or matches no file raises."""
    files: list[str] = []
    for url in urls:
        zip_url, member = _split(url)
        if member is not None and not zip_url.endswith("/") and not any(ch in member for ch in GLOB_CHARS):
            if member not in io.list(zip_url):
                raise ValueError(f"{what}: {zip_url} has no member {member!r}")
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
    canvas, channels, dtype = p.get("canvas"), p.get("channels"), p.get("dtype")
    suffix, not_suffix, pairs_suffix = p.get("suffix"), p.get("not_suffix"), p.get("pairs_suffix")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2
                                   and all(_whole_number(v) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if channels is not None and not (isinstance(channels, list) and channels
                                     and all(isinstance(n, str) and n for n in channels)
                                     and len(set(channels)) == len(channels)):
        raise ValueError("params.channels must be a list of distinct channel names, as the frames' JSON files give "
                         f"them (e.g. ['brightfield_channel', 'live_nuclei_channel']), got {channels!r}")
    if dtype is not None:
        try:
            ok = isinstance(dtype, str) and np.dtype(dtype).kind in "uif" and np.dtype(dtype).itemsize <= 8
        except TypeError:
            ok = False
        if not ok:
            raise ValueError(f"params.dtype must be the name of an integer or float type, such as 'float32', got "
                             f"{dtype!r}")
    for key, value in (("suffix", suffix), ("not_suffix", not_suffix), ("pairs_suffix", pairs_suffix)):
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"params.{key} must be the end of file names, such as '_labelled.tif', got {value!r}")
    if pairs_suffix is not None and suffix is None:
        raise ValueError("params.pairs_suffix needs params.suffix: the files' own ending, which it stands in for")
    if not src.urls:
        raise ValueError("no urls: each url is a file or a glob, e.g. '<zip url>::frames/*.tif'")

    matched = _files(list(src.urls), io, "urls")
    files = [url for url in matched if not_suffix is None or not url.endswith(not_suffix)]
    if not files:
        raise ValueError(f"params.not_suffix {not_suffix!r} is the end of all {len(matched)} files the urls match "
                         f"(e.g. {matched[0]}): it names the files to leave out, the masks beside the images")
    if suffix is not None:
        for url in [*src.urls, *files]:
            if not url.endswith(suffix):
                raise ValueError(f"params.suffix {suffix!r} is not the end of {url}; it is what follows a frame's "
                                 "name in every url and file, e.g. '_labelled.tif' for '<zip url>::frames/"
                                 "*_labelled.tif'")
        files.sort(key=lambda url: url[:-len(suffix)])      # by frame name, so a raw and its labels agree
    if pairs_suffix is not None:
        partners = [url[:-len(suffix)] + pairs_suffix for url in src.urls]
        # a partner glob such as '*.tif' also matches this array's own '*_labelled.tif' files: they are not partners
        have = {url for url in _files(partners, io, f"params.pairs_suffix {pairs_suffix!r}")
                if not url.endswith(suffix)}
        want = {url[:-len(suffix)] + pairs_suffix for url in files}
        if have != want:
            lone = sorted(u[:-len(pairs_suffix)] + suffix for u in want - have)
            raise ValueError(
                f"the {len(files)} files do not pair with the {len(have)} files that {', '.join(partners)} "
                f"stand for (params.pairs_suffix {pairs_suffix!r} in place of params.suffix {suffix!r}, less the "
                f"files that end with {suffix!r}): {len(lone)} have no partner"
                + (f" (e.g. {lone[0]})" if lone else "")
                + f", and {len(have - want)} partners have no file here"
                + (f" (e.g. {sorted(have - want)[0]})" if have - want else "")
                + ". The planes of the two arrays would not be the same frames; give urls that match paired files")

    def sidecar(url: str) -> str:   # <name>.json beside <name><suffix>, or beside <name>.<extension>
        stem = url[:-len(suffix)] if suffix is not None else url[:url.rfind(".")] if "." in url[-6:] else url
        return stem + ".json"

    array = _Canvas(io, files, [sidecar(url) for url in files], channels, dtype)
    array.set_canvas(None if canvas is None else (canvas[0], canvas[1]))
    return array
