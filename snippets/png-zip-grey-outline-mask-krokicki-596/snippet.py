"""Hand-drawn outlines in 8-bit grey PNGs, one per zip member or file chosen by glob, read as a filled mask.

Each file is a canvas of one value on which closed curves about one pixel wide are drawn, every curve in the
same value (or values: the binding names them). A file is one z plane, returned as `uint8` on the file's grid:

    0  outside every curve
    1  on a curve, and everything a curve encloses

What a curve encloses. The canvas pixels are split into the parts that curves separate (steps over pixel edges,
so a line that goes on diagonally still separates). The largest part is the outside and every other part is
inside a curve. The image is not padded: a curve that the image border cuts is closed by the border, and what
lies between it and the border is inside. A file where the largest part is under half of the canvas, or where
another part reaches from one side of the image to the opposite side, raises.

What is not guessed. A curve pixel with no enclosed pixel among its 8 neighbours encloses nothing. Connected
pieces of such pixels (the outer pixel of a thick corner, a spur) are counted, and a piece of more than
`max_spur` pixels is an open curve. An open curve's ends are found, and a free end (one that meets no other
curve and is not on the border) is joined by a straight line to the nearest curve pixel across a gap, or to the
border if that is nearer, when the line adds at most `max_gap` pixels. Across a gap means that the way there
along the curves, if there is one, is more than 4 times the straight way: the end's own stretch of curve, and
the curve a spur stands on, are not across a gap. A curve that is still open raises, saying where its ends are
and how wide each gap is. A stored value that the binding does
not name raises with the values the file stores and where the unnamed ones lie.

`open_array` expands the urls and reads the first file's header; `read` fetches and fills one file per plane.
"""
import struct

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
MAX_SPUR = 8        # default params.max_spur: the longest piece of curve that may enclose nothing, pixels
SEARCH = 64         # how far from an open end the nearest other curve pixel is looked for, to report the gap
THIN = 4            # curves are lines: a file with more than 1 / THIN of its pixels on curves is not outlines
RING = ((-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1))

Pixel = tuple[int, int]


def _header(head: bytes, url: str) -> tuple[int, int]:
    """(height, width) of an 8-bit grey PNG, from its first 26 bytes; any other file raises, saying what it is."""
    if head[:8] != PNG or len(head) < 26 or head[12:16] != b"IHDR":
        raise ValueError(f"{url}: not a PNG file with an IHDR chunk first (starts {head[:16]!r})")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind != 0 or depth != 8:
        raise ValueError(f"{url}: {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG; this snippet reads "
                         "8 bit grey PNGs in which every curve is drawn in the same value. Outlines in a colour "
                         "per object, and palette or 16 bit files, are for another reader")
    return height, width


def _label(mask: np.ndarray) -> tuple[np.ndarray, int]:
    """The 4-connected components of the True pixels: int32 ids from 1 (0 where False) and their number.
    The runs of each row are joined to the runs they touch in the row above."""
    h, w = mask.shape
    p = np.zeros((h, w + 2), np.int8)
    p[:, 1:-1] = mask
    d = np.diff(p, axis=1)
    rows, start = np.nonzero(d == 1)
    end = np.nonzero(d == -1)[1]                # exclusive; in the order of the starts (row, then column)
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


def _beside(mask: np.ndarray) -> np.ndarray:
    """True where the pixel or one of its 8 neighbours is True."""
    h, w = mask.shape
    p = np.pad(mask, 1)
    out = np.zeros((h, w), bool)
    for dy in range(3):
        for dx in range(3):
            out |= p[dy:dy + h, dx:dx + w]
    return out


