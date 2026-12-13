"""Outline drawings stored as 8-bit PNGs, one per zip member or file chosen by glob, read as region labels.

Each file is a canvas of one value on which closed curves are drawn as lines about one pixel wide, many of
them dotted: an outer curve around each object and, inside it, an inner curve. The binding names the stored
values of the outer curves, of the inner curves and of the canvas. A plane is returned as `uint8` class ids on
the file's own grid:

    0  outside every curve
    1  enclosed by an inner curve (the curve included)
    2  enclosed by an outer curve and by no inner one (the curve included)

How a curve is closed. The curve pixels are grown by r pixels (a square, r = 0, 1, 2, ...). What the grown
curves cut off from the rest of the plane is the core of a region, and the core grown back by r + 1 is the
region: it ends on the curve and it spans the gaps of a dotted line, which are at most 2r wide. A curve that
r encloses takes no part at a larger r, so every curve is closed with the smallest r that closes it, and a
background passage between two curves is filled only where it is narrower than the gaps of the curves beside
it. A core that lies between regions found before, and not inside a curve still open, is not a region. The
image border closes nothing: the files this was written for draw a curve that the border cuts along the border.

What is not guessed. Curve pixels that no r up to `max_gap` / 2 encloses are counted, and a file with more of
them than `max_open` raises, saying how many and where. An inner region that no outer curve encloses, and an
outer curve inside an inner region, raise as well. A file that holds a value the binding does not name raises
with the values it holds.

The stored samples are decoded by libpng from the file's own IDAT stream under a greyscale header, so a
palette file gives its indices whatever its palette says. Planes are in glob order (sorted by name) unless
`pair_urls` is given: then plane k is the file whose stem, less `pair_suffix`, is the stem of file k of
`pair_urls`. `open_array` reads the first file's header only; `read` fetches and fills one file per z plane.
"""
import struct
import zlib

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
GREY, PALETTE = 0, 3            # IHDR colour types with one sample per pixel
MAX_GAP = 16                    # default params.max_gap: the widest gap of a dotted curve that is bridged, pixels
MAX_OPEN = 100                  # default params.max_open: curve pixels of one file that may enclose nothing
REACH = 2                       # a curve pixel this near a region belongs to it (a line is up to 2 pixels wide)
THIN = 3                        # bone between a canal and its outer curve is kept down to no width, see _fill
NOOK = 100                      # enclosed background in pieces smaller than this is a nook of a jagged curve
BACKGROUND, INNER, OUTER = 0, 1, 2


def _chunks(data: bytes, url: str) -> list[tuple[bytes, bytes, bytes]]:
    """The PNG's chunks up to IEND as (type, body, the whole chunk with length and CRC)."""
    if data[:8] != PNG:
        raise ValueError(f"{url}: not a PNG file: header={data[:8]!r}")
    out, pos = [], len(PNG)
    while pos + 12 <= len(data):
        n, kind = struct.unpack(">I4s", data[pos:pos + 8])
        end = pos + 12 + n
        if end > len(data):
            break
        out.append((kind, data[pos + 8:pos + 8 + n], data[pos:end]))
        if kind == b"IEND":
            return out
        pos = end
    raise ValueError(f"{url}: a truncated PNG (no IEND chunk)")


def _header(data: bytes, url: str) -> tuple[int, int]:
    """(height, width) of an 8-bit PNG with one sample per pixel; any other PNG raises."""
    if data[:8] != PNG or data[12:16] != b"IHDR" or len(data) < 26:
        raise ValueError(f"{url}: not a PNG file with an IHDR chunk first: header={data[:16]!r}")
    width, height, depth, colour = struct.unpack(">IIBB", data[16:26])
    if colour not in (GREY, PALETTE) or depth != 8:
        raise ValueError(f"{url}: PNG colour type {colour}, bit depth {depth}; this snippet reads 8-bit palette "
                         "(colour type 3) and 8-bit grey (colour type 0) PNGs only")
    return height, width


def _samples(data: bytes, url: str) -> np.ndarray:
    """The stored samples of an 8-bit palette or grey PNG as (Y, X) uint8: a palette file's indices."""
    height, width = _header(data, url)
    chunks = _chunks(data, url)
    # The same IDAT stream under a greyscale header: libpng undoes the filters and the interlacing and returns
    # the samples. Every other chunk (PLTE, tRNS, sBIT, ...) is left out, so no palette or gamma touches them.
    ihdr = b"IHDR" + chunks[0][1][:9] + bytes([GREY]) + chunks[0][1][10:]
    grey = b"".join([PNG, struct.pack(">I", 13), ihdr, struct.pack(">I", zlib.crc32(ihdr)),
                     *(whole for kind, _, whole in chunks if kind in (b"IDAT", b"IEND"))])
    a = np.asarray(imagecodecs.png_decode(grey))
    if a.shape != (height, width) or a.dtype != np.uint8:
        raise ValueError(f"{url}: samples decoded as {a.dtype} {a.shape}, the header says uint8 {(height, width)}")
    return a


