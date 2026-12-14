"""Outline drawings with one colour per object, one 8-bit RGB PNG per z plane (`zyx`), from zip members chosen by
glob (or an HTTP directory glob, or plain PNG urls): on black, every object of a file is drawn as one closed curve
about a pixel wide in a colour of its own, the colours belonging to the objects of one file and not to classes.
Where objects overlap their curves cross, and a pixel that two curves share shows the colour drawn last.

Each file is read as filled instance ids, never as its R, G, B samples: the file's colours besides black are
numbered 1..n in the order of (r, g, b), and an object is the pixels of its colour and what they enclose. The
pixels of a curve that another curve hides are found among the other curves' pixels: the curve is grown into them
a step at a time until it encloses. The image border closes a curve that it cuts. A pixel that several objects
enclose gets the id of the smallest of them (`overlap`).

`open_array` expands the urls and reads the first file's PNG header; `read` fetches and decodes the file of each
plane it is asked for, whole: what a curve encloses is not known from a part of it.
"""
import struct

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33                   # a PNG's signature (8) and its IHDR chunk (length 4, type 4, data 13, CRC 4)
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}      # IHDR colour types
MAX_IDS = 255               # the ids are uint8: a drawing with more colours is not one curve per object
SHOWN = 12                  # colours named in an error
OVERLAP = ("smallest", "background")
BRIDGE = 16                 # the most steps a curve is grown into the pixels of other curves (hidden runs up to 32)
CLOSED = 0.8                # a curve encloses when this share of its pixels lies beside what it encloses
THICK = 0.25                # a drawing's lines are thin: at most this share of its pixels lies within colour
NEAR = 0.9                  # of a curve that never does: the fewest steps that reach this share of its best


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _folders(names: list[str]) -> str:
    """What a zip offers a glob: its folders with the number of files directly in each, for an error message."""
    count: dict[str, int] = {}
    for n in names:
        if not n.endswith("/"):
            folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
            count[folder] = count.get(folder, 0) + 1
    shown = [f"{folder} ({n} files)" for folder, n in sorted(count.items())]
    return ", ".join(shown[:30]) + (f", ... ({len(shown)} folders)" if len(shown) > 30 else "")


def _expand(url: str, io: IO) -> list[str]:
    """The files a url stands for (`io.expand`); a zip glob that matches nothing says what the zip holds."""
    try:
        return io.expand(url)
    except ValueError as e:
        container, member = _split(url)
        if member is None or container.endswith("/"):
            raise
        raise ValueError(f"{e}; the zip has {_folders(io.list(container))}") from e


def _rgb(key: int) -> str:
    return f"[{key >> 16}, {key >> 8 & 255}, {key & 255}]"


def _header(head: bytes, url: str) -> tuple[int, int]:
    """(height, width) from the first HEAD bytes of an 8-bit RGB PNG; other files raise."""
    if head[:8] != PNG:
        raise ValueError(f"{url} is not a PNG (starts {head[:8]!r})")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{url}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind != 2 or depth != 8:
        raise ValueError(f"{url}: a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG; this snippet reads "
                         "8 bit RGB drawings, one outline colour per object on black. A grey or palette drawing "
                         "is for a reader of grey or palette PNGs")
    return height, width


def _grown(m: np.ndarray) -> np.ndarray:
    """`m` and the pixels that touch it by an edge or a corner."""
    g = m.copy()
    g[1:] |= m[:-1]
    g[:-1] |= m[1:]
    h = g.copy()
    h[:, 1:] |= g[:, :-1]
    h[:, :-1] |= g[:, 1:]
    return h


def _outside(free: np.ndarray, sides: tuple[bool, bool, bool, bool]) -> np.ndarray:
    """The free pixels of a window that a walk by edges reaches from its top, bottom, left and right edge, each
    only where `sides` says so: an edge that is the image border is no way out."""
    seen = np.zeros_like(free)
    if sides[0]:
        seen[0] = free[0]
    if sides[1]:
        seen[-1] = free[-1]
    if sides[2]:
        seen[:, 0] = free[:, 0]
    if sides[3]:
        seen[:, -1] = free[:, -1]
    count = int(seen.sum())
    while True:
        more = seen.copy()
        more[1:] |= seen[:-1]
        more[:-1] |= seen[1:]
        more[:, 1:] |= seen[:, :-1]
        more[:, :-1] |= seen[:, 1:]
        more &= free
        n = int(more.sum())
        if n == count:
            return more
        seen, count = more, n