def _inside(curve: np.ndarray, url: str) -> np.ndarray:
    """The canvas pixels that the curves, and the image border where it cuts one, enclose."""
    ids, n = _label(~curve)
    size = np.bincount(ids.ravel(), minlength=n + 1)
    size[0] = 0
    outside = int(size.argmax())
    if 2 * int(size[outside]) < int(size.sum()):
        raise ValueError(f"{url}: the largest part of the canvas that the curves leave in one piece is "
                         f"{int(size[outside])} of {int(size.sum())} canvas pixels, less than half, so which part "
                         "is outside every curve cannot be told")
    # A cell that the border cuts lies on one side of the image, or in a corner. A part that reaches from one
    # side to the opposite one is what a line across the whole image cuts off, not what a curve encloses.
    top, bottom, left, right = (set(np.unique(e).tolist()) - {0, outside}
                                for e in (ids[0], ids[-1], ids[:, 0], ids[:, -1]))
    across = sorted((top & bottom) | (left & right))
    if across:
        ys, xs = np.nonzero(ids == across[0])
        raise ValueError(f"{url}: {len(across)} part(s) of the canvas beside the largest reach from one side of "
                         f"the image to the opposite side (the first has {len(ys)} pixels at y {int(ys.min())}.."
                         f"{int(ys.max())}, x {int(xs.min())}..{int(xs.max())}): a line across the whole image "
                         "cuts the canvas in two, and which side would be inside cannot be told")
    return (ids != outside) & ~curve


def _pieces(mask: np.ndarray) -> list[list[Pixel]]:
    """The 8-connected pieces of the True pixels (a few thousand at most), each in the order it was walked."""
    todo = _pixels(mask)
    out = []
    for seed in sorted(todo):
        if seed not in todo:
            continue
        todo.discard(seed)
        piece, k = [seed], 0
        while k < len(piece):
            y, x = piece[k]
            k += 1
            for dy, dx in RING:
                q = (y + dy, x + dx)
                if q in todo:
                    todo.discard(q)
                    piece.append(q)
        out.append(piece)
    return out


def _along(piece: set[Pixel], start: Pixel) -> dict[Pixel, int]:
    """Steps along the piece (8-connected) from `start` to each of its pixels."""
    steps = {start: 0}
    walk, k = [start], 0
    while k < len(walk):
        y, x = walk[k]
        k += 1
        for dy, dx in RING:
            q = (y + dy, x + dx)
            if q in piece and q not in steps:
                steps[q] = steps[(y, x)] + 1
                walk.append(q)
    return steps