def _label(mask: np.ndarray) -> tuple[np.ndarray, int]:
    """The 4-connected components of the True pixels: int32 ids from 1 (0 where False) and their number.
    Runs of each row are joined to the runs they touch in the row above."""
    h, w = mask.shape
    p = np.zeros((h, w + 2), np.int8)
    p[:, 1:-1] = mask
    d = np.diff(p, axis=1)
    rows, start = np.nonzero(d == 1)
    end = np.nonzero(d == -1)[1]                # exclusive; same order as the starts (row, then column)
    n = len(rows)
    if n == 0:
        return np.zeros((h, w), np.int32), 0
    step = w + 2
    first = np.searchsorted(rows * step + end, (rows - 1) * step + start, "right")
    last = np.searchsorted(rows * step + start, (rows - 1) * step + end, "left")
    count = np.maximum(last - first, 0)         # run j touches runs first[j] .. last[j] - 1 of the row above
    below = np.repeat(np.arange(n), count)
    above = np.arange(int(count.sum())) - np.repeat(np.cumsum(count) - count, count) + np.repeat(first, count)
    parent = list(range(n))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for a, b in zip(above.tolist(), below.tolist()):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    roots, ids = np.unique(np.array([find(a) for a in range(n)]), return_inverse=True)
    ids = (ids + 1).astype(np.int32)
    out = np.zeros((h, w + 1), np.int32)
    out[rows, start] = ids
    np.subtract.at(out, (rows, end), ids)       # a run's end can be the next run's start only across a gap
    return np.cumsum(out, axis=1, dtype=np.int32)[:, :w], len(roots)


def _spread(a: np.ndarray, r: int) -> np.ndarray:
    """The maximum of `a` (bool or ids) over the (2r+1) x (2r+1) square about each pixel; same shape."""
    if r == 0:
        return a.copy()
    h, w = a.shape
    p = np.zeros((h + 2 * r, w + 2 * r), a.dtype)
    p[r:-r, r:-r] = a
    cols = p[:, :w].copy()
    for dx in range(1, 2 * r + 1):
        np.maximum(cols, p[:, dx:dx + w], out=cols)
    out = cols[:h].copy()
    for dy in range(1, 2 * r + 1):
        np.maximum(out, cols[dy:dy + h], out=out)
    return out


def _enclosed(curve: np.ndarray, solid: np.ndarray, rmax: int) -> tuple[np.ndarray, np.ndarray]:
    """What the curves enclose, each closed at the smallest radius that closes it (see the module docstring).
    `solid` pixels bound a region like a curve does (the inner regions, where an inner curve is drawn over the
    outer one). Returns the regions and the curve pixels that lie beside none of them."""
    region = np.zeros(curve.shape, bool)
    todo = curve.copy()
    for r in range(rmax + 1):
        if not todo.any():
            break
        pad = r + 1
        barrier = np.pad(todo | region | solid, pad)
        grown = _spread(barrier, r)
        ids, n = _label(~grown)
        ids[ids == ids[0, 0]] = 0               # the component of the padding is the outside
        if not ids.any():
            continue
        # A core counts when more of its rim lies along curves still open than along regions found before:
        # the passages and pockets between neighbouring regions seal at a large radius as a curve does. The
        # rim is measured on the grown curves, so a dotted curve counts by its length, not by its dots.
        rim = np.where(ids == 0, _spread(ids, 1), 0)
        along_open = _spread(np.pad(todo, pad), r)
        along_found = _spread(np.pad(region, pad), r) & ~along_open
        keep = np.bincount(rim[along_open], minlength=n + 1) > np.bincount(rim[along_found], minlength=n + 1)
        keep[0] = False
        new = keep[_spread(ids, r + 1)[pad:-pad, pad:-pad]]     # each core grown back to its curve
        if not new.any():
            continue
        region |= new
        todo &= ~_spread(region, REACH)
    return region, todo


def _box(mask: np.ndarray) -> str:
    """Where the True pixels are, for an error message."""
    ys, xs = np.nonzero(mask)
    return f"y {int(ys.min())}..{int(ys.max())}, x {int(xs.min())}..{int(xs.max())}"