def _object(ids: np.ndarray, i: int, box: tuple[int, int, int, int]) -> tuple[int, int, np.ndarray]:
    """Object `i` of a plane of curve ids (0 black, 1..n the colours): (y, x, mask), the mask placed at y, x.

    The mask is the curve's pixels, what they enclose, and the pixels of other curves through which the curve was
    closed where they lie beside what it encloses. A curve pixel on the image's outermost row or column counts
    only beside what the curve encloses: a line along the border is a curve that left the image, drawn at its
    edge. `box` is the curve's bounding box (y0, y1, x0, x1, ends exclusive)."""
    height, width = ids.shape
    reach = BRIDGE + 2          # so that no grown curve reaches a window edge inside the image
    y0, y1 = max(box[0] - reach, 0), min(box[1] + reach, height)
    x0, x1 = max(box[2] - reach, 0), min(box[3] + reach, width)
    part = ids[y0:y1, x0:x1]
    curve = part == i
    others = (part != 0) & ~curve
    size = int(curve.sum())
    barrier = curve
    touches = bool((_grown(curve) & others).any())      # no other curve beside it: no pixel of it is hidden
    tried: list[tuple[int, np.ndarray, np.ndarray]] = []
    for steps in range(BRIDGE + 1):
        if steps:
            wider = barrier | (_grown(barrier) & others)
            if (wider == barrier).all():
                break
            barrier = wider
        # the window this many steps need: the box and steps + 2 pixels around it, inside the image
        a, b = max(box[0] - steps - 2, 0) - y0, min(box[1] + steps + 2, height) - y0
        c, d = max(box[2] - steps - 2, 0) - x0, min(box[3] + steps + 2, width) - x0
        free = ~barrier[a:b, c:d]
        out = _outside(free, (a + y0 > 0, b + y0 < height, c + x0 > 0, d + x0 < width))
        inside = np.zeros_like(curve)
        inside[a:b, c:d] = free & ~out
        beside = int((_grown(inside) & curve).sum())
        tried.append((beside, inside, barrier))
        if beside >= CLOSED * size or not touches:
            break
    beside, inside, barrier = tried[-1]
    if beside < CLOSED * size:      # it never enclosed (a sliver, a line, a piece of a curve): the fewest steps
        best = max(t[0] for t in tried)
        beside, inside, barrier = next(t for t in tried if t[0] >= NEAR * best)
    edge = np.zeros_like(curve)     # the image's outermost rows and columns, where the window has them
    edge[:1], edge[-1:] = y0 == 0, y1 == height
    edge[:, :1] |= x0 == 0
    edge[:, -1:] |= x1 == width
    mask = inside | (barrier & _grown(inside)) | (curve & ~edge)
    return y0, x0, mask


def _filled(ids: np.ndarray, count: int, overlap: str) -> np.ndarray:
    """A plane of curve ids as filled ids: every object filled, the smaller painted over the larger."""
    height, width = ids.shape
    objects: list[tuple[int, int, int, int, np.ndarray]] = []
    for i in range(1, count + 1):
        ys, xs = np.nonzero(ids == i)
        y, x, mask = _object(ids, i, (int(ys.min()), int(ys.max()) + 1, int(xs.min()), int(xs.max()) + 1))
        objects.append((-int(mask.sum()), i, y, x, mask))
    out = np.zeros((height, width), np.uint8)
    cover = np.zeros((height, width), np.uint8) if overlap == "background" else None
    for _, i, y, x, mask in sorted(objects, key=lambda o: o[:2]):   # the largest first, of equals the lower id
        h, w = mask.shape
        out[y:y + h, x:x + w][mask] = i
        if cover is not None:
            cover[y:y + h, x:x + w] += mask
    if cover is not None:
        out[cover > 1] = 0
    return out