def _line(a: Pixel, b: Pixel) -> list[Pixel]:
    """The pixels of the straight line from a to b, both included, each touching the next."""
    n = max(abs(b[0] - a[0]), abs(b[1] - a[1]))
    if n == 0:
        return [a]
    return [(a[0] + (2 * i * (b[0] - a[0]) + n) // (2 * n), a[1] + (2 * i * (b[1] - a[1]) + n) // (2 * n))
            for i in range(n + 1)]


def _end(end: Pixel, piece: set[Pixel], curve: np.ndarray, pixels: set[Pixel]) -> dict:
    """What an end of an open piece of curve meets: another curve, the image border, or nothing. For a free end,
    `to` is the nearest place that would close it, `gap` the pixels a straight line there adds. `pixels` are
    all the curve pixels."""
    h, w = curve.shape
    y, x = end
    if any((y + dy, x + dx) not in piece and 0 <= y + dy < h and 0 <= x + dx < w and curve[y + dy, x + dx]
           for dy, dx in RING):
        return {"at": end, "meets": "another curve"}
    edge = min((y, (0, x)), (h - 1 - y, (h - 1, x)), (x, (y, 0)), (w - 1 - x, (y, w - 1)))
    if edge[0] == 0:
        return {"at": end, "meets": "the image border"}
    # The nearest curve pixel across a gap: one that no way along the curves leads to, or only a way more than
    # 4 times as long as the straight line. That leaves out the end's own stretch and what a spur stands on.
    steps = _along(pixels, end)
    y0, x0 = max(y - SEARCH, 0), max(x - SEARCH, 0)
    best: tuple[int, int, Pixel] | None = None
    for qy, qx in zip(*np.nonzero(curve[y0:y + SEARCH + 1, x0:x + SEARCH + 1])):
        q = (int(qy) + y0, int(qx) + x0)
        gap = max(abs(q[0] - y), abs(q[1] - x)) - 1
        if q in steps and steps[q] <= 4 * (gap + 1) + 4:
            continue
        key = ((q[0] - y) ** 2 + (q[1] - x) ** 2, gap, q)
        if best is None or key < best:
            best = key
    found = {"at": end, "meets": None, "gap": None, "to": None}
    if best is not None:
        found.update(gap=best[1], to=best[2])
    if edge[0] <= SEARCH and (best is None or edge[0] < best[1]):
        found.update(gap=edge[0], to=edge[1], meets_border=True)
    return found


def _ends(piece: list[Pixel], curve: np.ndarray, pixels: set[Pixel]) -> list[dict]:
    """The two ends of an open piece of curve: the two pixels farthest apart along it."""
    own = set(piece)
    steps = _along(own, min(piece))
    first = max(piece, key=lambda q: (steps[q], q))
    steps = _along(own, first)
    last = max(piece, key=lambda q: (steps[q], q))
    return [_end(first, own, curve, pixels), _end(last, own, curve, pixels)]


def _pixels(mask: np.ndarray) -> set[Pixel]:
    return {(int(y), int(x)) for y, x in zip(*np.nonzero(mask))}


def _box(piece: list[Pixel]) -> str:
    ys, xs = [q[0] for q in piece], [q[1] for q in piece]
    return f"y {min(ys)}..{max(ys)}, x {min(xs)}..{max(xs)}"


def _stored(a: np.ndarray) -> dict[int, int]:
    """The values a file stores, with their pixel counts."""
    counts = np.bincount(a.ravel(), minlength=256)
    return {int(v): int(counts[v]) for v in np.flatnonzero(counts)}


def _open_error(url: str, curve: np.ndarray, loose: np.ndarray, still: list[tuple[list[Pixel], list[dict]]],
                max_gap: int, max_spur: int) -> ValueError:
    told, gaps = [], []
    for piece, ends in still[:6]:
        said = []
        for e in ends:
            if e["meets"]:
                said.append(f"{e['at']} meets {e['meets']}")
            elif e["gap"] is None:
                said.append(f"{e['at']} is free, with no curve across a gap within {SEARCH} pixels")
            else:
                said.append(f"{e['at']} is free, a gap of {e['gap']} pixel(s) from "
                            f"{'the image border' if e.get('meets_border') else 'the nearest other curve pixel'} "
                            f"at {e['to']}")
                gaps.append(e["gap"])
        told.append(f"{len(piece)} pixels at {_box(piece)}: its end (y, x) {said[0]}, its end {said[1]}")
    free = [e for _, ends in still for e in ends if not e["meets"]]
    if gaps and len(gaps) == len(free) and max(gaps) > max_gap:
        advice = (f"params.max_gap = {max(gaps)} joins every free end named here by a straight line; whether "
                  "the curves then enclose something is checked again")
    else:
        advice = ("A free end with nothing across a gap from it cannot be joined, and a piece still open after "
                  "its ends were joined, or with no free end, is not a closed curve. A line that stands on a "
                  "closed curve or runs between two can be taken as part of the mask with params.max_spur = its "
                  "length; anything else needs a person to look at the file")
    return ValueError(f"{url}: {int(loose.sum())} of the {int(curve.sum())} curve pixels enclose nothing, "
                      f"{sum(len(p) for p, _ in still)} of them in {len(still)} piece(s) of more than "
                      f"params.max_spur = {max_spur} pixels, which is an open curve (gaps of up to params.max_gap "
                      f"= {max_gap} pixels were bridged): " + "; ".join(told)
                      + (f"; and {len(still) - 6} more" if len(still) > 6 else "") + ". " + advice)


def _fill(a: np.ndarray, url: str, values: list[int], canvas: int, max_gap: int, max_spur: int) -> np.ndarray:
    """One file as a mask: 1 on the curves and inside them, 0 elsewhere."""
    stored = _stored(a)
    unnamed = sorted(set(stored) - set(values) - {canvas})
    if unnamed:
        curve = np.isin(a, values)
        where = []
        for v in unnamed[:8]:
            ys, xs = np.nonzero(a == v)
            on = int(_beside(curve)[ys, xs].sum())
            where.append(f"{v}: {len(ys)} pixel(s) at y {int(ys.min())}..{int(ys.max())}, x {int(xs.min())}.."
                         f"{int(xs.max())}, {on} of them beside a curve pixel")
        raise ValueError(f"{url}: the file stores the values {stored} (value: pixels); params name curve_values "
                         f"{values} and canvas {canvas}, so {unnamed} have no meaning ({'; '.join(where)}). A "
                         "value whose pixels lie on a curve belongs in curve_values")
    curve = np.isin(a, values)
    if not curve.any():
        return np.zeros(a.shape, np.uint8)      # a canvas without curves: nothing is enclosed
    if THIN * int(curve.sum()) > a.size:
        raise ValueError(f"{url}: {int(curve.sum())} of {a.size} pixels hold params.curve_values {values}, more "
                         f"than 1 in {THIN}: these are not thin curves on a canvas of {canvas}. The file stores "
                         f"{stored} (value: pixels); a filled mask is read as stored by another reader")
    inside = _inside(curve, url)
    loose = curve & ~_beside(inside)
    opened = [p for p in _pieces(loose) if len(p) > max_spur]
    if opened:
        drawn, joined, pixels = curve.copy(), False, _pixels(curve)
        for piece in opened:
            for e in _ends(piece, curve, pixels):
                if not e["meets"] and e["gap"] is not None and e["gap"] <= max_gap:
                    for y, x in _line(e["at"], e["to"]):
                        drawn[y, x] = True
                    joined = True
        if joined:
            curve = drawn
            inside = _inside(curve, url)
            loose = curve & ~_beside(inside)
            opened = [p for p in _pieces(loose) if len(p) > max_spur]
        if opened:
            pixels = _pixels(curve)
            raise _open_error(url, curve, loose, [(p, _ends(p, curve, pixels)) for p in opened], max_gap,
                              max_spur)
    return (curve | inside).astype(np.uint8)


class _Mask:
    def __init__(self, io: IO, urls: list[str], shape: tuple[int, int], fill: tuple[list[int], int, int, int]):
        self._io, self._urls, self._fill = io, urls, fill
        self._last: tuple[int, np.ndarray] | None = None    # the last plane filled
        self.axes = "zyx"
        self.shape: tuple[int, ...] = (len(urls),) + shape
        self.dtype = np.dtype(np.uint8)
        self.access = "plane"           # one file per plane, and what a curve encloses is known from all of it
        self.voxel_size_nm = None       # a PNG's pHYs chunk is a print resolution, not the pixel size

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._urls))[sel])[idx]    # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._urls))[sel]]
        if not planes:
            return np.empty((0,) + np.empty(self.shape[1:], self.dtype)[idx].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        url = self._urls[k]
        out = _fill(_samples(self._io, url, self.shape[1:]), url, *self._fill)
        self._last = (k, out)
        return out


def _bytes(io: IO, url: str) -> bytes:
    try:
        with io.open(url) as fh:
            return fh.read()
    except NeedsFetch:          # a deflated member, or a server without Range: the whole file, staged
        return io.fetch(url).read_bytes()


def _samples(io: IO, url: str, shape: tuple[int, ...] | None) -> np.ndarray:
    """The stored samples of an 8-bit grey PNG as (Y, X) uint8; `shape` is what the first file's header gave."""
    data = _bytes(io, url)
    size = _header(data[:26], url)
    if shape is not None and size != tuple(shape):
        raise ValueError(f"{url}: {size[0]} x {size[1]} pixels, the first file has {shape[0]} x {shape[1]}; all "
                         "files of one array must agree")
    a = np.asarray(imagecodecs.png_decode(data))
    if a.shape != size or a.dtype != np.uint8:
        raise ValueError(f"{url}: decoded as {a.dtype} {a.shape}, the header says uint8 {size}; a grey PNG with "
                         "a tRNS chunk gets an alpha sample from the decoder, which this snippet does not read")
    return a


def _split(url: str) -> tuple[str, str | None]:
    container, sep, member = url.partition("::")
    return container, member if sep else None


def _folders(names: list[str]) -> str:
    """What a zip offers a glob: its folders with the number of files directly in each."""
    count: dict[str, int] = {}
    for n in names:
        if not n.endswith("/"):
            folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
            count[folder] = count.get(folder, 0) + 1
    shown = [f"{folder} ({n} files)" for folder, n in sorted(count.items())]
    return ", ".join(shown[:30]) + (f", ... ({len(shown)} folders)" if len(shown) > 30 else "")


def _expand(urls: list[str], io: IO, what: str) -> list[str]:
    """Each glob url as its files, sorted by name; other urls as they are. Binding order is kept across urls."""
    out: list[str] = []
    for url in urls:
        try:
            out += io.expand(url)
        except ValueError as e:
            container, member = _split(url)
            if member is None or container.endswith("/"):
                raise
            raise ValueError(f"{what}: {e}; the zip has {_folders(io.list(container))}") from e
    if not out:
        raise ValueError(f"{what}: no urls")
    if len(set(out)) != len(out):
        raise ValueError(f"{what}: the urls (after glob expansion) name the same file twice")
    return out


def _stem(url: str) -> str:
    """The file's name without its directories and its last extension."""
    name = url.rsplit("::", 1)[-1].rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[0] if "." in name[1:] else name


def _paired(urls: list[str], others: list[str]) -> list[str]:
    """`urls` in the order of `others`: for each k the file whose stem is the stem of others[k]."""
    mine: dict[str, str] = {}
    for url in urls:
        if _stem(url) in mine:
            raise ValueError(f"urls: {mine[_stem(url)]} and {url} have the same stem {_stem(url)!r}, so stems do "
                             "not pair files one to one")
        mine[_stem(url)] = url
    theirs = [_stem(u) for u in others]
    missing = [s for s in theirs if s not in mine]
    extra = sorted(set(mine) - set(theirs))
    if missing or extra or len(set(theirs)) != len(theirs):
        raise ValueError("the stems (file names without folders and extension) of urls and of params.pair_urls do "
                         f"not pair one to one: {len(theirs)} files in pair_urls ({len(set(theirs))} stems, e.g. "
                         f"{theirs[:3]}), {len(mine)} here (e.g. {sorted(mine)[:3]}); {len(missing)} of pair_urls "
                         f"have no file here (first {missing[:3]}), {len(extra)} here have none in pair_urls "
                         f"(first {extra[:3]})")
    return [mine[s] for s in theirs]


def _count(params: dict, key: str, default: int) -> int:
    v = params.get(key, default)
    if not isinstance(v, int) or isinstance(v, bool) or v < 0:
        raise ValueError(f"params.{key} must be a whole number of pixels, 0 or more, got {v!r}")
    return v


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    urls = _expand(list(src.urls), io, "urls")
    pair = params.get("pair_urls")
    if pair is not None:
        if not isinstance(pair, list) or not pair or not all(isinstance(u, str) for u in pair):
            raise ValueError(f"params.pair_urls must be a list of urls, got {pair!r}")
        urls = _paired(urls, _expand(pair, io, "params.pair_urls"))
    canvas = params.get("canvas", 0)
    if not isinstance(canvas, int) or isinstance(canvas, bool) or not 0 <= canvas <= 255:
        raise ValueError(f"params.canvas must be the stored value (0..255) of the pixels no curve is drawn on, got "
                         f"{canvas!r}")
    values = params.get("curve_values")
    if (not isinstance(values, list) or not values
            or not all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 255 for v in values)
            or canvas in values):
        # The open fails either way, so the first file is read to say what it offers.
        stored = _stored(_samples(io, urls[0], None))
        raise ValueError(f"params.curve_values must list the stored values (0..255) of the curves, without "
                         f"params.canvas ({canvas}); got {values!r}. {urls[0]} stores {stored} (value: pixels): "
                         "the canvas is the value nearly every pixel has, the curves are the others. Another file "
                         "may store a further value; a read of it then raises with that file's values")
    try:
        with io.open(urls[0]) as fh:
            head = fh.read(26)
    except NeedsFetch:
        head = _bytes(io, urls[0])[:26]
    fill = (list(values), canvas, _count(params, "max_gap", 0), _count(params, "max_spur", MAX_SPUR))
    return _Mask(io, urls, _header(head, urls[0]), fill)
