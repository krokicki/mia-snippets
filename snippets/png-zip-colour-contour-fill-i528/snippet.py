"""Object contours drawn in colours and cropped at the image border, read as filled instance ids: 8-bit RGB
PNGs, black, on which every object is outlined by a line one pixel wide in a colour of its own, one file per z
plane (`zyx`), from zip members chosen by glob (or plain PNG urls). Each plane is read as `uint16` instance ids
on the file's own grid, never as its R, G, B samples and never as the lines alone.

What a file holds. Each colour other than black `[0, 0, 0]` is one object: its contour, drawn once. Contours
were drawn one after another, so where two meet the later one hides the pixels of the earlier: a contour
arrives in pieces, broken by one pixel where another crosses it and by a longer stretch where another runs
along it. The picture was cut out of a larger one: a contour that the image border cuts stops there and is not
drawn along the border, so an object that reaches a pixel or two into the image is a short line on the
outermost row or column.

How a contour is closed. A contour that encloses an area as it stands is taken as it is. Otherwise its pieces
(pixels of the colour that touch by an edge or a corner) each have two ends, and ends are joined in pairs, the
joint that hides the fewest pixels first:

1. ends of different pieces, through pixels of other colours only, by a path of at most `max_gap` pixels: the
   pixels under which a missing stretch can lie. This strings the pieces into chains.
2. the ends still open, through pixels of other colours and round the outside of the image (a ring one pixel
   wide about the picture, which costs nothing): a contour that the border cuts is closed outside the image,
   also where its last pixels before the border lie under another colour. The two ends of one chain are joined
   only as the last joint, so the pieces of a colour become one closed contour, never several.

No joint crosses black pixels inside the image: nothing is bridged that the file does not explain. The object
is the contour, the pixels of its joints inside the image and everything they enclose (what cannot be reached
from outside by steps up, down, left and right); an object too thin to enclose anything is its line.

What is not guessed. A colour whose ends cannot all be joined raises at `read`, with its pixels, pieces and
open ends, unless it has at most `skip_unclosed_px` pixels: such a colour is left out, as background. A single
piece closes on itself through other colours only when the hidden stretch is under half its length.

Where objects overlap. The objects lie over each other and their contours cross, but a pixel holds one id: it
gets the id of the smallest object (by filled area; of equal ones, the higher id) that covers it, so a small
object inside or across a larger one stays whole and the larger one loses that part. An object that smaller
ones cover completely has no pixel.

Ids run from 1 in the order in which a row by row reading of the file first meets each colour, over the
colours that are kept; they are unique within a plane and say nothing across planes. Planes are the files in
the order of the urls, a glob's files sorted by name.

`open_array` expands the urls and reads the first file's PNG header; `read` fetches and decodes the files of
the planes it is asked for, whole, since an object's pixels depend on its whole contour.
"""
import heapq
import struct

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33                   # a PNG's signature (8) and its IHDR chunk (length 4, type 4, data 13, CRC 4)
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}      # IHDR colour types
MAX_IDS = 65535             # ids are uint16
MAX_GAP = 32                # params.max_gap by default: pixels of other colours that one joint may run through
SHOWN = 8                   # colours that an error describes
FRAME = 1 << 24             # the value of the ring put around a picture: outside the image, no 24-bit colour
NEAR = ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (-1, 1), (1, -1), (1, 1))

Pixel = tuple[int, int]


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
                         "8 bit RGB drawings in which each object's contour has a colour of its own. A grey or "
                         "palette file stores values, not colours, and an alpha sample is not something this "
                         "snippet reads")
    return height, width


def _rgb(key: int) -> str:
    return f"[{key >> 16}, {key >> 8 & 255}, {key & 255}]"


def _pieces(pixels: list[Pixel]) -> list[list[Pixel]]:
    """The pixels (sorted) as pieces: sets that hang together by edges or corners, in the order of their first
    pixel."""
    left = set(pixels)
    pieces = []
    for start in pixels:
        if start not in left:
            continue
        left.discard(start)
        piece = [start]
        for y, x in piece:              # grows while it is walked
            for dy, dx in NEAR:
                q = (y + dy, x + dx)
                if q in left:
                    left.discard(q)
                    piece.append(q)
        pieces.append(piece)
    return pieces


