"""TIFF files of differing height and width, chosen by glob (or listed one by one), one file per z plane, with the
planes a file holds as channels: zcyx, or zyx when each file holds one plane.

A file is one picture (a single-cell crop, a field of view) of its own height and width, stored as one grey page
(tifffile axes YX), as a stack of grey pages (ZYX, TYX, CYX, QYX, IYX: an ImageJ stack of two slices) or as one page
with several samples per pixel (SYX planar, YXS interleaved). An array has one shape, so every plane is
`params.canvas` (height, width): a file's pixels sit unchanged in the centre of its plane, at row
(height - h) // 2 and column (width - w) // 2, and the rest of the plane is 0. Nothing is cropped or resampled.

z is the file, so the planes of a file can only be c. Pages that a file calls Z or T are read that way only when
the binding says `stack: c`; samples are channels as they are, or one plane with `samples: grey` when they are
identical copies. `plane: k` returns plane k of every file alone (zyx): the one a 2-D mask was drawn on, when the
other planes of its image show something else.

`pair` keeps only the files that also exist, under the same name, in a partner folder, so a raw array and the
array of its single-page masks hold the same files in the same order; `exclude` leaves files out by pattern and
`count` pins the number of planes.

Files are opened lazily, because the height and width of a file are in the file alone and a deflated zip member
cannot be read in part: `open_array` lists the files and reads the first one, and `read` fetches the files of the
planes it is asked for. Without `canvas`, `open_array` reads every file and raises with their sizes, plane counts
and dtypes, which is how the canvas is chosen.
"""
from collections import Counter
from fnmatch import fnmatchcase
from io import BytesIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
STACKED = "ZT"              # tifffile's letters for pages that the file calls depth or time: read with `stack: c`
PAGES = "CQI"               # ... and for pages that are channels or unnamed: read as channels
SQUARES = (64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768, 65536)
LISTED = 8                  # files an error names

# what one file holds: (planes, height, width, dtype name, layout); layout is tifffile's axes with what the file is
Size = tuple[int, int, int, str, str]


def _swap(url: str, pair: tuple[str, str]) -> str:
    """`url` with the one occurrence of pair[0] replaced by pair[1]: the same file, or glob, in the partner folder."""
    if url.count(pair[0]) != 1:
        raise ValueError(f"{url}: params.pair[0] {pair[0]!r} must occur exactly once in the url, found "
                         f"{url.count(pair[0])} times")
    return url.replace(pair[0], pair[1])


def _files(urls: tuple[str, ...], io: IO, pair: tuple[str, str] | None, exclude: list[str],
           count: int | None) -> list[str]:
    """The array's files in plane order: each url expanded (a glob's files sorted by name) in binding order, minus
    the files that `exclude` matches (they or their partner), minus those whose partner url the partner listing
    lacks."""
    own = [u for url in urls for u in io.expand(url)]
    if len(set(own)) != len(own):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    partner = [u for url in urls for u in io.expand(_swap(url, pair))] if pair else []
    for pattern in exclude:
        if not any(fnmatchcase(u, pattern) for u in own + partner):
            raise ValueError(f"params.exclude {pattern!r} matches none of the {len(own)} file urls of this array"
                             + (f" and none of the {len(partner)} of its partner" if pair else "")
                             + f" (fnmatch over the whole url, `*` crosses `/`); the first is {own[0]}")

    def out(url: str) -> bool:
        return any(fnmatchcase(url, pattern) for pattern in exclude)

    kept = [u for u in own if not out(u)]
    if pair:
        there = {u for u in partner if not out(u)}
        kept = [u for u in kept if _swap(u, pair) in there]
    if not kept:
        raise ValueError(f"no file is left of the {len(own)} the urls stand for after params.exclude"
                         + (f" and params.pair (the partner urls stand for {len(partner)} files, e.g. "
                            f"{partner[0]}; a file is kept when the partner holds its url with {pair[1]!r} in "
                            f"place of {pair[0]!r})" if pair else ""))
    if count is not None and len(kept) != count:
        raise ValueError(f"the urls stand for {len(kept)} files after params.exclude and params.pair (of "
                         f"{len(own)} listed), not params.count {count}: the listing changed, or the binding is "
                         "wrong")
    return kept