def _fill(a: np.ndarray, url: str, outer: list[int], inner: list[int], canvas: int, max_gap: int,
          max_open: int) -> np.ndarray:
    """One drawing as class ids: 0 outside, 1 inside an inner curve, 2 inside an outer curve only."""
    counts = np.bincount(a.ravel(), minlength=256)
    known = set(outer) | set(inner) | {canvas}
    stored = {int(v): int(counts[v]) for v in np.flatnonzero(counts)}
    if not set(stored) <= known:
        raise ValueError(f"{url}: the file stores the values {stored} (value: pixels); params name outer_values "
                         f"{outer}, inner_values {inner} and canvas {canvas}, so "
                         f"{sorted(set(stored) - known)} have no meaning. Name every stored value in one of them")
    out = np.zeros(a.shape, np.uint8)
    lines_in, lines_out = np.isin(a, inner), np.isin(a, outer)
    if not (lines_in.any() or lines_out.any()):
        return out                              # a canvas without curves: nothing is enclosed
    rmax = max_gap // 2
    none = np.zeros(a.shape, bool)

    def closed(what: str, lines: np.ndarray, found: np.ndarray, left: np.ndarray) -> None:
        # Open pixels beside a region are the ends of a stroke that overlap its start, and dots off the line.
        far = left & ~_spread(found, rmax + REACH)
        if int(far.sum()) > max_open:
            raise ValueError(f"{url}: {int(far.sum())} of the {int(lines.sum())} {what} curve pixels enclose "
                             f"nothing when gaps of up to params.max_gap = {max_gap} pixels are bridged, and lie "
                             f"more than {rmax + REACH} pixels from every region (at {_box(far)}); "
                             f"params.max_open allows {max_open}. A curve there is open by more than max_gap, "
                             "or it is not a closed curve")

    canal, left = _enclosed(lines_in, none, rmax) if lines_in.any() else (none, none)
    closed("inner", lines_in, canal, left)
    # Nesting, measured: no outer curve runs inside an inner region, and each inner region lies in a region
    # that an outer curve encloses.
    deep = lines_out & ~_spread(~canal, REACH + 1)
    if int(deep.sum()) > max_open:
        raise ValueError(f"{url}: {int(deep.sum())} outer curve pixels (values {outer}) lie inside regions that "
                         f"inner curves (values {inner}) enclose (at {_box(deep)}); the nesting is not inner in "
                         "outer, so the values may be named the wrong way round")
    whole, left = _enclosed(lines_out, canal, rmax) if lines_out.any() else (none, none)
    closed("outer", lines_out, whole, left)
    ids, n = _label(whole | canal)
    has_in = np.bincount(ids[canal], minlength=n + 1) > 0
    ring = np.bincount(ids[whole & ~canal], minlength=n + 1)
    has_in[0] = False
    bare = has_in & (ring == 0)
    if bare.any():
        raise ValueError(f"{url}: {int(bare.sum())} region(s) enclosed by an inner curve (values {inner}) lie in "
                         f"no outer curve (values {outer}), the first at {_box(ids == int(np.flatnonzero(bare)[0]))}"
                         "; the nesting is not inner in outer, so the values may be named the wrong way round")
    out[whole] = OUTER
    out[canal] = INNER
    # Where an inner curve runs within a few pixels of its outer curve no core fits between them, and the bone
    # there is a strip thinner than the square that looks for it: beside a canal, what regions and outer curve
    # close off at THIN pixels is bone.
    thin = min(rmax, THIN)
    shut = ~_spread(~_spread(whole | canal | lines_out, thin), thin)
    out[shut & (out == BACKGROUND) & _spread(canal, 2 * thin + 2)] = OUTER
    # A region ends where the square that found it fits, so the nooks of a jagged curve stay empty between a
    # canal and the bone around it: what the regions enclose, in pieces of under NOOK pixels, takes the class
    # of the bone beside it, or of the canal when only canal is beside it.
    ids, n = _label(np.pad(out == BACKGROUND, 1))
    ids = ids[1:-1, 1:-1]
    size = np.bincount(ids.ravel(), minlength=n + 1)
    nook = (size < NOOK) & (np.arange(n + 1) != int(ids[0, 0]) if out[0, 0] == BACKGROUND else size < NOOK)
    nook[0] = False
    if nook.any():
        beside = _spread(ids, 1)
        bone = np.bincount(beside[out == OUTER], minlength=n + 1) > 0
        out[(bone & nook)[ids]] = OUTER
        out[(~bone & nook)[ids]] = INNER
    return out


