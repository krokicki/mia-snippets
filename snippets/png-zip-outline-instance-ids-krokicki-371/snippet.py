"""Instance outlines drawn in colours: 8-bit RGB PNGs in which every object is drawn as an unfilled outline, one
pixel wide, in a colour of its own on black, the colours chosen file by file; one file per z plane (`zyx`), from
zip members chosen by glob (or plain PNG urls). Each plane is read as integer instance ids (`uint16`), never as
its R, G, B samples, and every outline is filled: a plane holds objects, not lines.

A file is one flat picture, so where two outlines cross or run along each other the one drawn later hides the
pixels of the other, which is then no longer closed. The ids are made per file, from the file alone:

- black `[0, 0, 0]` is 0, the background; every other colour is one object;
- an outline's loose ends are joined over the pixels of the outlines that hide it, the shortest way first, and
  its pieces are joined to one another before the ring is closed;
- the object is its outline, the hidden pixels found for it and every pixel they enclose (an outline that
  reaches the edge of the image may be closed by that edge);
- objects are painted largest first, so that a pixel inside several objects has the id of the smallest;
- ids run from 1 in the order in which a row by row reading first meets each colour, so they are unique within
  a plane and say nothing across planes.

`open_array` expands the urls and reads the first file's PNG header; `read` fetches and decodes the files of the
planes it is asked for, whole, since an id depends on every pixel of its file.
"""
import struct

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33                   # a PNG's signature (8) and its IHDR chunk (length 4, type 4, data 13, CRC 4)
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}      # IHDR colour types
MAX_IDS = 65535             # ids are uint16
DRAWN = 4                   # a picture with more than 1 pixel in DRAWN that is not black is not outlines on black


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


def _header(head: bytes, url: str) -> tuple[int, int]:
    """(height, width) from the first HEAD bytes of an 8-bit RGB PNG; any other file raises, saying what it is."""
    if head[:8] != PNG:
        raise ValueError(f"{url} is not a PNG (starts {head[:8]!r})")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{url}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind != 2 or depth != 8:
        raise ValueError(f"{url}: a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG; this snippet reads "
                         "8 bit RGB pictures in which each object is outlined in a colour of its own. A grey or "
                         "palette mask stores its ids as its values, and an alpha sample is not something this "
                         "snippet reads")
    return height, width