def _load(io: IO, url: str) -> bytes:
    try:
        with io.open(url) as fh:
            data = fh.read()
    except NeedsFetch:          # a deflated zip member, or a server without Range: stage the whole file
        data = io.fetch(url).read_bytes()
    if not data:
        raise ValueError(f"{url}: the file is empty (0 bytes); leave it out with params.exclude, on this array and "
                         "on the array it pairs with")
    if data[:4] not in TIFF:
        raise ValueError(f"{url}: not a TIFF file (starts {data[:8]!r}); give a glob that matches the TIFF files "
                         "alone, or leave it out with params.exclude")
    return data


def _decode(data: bytes, url: str, stack: str | None, samples: str | None) -> tuple[np.ndarray, str]:
    """The file as (planes, height, width) in its own dtype, native byte order, and its layout in words. `stack`
    is 'c' wherever the pages of a Z or T stack may be told apart: with stack: c, with `plane`, when measuring."""
    try:
        with tifffile.TiffFile(BytesIO(data)) as tif:
            series = len(tif.series)
            s = tif.series[0]
            axes, shape = s.axes, tuple(s.shape)
            says = ""
            if tif.is_imagej and tif.imagej_metadata:
                keys = ("images", "channels", "slices", "frames", "spacing", "unit")
                says = ", ImageJ " + " ".join(f"{k}={tif.imagej_metadata[k]}" for k in keys if k in tif.imagej_metadata)
            ok = series == 1 and (axes in ("YX", "YXS") or (len(axes) == 3 and axes[1:] == "YX"
                                                           and axes[0] in STACKED + PAGES + "S"))
            a = np.asarray(s.asarray()) if ok else None
    except Exception as e:      # tifffile raises its own errors, struct.error and others on a damaged file
        raise ValueError(f"{url}: tifffile cannot read it: {type(e).__name__}: {e}") from None
    layout = f"{axes} {shape}{says}"
    if a is None:
        raise ValueError(f"{url}: tifffile reads {series} series, the first with axes {axes!r} {shape}{says}; this "
                         "snippet reads files of one series that hold one picture: YX, a stack of grey pages (ZYX, "
                         "TYX, CYX, QYX, IYX) or one page of samples (SYX, YXS). A file with two axes beside y and "
                         "x (a hyperstack, pages of RGB) or with several series is not read")
    if axes == "YX":
        a = a[None]
    elif axes == "YXS":
        a = np.moveaxis(a, 2, 0)
    if axes[0] in STACKED and stack != "c":
        raise ValueError(f"{url}: the file is a stack of {shape[0]} pages that it calls {axes[0]} ({layout}). z is "
                         "the file here, so the pages of a file can only be c: give stack: c to read them as "
                         f"channels, [{shape[0]}, {shape[1]}, {shape[2]}] per file, when they are that, or plane: "
                         f"k (0 to {shape[0] - 1}) to read page k alone, when the array is one of them (the page "
                         "a 2-D mask was drawn on), and say which in the binding's reasons")
    if "S" in axes and samples == "grey":
        if not all(np.array_equal(a[0], plane) for plane in a[1:]):
            raise ValueError(f"{url}: the {a.shape[0]} samples differ ({layout}), so this is not a grey image "
                             "stored as RGB; drop params.samples to read the samples as channels")
        a = a[:1]
    return np.ascontiguousarray(a, a.dtype.newbyteorder("=")), layout


def _measured(io: IO, urls: list[str], stack: str | None, samples: str | None) -> str:
    """What the files offer a canvas, after reading every one: heights and widths, how many fit each square, the
    smallest canvas that holds them all, and their plane counts, dtypes and layouts."""
    sizes: list[tuple[int, int]] = []
    planes: Counter[int] = Counter()
    dtypes: Counter[str] = Counter()
    kinds: Counter[str] = Counter()
    for url in urls:
        a, layout = _decode(_load(io, url), url, "c", samples)      # a stack is measured as stack: c reads it
        sizes.append((a.shape[1], a.shape[2]))
        planes[a.shape[0]] += 1
        dtypes[a.dtype.name] += 1
        kinds[layout.split(" ", 1)[0]] += 1
    stacks = sum(n for kind, n in kinds.items() if kind[0] in STACKED)
    hs, ws = [h for h, _ in sizes], [w for _, w in sizes]
    kh, kw = int(np.argmax(hs)), int(np.argmax(ws))
    fits = []
    for edge in SQUARES:
        n = sum(h <= edge and w <= edge for h, w in sizes)
        if n:
            fits.append(f"{n} fit {edge}x{edge}")
        if n == len(sizes):
            break

    def counted(c: Counter) -> str:
        return ", ".join(f"{v} ({n} files)" for v, n in c.most_common())

    return (f"the {len(urls)} files are {min(hs)} to {hs[kh]} pixels high and {min(ws)} to {ws[kw]} wide (height x "
            f"width; {', '.join(fits)}); the tallest is {urls[kh]} ({hs[kh]}x{ws[kh]}), the widest {urls[kw]} "
            f"({hs[kw]}x{ws[kw]}); the smallest canvas that holds them all is canvas: [{hs[kh]}, {ws[kw]}]. Planes "
            f"per file: {counted(planes)}; dtype: {counted(dtypes)}; tifffile axes: {counted(kinds)}"
            + (f". {stacks} of the files are stacks of pages they call Z or T, read as channels only with "
               "stack: c, or one page of each with plane: k" if stacks and stack is None else ""))


