"""Instance masks painted in colours: 8-bit RGB PNGs in which every object is filled with one flat colour on
black, the colours chosen file by file, one file per z plane (`zyx`), from zip members chosen by glob (or plain
PNG urls). Each plane is read as integer instance ids (`uint16`), never as its R, G, B samples.

A colour means nothing beyond its own file: the same colour is another object in the next file, and one file
can hold more objects than its painter had colours, so that a colour comes back for a second object elsewhere
in the picture. The ids are therefore made per file, from the file alone and with no colour table:

- black `[0, 0, 0]` is 0, the background;
- the pixels of one colour that touch, by an edge or a corner, are one piece;
- `same_colour: split` gives every piece its own id; `same_colour: merge` gives the pieces of one colour one id.
  Without the param a file in which some colour has several pieces raises at `read`, listing them, because the
  file does not say whether they are several objects or one;
- ids run from 1 in the order in which their first pixel is met reading the file row by row, so they are unique
  within a plane and say nothing across planes.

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
SAME = ("split", "merge")   # params.same_colour
MAX_IDS = 65535             # ids are uint16
SHOWN = 6                   # colours with several pieces that an error describes
PIECES = 4                  # pieces of one colour that an error describes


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
                         "8 bit RGB masks in which each object has a colour of its own. A grey or palette mask "
                         "stores its ids as its values, and an alpha sample is not something this snippet reads")
    return height, width


def _rgb(key: int) -> str:
    return f"[{key >> 16}, {key >> 8 & 255}, {key & 255}]"


def _pieces(packed: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The pieces of a (Y, X) plane of 24-bit colours: every set of pixels of one colour other than 0 that hang
    together by edges or corners. Returns (piece, colour): the piece number of every pixel, from 1 in the order
    in which a row by row reading first meets each piece and 0 on colour 0, and each piece's colour (colour[0]
    is 0).

    The plane is cut into runs, a row's stretches of one colour; runs of one colour that touch in neighbouring
    rows are joined (union-find, the earlier run the root), so the work grows with the runs, not the pixels."""
    inside = packed != 0
    start = inside.copy()
    start[:, 1:] &= packed[:, 1:] != packed[:, :-1]
    n = int(np.count_nonzero(start))
    if n == 0:
        return np.zeros(packed.shape, np.int64), np.zeros(1, np.uint32)
    run = np.cumsum(start.ravel(), dtype=np.int64).reshape(packed.shape) - 1     # of every pixel that is inside
    joins = []
    for upper, lower in (((slice(None, -1), slice(None)), (slice(1, None), slice(None))),              # above
                         ((slice(None, -1), slice(None, -1)), (slice(1, None), slice(1, None))),       # above left
                         ((slice(None, -1), slice(1, None)), (slice(1, None), slice(None, -1)))):      # above right
        same = inside[lower] & (packed[lower] == packed[upper])
        joins.append(np.unique(run[upper][same] * n + run[lower][same]))
    parent = list(range(n))
    for upper, lower in (divmod(j, n) for j in np.unique(np.concatenate(joins)).tolist()):
        while parent[upper] != upper:
            parent[upper] = upper = parent[parent[upper]]
        while parent[lower] != lower:
            parent[lower] = lower = parent[parent[lower]]
        if upper != lower:
            parent[max(upper, lower)] = min(upper, lower)
    root = np.asarray(parent, np.int64)
    while True:                 # every run to its root: the first run of its piece
        up = root[root]
        if np.array_equal(up, root):
            break
        root = up
    first, number = np.unique(root, return_inverse=True)        # roots ascend, so pieces are in reading order
    piece = np.where(inside, (number.reshape(-1) + 1)[run], 0)
    colour = np.zeros(len(first) + 1, np.uint32)
    colour[1:] = packed[start][first]
    return piece, colour


class _Planes:
    """One mask PNG per z plane. The last file read is kept as ids, so the patches of one plane cost one file."""
    axes = "zyx"
    dtype = np.dtype("uint16")
    access = "plane"            # one file per z plane: any region of it costs fetching and decoding the file
    voxel_size_nm = None        # a PNG's pHYs chunk is a print resolution, not a pixel size

    def __init__(self, io: IO, urls: list[str], same: str | None):
        self._io, self._urls, self._same = io, urls, same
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
        """File k as (Y, X) instance ids, checked against the first file and params.same_colour."""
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
        piece, colour = _pieces(packed)
        keys, first, of_piece, count = np.unique(colour[1:], return_index=True, return_inverse=True,
                                                 return_counts=True)
        ids = piece
        if len(keys) < len(colour) - 1:         # some colour has several pieces
            if self._same is None:
                raise ValueError(self._several(url, piece, colour, keys, count))
            if self._same == "merge":           # one id per colour, in the order of each colour's first piece
                rank = np.empty(len(keys), np.int64)
                rank[np.argsort(first)] = np.arange(1, len(keys) + 1)
                ids = np.concatenate(([0], rank[of_piece.reshape(-1)]))[piece]
        if int(ids.max()) > MAX_IDS:
            raise ValueError(f"{url}: {int(ids.max())} objects ({len(keys)} colours other than black), more than "
                             f"the {MAX_IDS} ids of uint16; this does not look like a mask in which each object "
                             "is filled with one flat colour (a photograph, or a mask with blended edges?)")
        return ids.astype(np.uint16)

    def _several(self, url: str, piece: np.ndarray, colour: np.ndarray, keys: np.ndarray,
                 count: np.ndarray) -> str:
        """The error for a file in which a colour has several pieces, with what the choice is judged by."""
        size = np.bincount(piece.ravel())
        shown = []
        for key in keys[count > 1][:SHOWN].tolist():
            parts = []
            for p in (np.nonzero(colour[1:] == key)[0] + 1)[:PIECES].tolist():
                ys, xs = np.nonzero(piece == p)
                parts.append(f"{int(size[p])} px at y {int(ys.min())}..{int(ys.max())}, x {int(xs.min())}.."
                             f"{int(xs.max())}")
            more = int(count[keys == key][0]) - len(parts)
            shown.append(f"{_rgb(key)}: " + "; ".join(parts) + (f"; and {more} more" if more > 0 else ""))
        several = int(np.count_nonzero(count > 1))
        # what the choice is and what it is judged by come first: a report may keep only the start of an error
        return (f"{url}: params.same_colour 'split' or 'merge' is needed: {several} of the {len(keys)} colours "
                "have several pieces, " + " | ".join(shown)
                + (f" | and {several - len(shown)} more colours" if several > len(shown) else "")
                + f". A piece is the pixels of one colour that touch by an edge or a corner; the file has "
                f"{len(colour) - 1} pieces and does not say whether the pieces of a colour are several objects "
                "that were given the same colour ('split': every piece gets its own id) or one object drawn in "
                "parts ('merge': the pieces of a colour get one id)")


def open_array(src: Source, io: IO) -> Array:
    same = src.params.get("same_colour")
    if same not in (None, *SAME):
        raise ValueError(f"params.same_colour must be one of {list(SAME)} ('split': every piece of a colour that "
                         "has several pieces in one file gets its own id; 'merge': they get one id) or absent (such "
                         f"a file raises, listing the pieces), got {same!r}")
    if not src.urls:
        raise ValueError("the binding gives no url")
    urls = [u for url in src.urls for u in _expand(url, io)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return _Planes(io, urls, same)