def _hidden(pixels: list[int], colour: int, drawn: dict[int, int], ring: tuple[int, ...], row: int) -> list[int]:
    """The pixels of other outlines under which the outline of `colour` is taken to go on: the ways that join
    its loose ends. `drawn` gives the colour of every pixel that is not black, by `y * row + x`; `ring` are the
    steps to a pixel's 8 neighbours, in order round it.

    A loose end is a pixel of the outline whose neighbours of its own colour lie on one side of it (at most two,
    next to each other), or that has none (it is then loose on both sides). From every loose end the pixels of
    other colours are searched, breadth first and by 8 neighbours, for the nearest other loose end, and the
    shortest ways are taken first, each end once. Ends of different pieces of the outline are joined first and
    the ring is closed last, so that a short piece between two crossings is not joined to itself."""
    loose: dict[int, int] = {}                  # a loose end -> how many ways it still takes
    for i in pixels:
        own = [drawn.get(i + d) == colour for d in ring]
        if not any(own):
            loose[i] = 2
        elif sum(own) <= 2 and sum(own[k] and not own[k - 1] for k in range(8)) == 1:
            loose[i] = 1
    if not loose:
        return []
    piece: dict[int, int] = {}                  # a pixel -> the first pixel of its piece of the outline
    for i in pixels:
        if i not in piece:
            piece[i] = i
            stack = [i]
            while stack:
                j = stack.pop()
                for d in ring:
                    if j + d not in piece and drawn.get(j + d) == colour:
                        piece[j + d] = i
                        stack.append(j + d)
    joined_to: dict[int, int] = {}              # pieces that a way has joined: union-find, the smaller the root

    def root(p: int) -> int:
        while p in joined_to:
            p = joined_to[p]
        return p

    def nearest(end: int, closing: bool) -> list[tuple[int, int, int, tuple[int, ...]]]:
        """(steps, end, end, way) to the loose ends found nearest to `end` over pixels of other colours."""
        before: dict[int, int | None] = {}
        front = []
        for d in ring:
            if drawn.get(end + d, colour) != colour:
                before[end + d] = None
                front.append(end + d)
        found = []
        steps = 1
        while front and not found:
            following = []
            for i in front:
                for d in ring:
                    j = i + d
                    if j in loose:
                        apart = max(abs(j // row - end // row), abs(j % row - end % row)) >= 2
                        if j != end and loose[j] and (apart if closing else root(piece[j]) != root(piece[end])):
                            way, k = [], i
                            while k is not None:
                                way.append(k)
                                k = before[k]
                            found.append((steps, min(end, j), max(end, j), tuple(way)))
                    elif j not in before and drawn.get(j, colour) != colour:
                        before[j] = i
                        following.append(j)
            front = following
            steps += 1
        return found

    joined: set[tuple[int, int]] = set()
    hidden: list[int] = []
    for closing in (False, True):
        while True:
            found = [f for end in loose if loose[end] for f in nearest(end, closing)]
            before = len(joined)
            for _, a, b, way in sorted(found):
                if (a, b) in joined or not (loose[a] and loose[b]):
                    continue
                ra, rb = root(piece[a]), root(piece[b])
                if ra != rb:
                    joined_to[max(ra, rb)] = min(ra, rb)
                elif not closing:
                    continue
                loose[a] -= 1
                loose[b] -= 1
                joined.add((a, b))
                hidden += way
            if len(joined) == before:
                break
    return hidden


def _regions(free: np.ndarray) -> tuple[np.ndarray, int]:
    """The 4-connected regions of a boolean (Y, X) mask: (the region number of every pixel, from 1, and 0 where
    the mask is False; the number of regions). The mask is cut into runs, a row's stretches of True, and runs
    that touch in neighbouring rows are joined (union-find), so the work grows with the runs, not the pixels."""
    start = free.copy()
    start[:, 1:] &= ~free[:, :-1]
    n = int(np.count_nonzero(start))
    if n == 0:
        return np.zeros(free.shape, np.int64), 0
    run = np.cumsum(start.ravel(), dtype=np.int64).reshape(free.shape) - 1       # of every pixel that is free
    both = free[1:] & free[:-1]
    parent = list(range(n))
    for upper, lower in (divmod(j, n) for j in np.unique(run[:-1][both] * n + run[1:][both]).tolist()):
        while parent[upper] != upper:
            parent[upper] = upper = parent[parent[upper]]
        while parent[lower] != lower:
            parent[lower] = lower = parent[parent[lower]]
        if upper != lower:
            parent[max(upper, lower)] = min(upper, lower)
    to = np.asarray(parent, np.int64)
    while True:                 # every run to its root
        up = to[to]
        if np.array_equal(up, to):
            break
        to = up
    first, number = np.unique(to, return_inverse=True)
    return np.where(free, (number.reshape(-1) + 1)[run], 0), len(first)


def _filled(line: np.ndarray, top: bool, bottom: bool, left: bool, right: bool) -> np.ndarray:
    """A closed line with what it encloses: `line` (a boolean box that the line just fits) and every pixel of
    the box that cannot be reached from outside it by steps over edges without crossing the line. A side of the
    box that is a side of the image (`top`, `bottom`, `left`, `right`) is not a way in: the image's edge closes
    a line that ends on it."""
    pad = ((0 if top else 1, 0 if bottom else 1), (0 if left else 1, 0 if right else 1))
    free = np.pad(~line, pad, constant_values=True)
    around = np.pad(np.zeros(line.shape, bool), pad, constant_values=True)
    region, n = _regions(free)
    outside = np.zeros(n + 1, bool)
    outside[region[around]] = True
    inside = ~outside[region]                   # the line itself is region 0, which is never outside
    return inside[pad[0][0]:pad[0][0] + line.shape[0], pad[1][0]:pad[1][0] + line.shape[1]]


def _objects(packed: np.ndarray, url: str) -> np.ndarray:
    """A (Y, X) plane of 24-bit colours as uint16 instance ids: every colour other than 0 an outline, filled."""
    height, width = packed.shape
    ys, xs = np.nonzero(packed)                 # row by row
    if len(ys) * DRAWN > packed.size:
        raise ValueError(f"{url}: {len(ys)} of the {packed.size} pixels are not black; this is not a picture of "
                         "outlines drawn on black (outlines drawn over the image they mark, or filled masks, "
                         "belong to another reader)")
    colours = packed[ys, xs]
    keys, first = np.unique(colours, return_index=True)
    if len(keys) > MAX_IDS:
        raise ValueError(f"{url}: {len(keys)} colours other than black, more than the {MAX_IDS} ids of uint16; "
                         "this does not look like a picture in which each object has one flat colour")
    ident = {int(key): n + 1 for n, key in enumerate(keys[np.argsort(first)].tolist())}
    row = width + 2                             # a pixel is y * row + x + 1: no neighbour wraps round a row
    ring = (-row - 1, -row, -row + 1, 1, row + 1, row, row - 1, -1)
    at = (ys * row + xs + 1).tolist()
    drawn = dict(zip(at, colours.tolist()))
    pixels: dict[int, list[int]] = {}
    for i, colour in drawn.items():
        pixels.setdefault(colour, []).append(i)
    objects = []
    for colour, own in pixels.items():
        line = np.asarray(own + _hidden(own, colour, drawn, ring, row), np.int64)
        y, x = line // row, line % row - 1
        y0, y1, x0, x1 = int(y.min()), int(y.max()), int(x.min()), int(x.max())
        box = np.zeros((y1 - y0 + 1, x1 - x0 + 1), bool)
        box[y - y0, x - x0] = True
        box = _filled(box, y0 == 0, y1 == height - 1, x0 == 0, x1 == width - 1)
        objects.append((-int(np.count_nonzero(box)), ident[colour], y0, x0, box))
    ids = np.zeros(packed.shape, np.uint16)
    for _, number, y0, x0, box in sorted(objects, key=lambda o: o[:2]):         # largest first, smallest on top
        ids[y0:y0 + box.shape[0], x0:x0 + box.shape[1]][box] = number
    return ids


class _Planes:
    """One outline PNG per z plane. The last file read is kept as ids, so the patches of one plane cost one file."""
    axes = "zyx"
    dtype = np.dtype("uint16")
    access = "plane"            # one file per z plane: any region of it costs fetching and decoding the file
    voxel_size_nm = None        # a PNG's pHYs chunk is a print resolution, not a pixel size

    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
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
        """File k as (Y, X) instance ids, checked against the first file."""
        url = self._urls[k]
        data = self._bytes(k)
        height, width = _header(data[:HEAD], url)
        if (height, width) != self.shape[1:]:
            raise ValueError(f"{url} is {height}x{width} (height x width), but the planes of the array are "
                             f"{self.shape[1]}x{self.shape[2]}, the size of its first file {self._urls[0]}; an "
                             "array has one shape. Name the files of one size as urls of their own, here and in "
                             "the array this one pairs with")
        try:
            a = np.asarray(imagecodecs.png_decode(data))
        except imagecodecs.PngError as e:
            raise ValueError(f"{url}: the PNG does not decode: {e}") from e
        if a.shape != (height, width, 3) or a.dtype != np.uint8:
            raise ValueError(f"{url}: an 8 bit RGB PNG of {height}x{width} decoded to {a.dtype} {a.shape}, which "
                             "is not what its header says (a tRNS chunk, which names a transparent colour, adds "
                             "an alpha sample that this snippet does not read)")
        return _objects(a[..., 0].astype(np.uint32) << 16 | a[..., 1].astype(np.uint32) << 8 | a[..., 2], url)


def open_array(src: Source, io: IO) -> Array:
    if not src.urls:
        raise ValueError("the binding gives no url")
    urls = [u for url in src.urls for u in _expand(url, io)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return _Planes(io, urls)