def _furthest(piece: set[Pixel], start: Pixel) -> tuple[Pixel, int]:
    """The pixel of the piece that is the most steps from start, walking within the piece, and how many."""
    steps = {start: 0}
    queue = [start]
    for p in queue:
        for dy, dx in NEAR:
            q = (p[0] + dy, p[1] + dx)
            if q in piece and q not in steps:
                steps[q] = steps[p] + 1
                queue.append(q)
    return queue[-1], steps[queue[-1]]


def _spread(out: np.ndarray, free: np.ndarray) -> np.ndarray:
    """`out` spread along the rows: every run of free pixels that holds a pixel of `out`. The first and last
    columns are free and in `out`, so a run that continues into the next row changes nothing."""
    f = free.ravel()
    start = f.copy()
    start[1:] &= ~f[:-1]
    run = np.cumsum(start) - 1
    hit = np.zeros(int(run[-1]) + 1, bool)
    hit[run[out.ravel() & f]] = True
    return (f & hit[run]).reshape(free.shape)


def _enclosed(contour: np.ndarray) -> np.ndarray:
    """The pixels that the contour cuts off from the outside of its array: those not on it that no walk of
    steps up, down, left and right reaches from beyond the array's edge."""
    free = ~np.pad(contour, 1)
    out = np.zeros(free.shape, bool)
    out[0] = out[-1] = out[:, 0] = out[:, -1] = True
    count = -1
    while count != (count := int(np.count_nonzero(out))):
        out = _spread(out, free)
        out = np.ascontiguousarray(_spread(np.ascontiguousarray(out.T), np.ascontiguousarray(free.T)).T)
    return (free & ~out)[1:-1, 1:-1]


def _grown(mask: np.ndarray) -> np.ndarray:
    """The mask and every pixel that touches it by an edge or a corner."""
    p = np.pad(mask, 1)
    h, w = mask.shape
    out = np.zeros_like(mask)
    for dy in (0, 1, 2):
        for dx in (0, 1, 2):
            out |= p[dy:dy + h, dx:dx + w]
    return out


def _filled(own: np.ndarray, contour: np.ndarray, frame: np.ndarray, whole: bool) -> np.ndarray | None:
    """The object of a contour (the colour's pixels `own` and its joints): the contour and what it encloses,
    without the ring outside the image (`frame`), or None when that is not an object. `whole`: the contour is
    the colour as it stands, which is an object when it encloses an area and at least three quarters of its
    pixels lie on the edge of that area. A contour closed by joints is one when at least three quarters of the
    colour's pixels lie on the edge of the object (they touch a pixel outside it or the ring)."""
    ys, xs = np.nonzero(contour)
    box = (slice(int(ys.min()), int(ys.max()) + 1), slice(int(xs.min()), int(xs.max()) + 1))
    inside = _enclosed(contour[box])
    filled = np.zeros(contour.shape, bool)
    filled[box] = contour[box] | inside
    filled &= ~frame
    if whole:
        if not inside.any():
            return None
        on_edge = own[box] & _grown(inside)
    else:
        on_edge = own & _grown(~filled)
    if 4 * int(np.count_nonzero(on_edge)) < 3 * int(np.count_nonzero(own)):
        return None
    return filled


def _joints(start: set[Pixel], goals: list[set[Pixel]], through: dict[Pixel, int]
            ) -> list[tuple[int, int, list[Pixel]] | None]:
    """The best path from `start` to each of `goals` over the pixels of `through`, stepping by edges and
    corners: (how many of its pixels are pixels of other colours, pixels, the path) per goal, None where there
    is none. `through` gives each pixel 1 (another colour) or 0 (the ring outside the image); the best path is
    the one with the fewest pixels of other colours and, of those, the shortest."""
    best = {p: (through[p], 1) for p in start}
    back: dict[Pixel, Pixel | None] = {p: None for p in start}
    heap = sorted((c, p) for p, c in best.items())
    while heap:
        c, p = heapq.heappop(heap)
        if c != best[p]:
            continue
        for dy, dx in NEAR:
            q = (p[0] + dy, p[1] + dx)
            if q in through and (q not in best or (c[0] + through[q], c[1] + 1) < best[q]):
                best[q], back[q] = (c[0] + through[q], c[1] + 1), p
                heapq.heappush(heap, (best[q], q))
    found: list[tuple[int, int, list[Pixel]] | None] = []
    for goal in goals:
        reached = sorted((best[p], p) for p in goal if p in best)
        if not reached:
            found.append(None)
            continue
        path = [reached[0][1]]
        while (prev := back[path[-1]]) is not None:
            path.append(prev)
        found.append((*reached[0][0], path))
    return found