def _offered(io: IO, url: str, a: np.ndarray, layout: str, pair: tuple[str, str] | None) -> str:
    """What a file offers `plane`: each plane's range and mean and, with `pair`, its mean where the partner file
    (the mask of this image) is nonzero and where it is 0, with their correlation: the plane a mask was drawn on
    is brighter under the mask."""
    other, why = None, ""
    if pair:
        try:
            b, _ = _decode(_load(io, _swap(url, pair)), _swap(url, pair), "c", None)
            if b.shape == (1, *a.shape[1:]) and 0 < np.count_nonzero(b) < b.size:
                other = b[0] != 0
            else:
                why = (f"; its partner {_swap(url, pair)} is not compared: it is {list(b.shape)} (planes, height, "
                       f"width) with {np.count_nonzero(b)} nonzero pixels, not one plane of this size with both")
        except ValueError as e:
            why = f"; its partner is not compared ({e})"
    rows = []
    for k, plane in enumerate(a):
        row = f"plane {k}: {plane.min()} to {plane.max()}, mean {plane.mean():.0f}"
        if other is not None:
            r = np.corrcoef(plane.ravel().astype(np.float64), other.ravel())[0, 1] if np.ptp(plane) else 0.0
            row += (f", {plane[other].mean():.0f} where the partner is nonzero and {plane[~other].mean():.0f} "
                    f"where it is 0 (correlation {r:.2f})")
        rows.append(row)
    return (f"{url} holds {a.shape[0]} plane{'s' if a.shape[0] > 1 else ''} ({layout}), so plane is 0"
            + (f" to {a.shape[0] - 1}" if a.shape[0] > 1 else "") + ": " + "; ".join(rows)
            + (f" (partner: {_swap(url, pair)})" if other is not None else why))