class _Planes:
    """One PNG per z plane, as ids. The last file read is kept, so the patches of one plane cost one reading."""
    axes = "zyx"
    dtype = np.dtype(np.uint8)
    access = "plane"            # one file per z plane: any region of it costs the whole file and its filling
    voxel_size_nm = None        # a PNG's pHYs chunk is a print resolution, not a pixel size

    def __init__(self, io: IO, urls: list[str], overlap: str):
        self._io, self._urls, self._overlap = io, urls, overlap
        self.shape = (len(urls), *_header(self._bytes(0, HEAD), urls[0]))
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._urls))[z])[idx].copy()   # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._urls))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[idx].shape), self.dtype)
        return np.stack(planes)

    def _bytes(self, k: int, n: int = -1) -> bytes:
        """The first n bytes of file k (all of it by default): by range where the file can be read so (a stored
        member, a plain url), else from the staged file (a deflated member, a server without Range)."""
        try:
            with self._io.open(self._urls[k]) as fh:
                return fh.read(n)
        except NeedsFetch:
            with open(self._io.fetch(self._urls[k]), "rb") as fh:
                return fh.read(n)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._ids(k))
        return self._last[1]

    def _ids(self, k: int) -> np.ndarray:
        """File k as (Y, X) ids: 0 where no object is, 1..n in the objects of its colours in (r, g, b) order."""
        url = self._urls[k]
        data = self._bytes(k)
        height, width = _header(data[:HEAD], url)
        if (height, width) != self.shape[1:]:
            raise ValueError(f"{url} is {height}x{width} (height x width), but the planes of the array are "
                             f"{self.shape[1]}x{self.shape[2]}, the size of its first file {self._urls[0]}; an "
                             "array has one shape, so files of another size belong to another array (a glob that "
                             "matches only files of one size)")
        try:
            a = np.asarray(imagecodecs.png_decode(data))
        except imagecodecs.PngError as e:
            raise ValueError(f"{url}: the PNG does not decode: {e}") from e
        if a.shape == (height, width, 4) and a.dtype == np.uint8:      # a tRNS chunk: the decoder adds alpha
            clear = int((a[..., 3] != 255).sum())
            if clear:
                raise ValueError(f"{url}: {clear} of the {height * width} pixels are not opaque (a tRNS chunk), "
                                 "so the drawing is not its colours alone; this snippet reads opaque drawings")
            a = a[..., :3]
        if a.shape != (height, width, 3) or a.dtype != np.uint8:
            raise ValueError(f"{url}: an 8 bit RGB PNG of {height}x{width} decoded to {a.dtype} {a.shape}, which "
                             "is not what its header says")
        keys = a[..., 0].astype(np.uint32) << 16 | a[..., 1].astype(np.uint32) << 8 | a[..., 2]
        colours, where, pixels = np.unique(keys, return_inverse=True, return_counts=True)
        objects = len(colours) - 1
        if colours[0] != 0 or objects > MAX_IDS:
            order = np.argsort(-pixels, kind="stable")[:SHOWN]
            most = ", ".join(f"{_rgb(int(colours[i]))} on {int(pixels[i])} pixels" for i in order)
            most += f", ... ({len(colours)} colours)" if len(colours) > SHOWN else ""
            if colours[0] != 0:
                raise ValueError(f"{url}: no pixel is black [0, 0, 0], the colour on which this snippet's drawings "
                                 f"are made. The file's colours, the most frequent first: {most}. A drawing on "
                                 "another colour, or a picture, is not read by this snippet and no param makes it")
            raise ValueError(f"{url}: {objects} colours besides black, more than the {MAX_IDS} outlines one "
                             f"drawing may hold. The most frequent of its colours: {most}. Every colour is one "
                             "object here, so a file with in-between colours along its lines (anti-aliasing, "
                             "JPEG), a grey image saved as RGB or a photograph is not such a drawing, and no "
                             "param reads it as one")
        ids = where.reshape(height, width).astype(np.uint8)
        drawn = ids != 0
        within = drawn[1:-1, 1:-1] & drawn[:-2, 1:-1] & drawn[2:, 1:-1] & drawn[1:-1, :-2] & drawn[1:-1, 2:]
        thick, lines = int(within.sum()), int(drawn.sum())
        if thick > THICK * lines:
            raise ValueError(f"{url}: {thick} of the {lines} pixels that are not black have a pixel that is not "
                             f"black on each of their four sides, more than {THICK:.0%} of them, so the file's "
                             "colours are areas and not lines about a pixel wide. A mask of filled objects is "
                             "read as its colours, and a picture is no label: neither is for this snippet")
        return _filled(ids, objects, self._overlap)


def open_array(src: Source, io: IO) -> Array:
    overlap = src.params.get("overlap", OVERLAP[0])
    if overlap not in OVERLAP:
        raise ValueError(f"params.overlap must be one of {', '.join(OVERLAP)} (absent: {OVERLAP[0]}): what a pixel "
                         "that several objects enclose becomes, the id of the smallest of them or 0; got "
                         f"{overlap!r}")
    if not src.urls:
        raise ValueError("the binding gives no url")
    urls = [u for url in src.urls for u in _expand(url, io)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return _Planes(io, urls, overlap)