class _Open(Exception):
    """A colour whose contour is not closed: (pieces, open ends as (y, x) in the crop)."""


def _object(own: np.ndarray, other: np.ndarray, frame: np.ndarray, max_gap: int) -> tuple[np.ndarray, list[int]]:
    """One colour as (filled object, the pixels of other colours under each joint made). `own`, `other`,
    `frame`: the colour's pixels, the pixels of other colours and the ring outside the image, as masks of one
    crop of the framed picture. Raises _Open."""
    filled = _filled(own, own, frame, True)
    if filled is not None:
        return filled, []
    pieces = _pieces([(int(y), int(x)) for y, x in np.argwhere(own)])
    hidden = {(int(y), int(x)): 1 for y, x in np.argwhere(other)}
    ends: list[tuple[int, Pixel, int]] = []         # (piece, end pixel, the piece's length between its ends)
    zones: list[list[Pixel]] = []
    for i, piece in enumerate(pieces):
        members = set(piece)
        first, _ = _furthest(members, piece[0])
        last, length = _furthest(members, first)
        for y, x in (first, last):
            # the end of a thick or bent stretch is not always its last pixel: a joint leaves from the end or
            # from a pixel of the piece next to it
            ends.append((i, (y, x), length))
            zones.append([(y, x)] + [q for dy, dx in NEAR if (q := (y + dy, x + dx)) in members])
    contour = own | False
    open_ends = set(range(len(ends)))
    made: list[int] = []
    chain = list(range(len(pieces)))                # of each piece: the pieces that joints have strung together

    def join(through: dict[Pixel, int], closing: bool) -> None:
        """Joins open ends in pairs over the pixels of `through`, the joint that hides the fewest pixels
        first. Ends of one chain are joined only when `closing`, and only as the last joint: the pieces of a
        colour are one contour, not several."""
        sides = {k: {q for p in zones[k] for dy, dx in NEAR if (q := (p[0] + dy, p[1] + dx)) in through}
                 for k in sorted(open_ends)}
        todo = [k for k in sides if sides[k]]
        found = []
        for n, a in enumerate(todo):
            rest = todo[n + 1:]
            for b, joint in zip(rest, _joints(sides[a], [sides[b] for b in rest], through)):
                if joint is not None and joint[0] <= max_gap:
                    found.append((joint[0], joint[1], a, b, joint[2]))
        found.sort()
        while True:
            for under, _, a, b, path in found:
                if a not in open_ends or b not in open_ends:
                    continue
                if chain[ends[a][0]] != chain[ends[b][0]]:
                    break
                # a single piece closes on itself through other colours only when it is most of the loop
                # (the hidden stretch under half its length)
                if closing and len(open_ends) == 2 and not (
                        len(pieces) == 1 and under and 2 * under >= ends[a][2]):
                    break
            else:
                return
            open_ends.difference_update((a, b))
            made.append(under)
            old, new = chain[ends[a][0]], chain[ends[b][0]]
            chain[:] = [new if c == old else c for c in chain]
            for p in path:
                contour[p] = True

    join(hidden, False)
    join(hidden | {(int(y), int(x)): 0 for y, x in np.argwhere(frame)}, True)
    filled = None if open_ends else _filled(own, contour, frame, False)
    if filled is None:
        raise _Open(len(pieces), [ends[k][1] for k in sorted(open_ends)])
    return filled, made