def _jpeg(data: bytes, url: str, fill: tuple | None) -> np.ndarray:
    """A JPEG as the decoder gives it: grey as (Y, X), colour as (C, Y, X) in the file's sample order."""
    if fill is not None:
        raise ValueError(f"{url}: a JPEG; params.outer_values, inner_values, canvas, max_gap and max_open are "
                         "for PNG outline drawings, drop them")
    a = np.asarray(imagecodecs.jpeg_decode(data))
    if a.ndim == 3:
        a = np.ascontiguousarray(np.moveaxis(a, 2, 0))
    if a.ndim not in (2, 3) or a.dtype != np.uint8:
        raise ValueError(f"{url}: decoded to {a.dtype} {a.shape}, not uint8 (Y, X) or (Y, X, S)")
    return a


def _outline_params(fill: tuple | None, url: str) -> tuple:
    if fill is None:
        raise ValueError(f"{url}: a PNG outline drawing; params.outer_values, params.inner_values and "
                         "params.canvas must name the stored values of the outer curves, of the inner curves "
                         "and of the pixels no curve is drawn on. Give any values and the first read lists the "
                         "values the file stores, with their pixel counts: the canvas is the one nearly every "
                         "pixel has, and of two curves the inner is the one the other encloses")
    return fill


class _Outlines:
    def __init__(self, io: IO, urls: list[str], fill: tuple | None):
        self._io, self._urls, self._fill = io, urls, fill
        self._last: tuple[int, np.ndarray] | None = None    # the last plane decoded
        self._plane_shape = self._first()
        self.dtype = np.dtype(np.uint8)
        self.axes = ("z" if len(urls) > 1 else "") + ("cyx" if len(self._plane_shape) == 3 else "yx")
        self.shape: tuple[int, ...] = ((len(urls),) if len(urls) > 1 else ()) + self._plane_shape
        self.access = "plane"           # one file per z plane, and a region is known only from its whole curve
        self.voxel_size_nm = None       # JFIF density and pHYs describe print size, not the pixel size

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in self.axes if k != "z")
        if "z" not in self.axes:
            return self._plane(0)[idx]
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._urls))[sel])[idx]    # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._urls))[sel]]
        if not planes:
            return np.empty((0,) + np.empty(self._plane_shape, self.dtype)[idx].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """File k as (Y, X) class ids, or a JPEG as (Y, X) or (C, Y, X); checked against the first file."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        url = self._urls[k]
        data = self._bytes(url)
        if data[:3] == JPEG:
            out = _jpeg(data, url, self._fill)
        else:
            a = _samples(data, url)
            if a.shape != self._plane_shape:
                raise ValueError(f"{url}: {a.shape} differs from the first file's {self._plane_shape}; all "
                                 "files of one array must agree")
            out = _fill(a, url, *_outline_params(self._fill, url))
        if out.shape != self._plane_shape or out.dtype != self.dtype:
            raise ValueError(f"{url}: {out.dtype} {out.shape} differs from the first file's {self.dtype} "
                             f"{self._plane_shape}; all files of one array must agree")
        self._last = (k, out)
        return out

    def _first(self) -> tuple[int, ...]:
        """The plane shape, from the first file: a PNG's header, or a JPEG decoded (it has no cheaper size)."""
        url = self._urls[0]
        try:
            with self._io.open(url) as fh:
                head = fh.read(26)
        except NeedsFetch:
            head = self._bytes(url)
        if head[:3] == JPEG:
            self.dtype = np.dtype(np.uint8)
            self._plane_shape = ()
            first = _jpeg(self._bytes(url), url, self._fill)
            self._last = (0, first)
            return first.shape
        _outline_params(self._fill, url)
        return _header(head, url)

    def _bytes(self, url: str) -> bytes:
        try:
            with self._io.open(url) as fh:
                return fh.read()
        except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
            return self._io.fetch(url).read_bytes()


def _expand(urls: list[str], io: IO) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching files, sorted by name; other urls
    pass through. Binding order is kept across urls."""
    out = [u for url in urls for u in io.expand(url)]
    if not out:
        raise ValueError("no urls")
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return out


def _stem(url: str) -> str:
    """The file's name without its directories and its last extension."""
    name = url.rsplit("::", 1)[-1].rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[0] if "." in name[1:] else name


def _by_stem(urls: list[str], suffix: str, what: str) -> dict[str, str]:
    """stem (less `suffix`, which every stem must end with) -> url; two files with one stem raise."""
    out: dict[str, str] = {}
    for url in urls:
        stem = _stem(url)
        if not stem.endswith(suffix):
            raise ValueError(f"{url}: the file's stem does not end with params.pair_suffix {suffix!r}")
        key = stem[:len(stem) - len(suffix)]
        if key in out:
            raise ValueError(f"{what}: {out[key]} and {url} have the same stem {key!r}, so stems do not pair "
                             "files one to one")
        out[key] = url
    return out


def _paired(urls: list[str], others: list[str], suffix: str) -> list[str]:
    """`urls` in the order of `others`: the file whose stem less `suffix` is the stem of others[k], for each k."""
    mine, theirs = _by_stem(urls, suffix, "urls"), _by_stem(others, "", "params.pair_urls")
    missing = [k for k in theirs if k not in mine]
    extra = [k for k in mine if k not in theirs]
    if missing or extra:
        raise ValueError(f"the stems of urls (less {suffix!r}) and of params.pair_urls do not pair one to one: "
                         f"{len(missing)} of pair_urls have no file here (first {missing[:3]}), {len(extra)} "
                         f"files here have none in pair_urls (first {extra[:3]})")
    return [mine[k] for k in theirs]


def _values(params: dict, key: str) -> list[int]:
    """A required list of stored values (0..255)."""
    v = params.get(key)
    if (not isinstance(v, list) or not v
            or not all(isinstance(x, int) and not isinstance(x, bool) and 0 <= x <= 255 for x in v)):
        raise ValueError(f"params.{key} must be a list of stored values (0..255), got {v!r}. Leave a value out "
                         "and the first read lists the values the file stores, with their pixel counts: the "
                         "canvas is the one nearly every pixel has, and of two curves the inner is the one the "
                         "other encloses")
    return list(v)


def _count(params: dict, key: str, default: int) -> int:
    v = params.get(key, default)
    if not isinstance(v, int) or isinstance(v, bool) or v < 0:
        raise ValueError(f"params.{key} must be a whole number of pixels, 0 or more, got {v!r}")
    return v


def _without(urls: list[str], exclude: list[str], suffix: str, what: str) -> tuple[list[str], set[str]]:
    """`urls` less the files whose stem, less `suffix`, is in `exclude`; and the excluded stems met."""
    met = {_stem(u)[:len(_stem(u)) - len(suffix)] for u in urls if _stem(u).endswith(suffix)} & set(exclude)
    kept = [u for u in urls if not (_stem(u).endswith(suffix) and _stem(u)[:len(_stem(u)) - len(suffix)] in met)]
    if not kept:
        raise ValueError(f"params.exclude leaves no file of {what}")
    return kept, met


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    fill = None
    if any(k in params for k in ("outer_values", "inner_values", "canvas", "max_gap", "max_open")):
        outer, inner = _values(params, "outer_values"), _values(params, "inner_values")
        canvas = params.get("canvas")
        if not isinstance(canvas, int) or isinstance(canvas, bool) or not 0 <= canvas <= 255:
            raise ValueError("params.canvas must be the stored value (0..255) of the pixels no curve is drawn "
                             f"on, got {canvas!r}")
        if set(outer) & set(inner) or canvas in outer or canvas in inner:
            raise ValueError(f"params.outer_values {outer}, inner_values {inner} and canvas {canvas} must not "
                             "share a value")
        fill = (outer, inner, canvas, _count(params, "max_gap", MAX_GAP), _count(params, "max_open", MAX_OPEN))
    pair, suffix, exclude = params.get("pair_urls"), params.get("pair_suffix"), params.get("exclude", [])
    if suffix is not None and (not isinstance(suffix, str) or pair is None):
        raise ValueError("params.pair_suffix must be a string and needs params.pair_urls")
    if not isinstance(exclude, list) or not all(isinstance(x, str) for x in exclude):
        raise ValueError(f"params.exclude must be a list of file stems, got {exclude!r}")
    urls = _expand(list(src.urls), io)
    urls, met = _without(urls, exclude, suffix or "", "urls")
    if pair is not None:
        if not isinstance(pair, list) or not pair or not all(isinstance(u, str) for u in pair):
            raise ValueError(f"params.pair_urls must be a list of urls, got {pair!r}")
        others, met_pair = _without(_expand(pair, io), exclude, "", "params.pair_urls")
        met |= met_pair
        urls = _paired(urls, others, suffix or "")
    unmet = [x for x in exclude if x not in met]
    if unmet:
        raise ValueError(f"params.exclude names {unmet[:5]} ({len(unmet)} stems), which no file has; a stem is "
                         f"a file's name without directories, extension and params.pair_suffix, e.g. "
                         f"{_stem(urls[0])[:len(_stem(urls[0])) - len(suffix or '')]!r}")
    return _Outlines(io, urls, fill)