class _Canvas:
    """One file per z plane, its planes along c (or its plane `plane` alone), in the centre of a canvas of zeros.
    A file is fetched and decoded when a region of its plane is read; the last one is kept, so the channels and
    patches of a file cost one decoding."""
    access = "plane"            # one file per z plane: any region of it costs the whole file
    # The files of one array, and a raw and its masks, state different pixel sizes or none (see README), so none
    # is reported.
    voxel_size_nm = None

    def __init__(self, io: IO, urls: list[str], canvas: tuple[int, int], stack: str | None, samples: str | None,
                 plane: int | None, pair: tuple[str, str] | None):
        # choosing one page of a Z or T stack tells its pages apart as stack: c does
        self._io, self._urls, self._canvas, self._samples = io, urls, canvas, samples
        self._stack, self._plane = "c" if plane is not None else stack, plane
        self._last: tuple[int, np.ndarray] | None = None
        self._seen: dict[int, tuple[int, int]] = {}         # (height, width) of the files read so far
        first, layout = _decode(_load(io, urls[0]), urls[0], self._stack, samples)
        self._held, self._layout = first.shape[0], layout   # the planes a file holds, before `plane` takes one
        self.dtype = np.dtype(first.dtype)
        if plane is not None:
            if not 0 <= plane < self._held:
                raise ValueError(f"params.plane {plane} is not a plane of the files: "
                                 + _offered(io, urls[0], first, layout, pair))
            first = first[plane:plane + 1]
        self._planes = first.shape[0]
        self.axes = "zyx" if self._planes == 1 else "zcyx"
        self.shape = (len(urls), *canvas) if self._planes == 1 else (len(urls), self._planes, *canvas)
        self._keep(0, first)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        H, W = self._canvas
        extent = dict(z=len(self._urls), c=self._planes, y=H, x=W)
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        zs, cs, ys, xs = (np.arange(extent[a])[region.get(a, slice(None))] for a in "zcyx")
        files, chans, rows, cols = (np.atleast_1d(v) for v in (zs, cs, ys, xs))
        out = np.zeros((len(files), len(chans), len(rows), len(cols)), self.dtype)
        for i, k in enumerate(files.tolist()):
            if not (len(chans) and len(rows) and len(cols)):
                break
            h, w = self._seen[k] if k in self._seen else self._file(k).shape[1:]
            top, left = (H - h) // 2, (W - w) // 2
            on_y, on_x = (rows >= top) & (rows < top + h), (cols >= left) & (cols < left + w)
            if on_y.any() and on_x.any():       # a region on the fill of a file read before reads nothing
                out[i][:, np.flatnonzero(on_y)[:, None], np.flatnonzero(on_x)] = \
                    self._file(k)[np.ix_(chans, rows[on_y] - top, cols[on_x] - left)]
        if "c" not in self.axes:
            out, cs = out[:, 0], None
        return out[tuple(0 if np.ndim(v) == 0 else slice(None) for v in (zs, cs, ys, xs) if v is not None)]

    def _file(self, k: int) -> np.ndarray:
        """File k as stored, (planes, h, w), checked against the array."""
        if self._last is None or self._last[0] != k:
            url = self._urls[k]
            a, layout = _decode(_load(self._io, url), url, self._stack, self._samples)
            if a.shape[0] != self._held or a.dtype != self.dtype:
                raise ValueError(f"{url}: {a.shape[0]} planes of {a.dtype} ({layout}), but the array's files hold "
                                 f"{self._held} of {self.dtype}, as its first file {self._urls[0]} does "
                                 f"({self._layout}); the files of one array must hold one number of planes and one "
                                 "dtype: give urls that choose the files of one kind, or params.exclude")
            self._keep(k, a if self._plane is None else a[self._plane:self._plane + 1])
        return self._last[1]

    def _keep(self, k: int, a: np.ndarray) -> None:
        (h, w), (H, W) = a.shape[1:], self._canvas
        if h > H or w > W:
            raise ValueError(f"{self._urls[k]}: the file is {h}x{w} (height x width), larger than params.canvas "
                             f"{H}x{W}. Nothing is cropped: give a canvas that holds the largest file of the "
                             "array (bind once without canvas, and open reads every file and states it), or "
                             "leave the file out with params.exclude")
        self._seen[k] = (h, w)
        self._last = (k, a)


def _strings(value: object, what: str, n: int | None = None) -> list[str]:
    ok = isinstance(value, list) and all(isinstance(v, str) and v for v in value) and len(set(value)) == len(value)
    if not ok or (n is not None and len(value) != n):
        raise ValueError(f"params.{what} must be a list of {'' if n is None else f'{n} '}different non-empty "
                         f"strings, got {value!r}")
    return list(value)


def _int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    canvas, count, stack, samples = p.get("canvas"), p.get("count"), p.get("stack"), p.get("samples")
    plane = p.get("plane")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_int(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if count is not None and not _int(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if stack not in (None, "c"):
        raise ValueError(f"params.stack must be 'c' (or absent), got {stack!r}")
    if samples not in (None, "grey"):
        raise ValueError(f"params.samples must be 'grey' (or absent), got {samples!r}")
    if plane is not None and (not isinstance(plane, int) or isinstance(plane, bool)):
        raise ValueError(f"params.plane must be a whole number, the 0-based index of one plane of every file (or "
                         f"absent), got {plane!r}")
    if plane is not None and (stack is not None or samples is not None):
        raise ValueError("params.plane takes one plane of each file, so it goes without params.stack (which reads "
                         "all pages as channels) and params.samples (which makes one plane of identical samples): "
                         "drop one of them")
    pair = _strings(p["pair"], "pair", 2) if p.get("pair") is not None else None
    exclude = _strings(p["exclude"], "exclude") if p.get("exclude") is not None else []
    if not src.urls:
        raise ValueError("the binding gives no url")
    both = (pair[0], pair[1]) if pair else None
    files = _files(src.urls, io, both, exclude, count)
    if canvas is None:
        raise ValueError("params.canvas is required: [height, width] of every plane; "
                         + _measured(io, files, stack, samples))
    return _Canvas(io, files, (canvas[0], canvas[1]), stack, samples, plane, both)