def _ids(packed: np.ndarray, max_gap: int, skip: int, url: str) -> np.ndarray:
    """A (Y, X) plane of 24-bit colours as uint16 instance ids."""
    height, width = packed.shape
    ys, xs = np.nonzero(packed)
    keys = packed[ys, xs]
    order = np.argsort(keys, kind="stable")         # each colour's pixels together, in reading order
    ys, xs, keys = ys[order], xs[order], keys[order]
    cuts = np.nonzero(np.diff(keys))[0] + 1
    colours = len(cuts) + 1 if len(keys) else 0
    if colours > MAX_IDS:
        raise ValueError(f"{url}: {colours} colours other than black, more than the {MAX_IDS} ids of uint16; "
                         "this does not look like a drawing of contours, one flat colour each (a photograph, "
                         "or lines with blended edges?)")
    framed = np.pad(packed, 1, constant_values=FRAME)       # pixel (y, x) of the image is framed[y + 1, x + 1]
    pad = max_gap + 2
    objects = []                # (first pixel in reading order, colour, crop origin in framed, filled crop)
    unclosed = []               # (colour, pixels, pieces, open ends in the image)
    for yy, xx in zip(np.split(ys, cuts), np.split(xs, cuts)) if colours else ():
        key = int(packed[yy[0], xx[0]])
        y0, y1 = max(int(yy.min()) + 1 - pad, 0), min(int(yy.max()) + 2 + pad, height + 2)
        x0, x1 = max(int(xx.min()) + 1 - pad, 0), min(int(xx.max()) + 2 + pad, width + 2)
        crop = framed[y0:y1, x0:x1]
        own, frame = crop == key, crop == FRAME
        try:
            filled, _ = _object(own, (crop != 0) & ~own & ~frame, frame, max_gap)
        except _Open as e:
            pieces, ends = e.args
            if len(yy) > skip:
                unclosed.append((key, len(yy), pieces, [(y + y0 - 1, x + x0 - 1) for y, x in ends]))
            continue
        objects.append((int(yy[0]) * width + int(xx[0]), key, (y0, x0), filled))
    if unclosed:
        shown = [f"{_rgb(key)}: {n} px in {pieces} piece{'s' if pieces > 1 else ''}, open ends (y, x) "
                 + (", ".join(f"({y}, {x})" for y, x in ends[:6]) or "none")
                 for key, n, pieces, ends in sorted(unclosed, key=lambda u: u[1])[:SHOWN]]
        # what the choice is comes first: a report may keep only the start of an error
        raise ValueError(f"{url}: {len(unclosed)} of the {colours} colours do not close to a contour, the "
                         f"largest of {max(u[1] for u in unclosed)} px, the smallest first: " + " | ".join(shown)
                         + (f" | and {len(unclosed) - len(shown)} more" if len(unclosed) > len(shown) else "")
                         + f". params.skip_unclosed_px (now {skip}) leaves out, as background, the colours of "
                         "at most that many pixels that do not close (strokes that outline nothing); "
                         f"params.max_gap (now {max_gap}) is the longest stretch of a contour that may lie "
                         "hidden under other colours. An end that neither reaches is one that black pixels "
                         "inside the image part from the rest of its contour, which this snippet does not "
                         "bridge")
    objects.sort()                                  # ids in reading order of each colour's first pixel
    ids = np.zeros(framed.shape, np.uint16)
    area = [int(np.count_nonzero(o[3])) for o in objects]
    for k in sorted(range(len(objects)), key=lambda k: (-area[k], k)):      # the smallest painted last
        (y0, x0), filled = objects[k][2:]
        ids[y0:y0 + filled.shape[0], x0:x0 + filled.shape[1]][filled] = k + 1
    return ids[1:-1, 1:-1]


class _Planes:
    """One contour PNG per z plane. The last file read is kept as ids, so the patches of one plane cost one
    file."""
    axes = "zyx"
    dtype = np.dtype("uint16")
    access = "plane"            # one file per z plane: any region of it costs fetching and decoding the file
    voxel_size_nm = None        # a PNG's pHYs chunk is a print resolution, not a pixel size

    def __init__(self, io: IO, urls: list[str], max_gap: int, skip: int):
        self._io, self._urls, self._max_gap, self._skip = io, urls, max_gap, skip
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
            self._last = (k, self._read(k))
        return self._last[1]

    def _read(self, k: int) -> np.ndarray:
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
        packed = a[..., 0].astype(np.uint32) << 16 | a[..., 1].astype(np.uint32) << 8 | a[..., 2]
        return _ids(packed, self._max_gap, self._skip, url)


def _count(params: dict, name: str, default: int, least: int, meaning: str) -> int:
    value = params.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < least:
        raise ValueError(f"params.{name} must be an integer of at least {least} ({meaning}; {default} when "
                         f"absent), got {value!r}")
    return value


def open_array(src: Source, io: IO) -> Array:
    max_gap = _count(src.params, "max_gap", MAX_GAP, 1, "the most pixels of one joint of a contour that may lie "
                     "hidden under the contours of other objects")
    skip = _count(src.params, "skip_unclosed_px", 0, 0, "a colour that does not close to a contour and has at "
                  "most this many pixels is left out as background instead of raising")
    if max_gap > 512:
        raise ValueError(f"params.max_gap {max_gap} is more than 512 pixels: a stretch that long is not a gap "
                         "of a contour")
    if not src.urls:
        raise ValueError("the binding gives no url")
    urls = [u for url in src.urls for u in _expand(url, io)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return _Planes(io, urls, max_gap, skip)
