"""Instance masks drawn as smooth pictures: RGB or RGBA PNGs, 8 or 16 bit, in which every object is a filled
shape of one flat colour on a background colour and the outlines are anti-aliased, so that a rim of blended
colours lies around each object. One file per plane (`yx` for one file, `zyx` for several), read as integer
instance ids (`uint16`), never as its colour samples.

The ids of a plane are made from its file alone, with no colour table:

- a **flat block** is a 3x3 block of pixels of one colour other than the background colour; a blended rim has no
  such block, the filled inside of an object has;
- an **object** is a set of pixels of one colour that touch by an edge and hold a flat block. Ids run from 1 in
  the order in which a row by row reading of the file first meets each object; the background colour is 0;
- every other pixel is an **edge pixel**: a blend of the colours around it. Objects grow over them ring by ring.
  An edge pixel that touches an object by an edge joins it when its colour is nearer (in R, G, B) to the object's
  colour than to the background colour, i.e. when the object covers more than half of it; where it touches
  several objects, the one with the nearest colour. An edge pixel that joins no object reads 0.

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
SHOWN = 40                  # objects that an error lists
COMMON = 8                  # most frequent colours that an error lists
NEXT = ((-1, 0), (0, -1), (0, 1), (1, 0))       # the pixels that touch a pixel by an edge


def _header(head: bytes, url: str) -> tuple[int, int, int]:
    """(height, width, bit depth) from the first HEAD bytes of an RGB or RGBA PNG; any other file raises."""
    if head[:8] != PNG:
        raise ValueError(f"{url} is not a PNG (starts {head[:8]!r})")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{url}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind not in (2, 6) or depth not in (8, 16):
        raise ValueError(f"{url}: a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG; this snippet reads "
                         "RGB and RGB with alpha masks of 8 or 16 bit in which each object is filled with a "
                         "colour of its own. A grey or palette mask stores its ids as its values or indices and "
                         "belongs to another reader")
    return height, width, depth


def _show(colour: list[int], depth: int) -> str:
    """A colour as the file stores it; a 16 bit colour that is an 8 bit colour repeated is given as that too."""
    if depth == 16 and any(colour) and all(v % 257 == 0 for v in colour):
        return f"{colour} (8 bit {[v // 257 for v in colour]})"
    return f"{colour}"


def _unpack(key: int) -> list[int]:
    return [key >> 32, key >> 16 & 65535, key & 65535]


def _common(key: np.ndarray, depth: int) -> str:
    """What a file offers a background: its number of colours and the most frequent with their pixel counts."""
    keys, counts = np.unique(key, return_counts=True)
    most = np.argsort(-counts, kind="stable")[:COMMON]
    return (f"The file has {len(keys)} colours; the most frequent, as [r, g, b]: pixels, are "
            + ", ".join(f"{_show(_unpack(int(keys[i])), depth)}: {int(counts[i])}" for i in most))


def _flat(key: np.ndarray, ground: int) -> np.ndarray:
    """The centres of the flat blocks of a (Y, X) plane of colours: the pixels that are not `ground` and whose
    eight neighbours have their colour."""
    flat = np.zeros(key.shape, bool)
    if key.shape[0] < 3 or key.shape[1] < 3:
        return flat
    mid = key[:, 1:-1]
    row = (key[:, :-2] == mid) & (key[:, 2:] == mid)           # as its left and its right neighbour
    flat[1:-1, 1:-1] = (row[:-2] & row[1:-1] & row[2:] & (mid[:-2] == mid[1:-1]) & (mid[2:] == mid[1:-1])
                        & (mid[1:-1] != ground))
    return flat


def _pieces(key: np.ndarray, inside: np.ndarray) -> np.ndarray:
    """The pieces of the `inside` pixels of a (Y, X) plane of colours: every set of them that has one colour and
    hangs together by edges. Returns the piece number of every pixel, from 1 in the order in which a row by row
    reading first meets each piece, 0 outside.

    The plane is cut into runs, a row's stretches of one colour; runs of one colour that lie over each other in
    neighbouring rows are joined (union-find, the earlier run the root), so the work grows with the runs."""
    start = inside.copy()
    start[:, 1:] &= ~inside[:, :-1] | (key[:, 1:] != key[:, :-1])
    n = int(np.count_nonzero(start))
    if n == 0:
        return np.zeros(key.shape, np.int64)
    run = np.cumsum(start.ravel(), dtype=np.int64).reshape(key.shape) - 1       # of every pixel that is inside
    same = inside[1:] & inside[:-1] & (key[1:] == key[:-1])
    parent = list(range(n))
    for upper, lower in (divmod(j, n) for j in np.unique(run[:-1][same] * n + run[1:][same]).tolist()):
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
    number = np.unique(root, return_inverse=True)[1].reshape(-1) + 1    # roots ascend: pieces in reading order
    return np.where(inside, number[run], 0)


def _grow(ids: np.ndarray, rgb: np.ndarray, colours: np.ndarray, ground: np.ndarray, edge: np.ndarray) -> int:
    """Lets the objects of `ids` (changed in place) take the `edge` pixels, ring by ring: an edge pixel that
    touches an object by an edge joins it when its colour is nearer to the object's colour (`colours[id]`,
    `colours[0]` unused) than to `ground`; of several such objects the one with the nearest colour, then the
    lower id. Returns the number of pixels that joined an object."""
    height, width = ids.shape
    padded = np.zeros((height + 2, width + 2), ids.dtype)
    padded[1:-1, 1:-1] = ids
    ys, xs = np.nonzero(edge)
    ys, xs = ys + 1, xs + 1
    value = rgb[edge].astype(np.int64)                          # (E, 3), in reading order as ys, xs
    table = colours.astype(np.int64)
    joined = 0
    while len(ys):
        best = np.zeros(len(ys), ids.dtype)
        least = ((value - ground.astype(np.int64)) ** 2).sum(axis=1)        # to beat: the background's distance
        for dy, dx in NEXT:
            near = padded[ys + dy, xs + dx]
            distance = ((value - table[near]) ** 2).sum(axis=1)
            better = (near > 0) & ((distance < least) | ((distance == least) & (best > 0) & (near < best)))
            best[better], least[better] = near[better], distance[better]
        new = best > 0
        if not new.any():
            break
        padded[ys[new], xs[new]] = best[new]                    # after the ring is chosen: no order within it
        joined += int(np.count_nonzero(new))
        ys, xs, value = ys[~new], xs[~new], value[~new]
    ids[:] = padded[1:-1, 1:-1]
    return joined


class _Planes:
    """One mask PNG per plane. The last file read is kept as ids, so the patches of one plane cost one file."""
    dtype = np.dtype("uint16")
    access = "plane"            # an id depends on every pixel of its file: a region costs the whole file
    voxel_size_nm = None        # a PNG's pHYs chunk is a print resolution, not a pixel size

    def __init__(self, io: IO, urls: list[str], ground: list[int], objects: list[int] | None):
        self._io, self._urls, self._ground, self._objects = io, urls, ground, objects
        height, width, depth = _header(self._bytes(0, HEAD), urls[0])
        if max(ground) >= 1 << depth:
            raise ValueError(f"params.background {ground} is not a colour of {urls[0]}, whose samples are "
                             f"{depth} bit (0..{(1 << depth) - 1}); give it in the file's own samples")
        self.axes = "yx" if len(urls) == 1 else "zyx"
        self.shape = (height, width) if len(urls) == 1 else (len(urls), height, width)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        if self.axes == "yx":
            return self._plane(0)[idx].copy()
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._urls))[z])[idx].copy()   # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._urls))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[idx].shape), self.dtype)
        return np.stack(planes)

    def _bytes(self, k: int, n: int = -1) -> bytes:
        """The first n bytes of file k (all of it by default): by range where the file can be read so (a plain
        url, a stored member), else from the staged file (a deflated member, a server without Range)."""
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

    def _rgb(self, k: int) -> tuple[np.ndarray, int]:
        """File k as (Y, X, 3) colour samples and its bit depth, checked against the first file."""
        url = self._urls[k]
        data = self._bytes(k)
        height, width, depth = _header(data[:HEAD], url)
        if (height, width) != self.shape[-2:]:
            raise ValueError(f"{url} is {height}x{width} (height x width), but the planes of the array are "
                             f"{self.shape[-2]}x{self.shape[-1]}, the size of its first file {self._urls[0]}; an "
                             "array has one shape. Name the files of one size as urls of their own, here and in "
                             "the array this one pairs with")
        if max(self._ground) >= 1 << depth:
            raise ValueError(f"params.background {self._ground} is not a colour of {url}, whose samples are "
                             f"{depth} bit (0..{(1 << depth) - 1}); files of another bit depth than the first "
                             "are bound as an array of their own")
        try:
            a = np.asarray(imagecodecs.png_decode(data))
        except imagecodecs.PngError as e:
            raise ValueError(f"{url}: the PNG does not decode: {e}") from e
        if a.ndim != 3 or a.shape[:2] != (height, width) or a.shape[2] not in (3, 4) or a.dtype.itemsize * 8 != depth:
            raise ValueError(f"{url}: a {depth} bit PNG of {height}x{width} decoded to {a.dtype} {a.shape}, which "
                             "is not what its header says")
        if a.shape[2] == 4:     # an alpha sample (colour type 6, or RGB with a tRNS chunk): read when it says nothing
            alpha = a[..., 3]
            if int(alpha.min()) != int(alpha.max()):
                values, counts = np.unique(alpha, return_counts=True)
                most = np.argsort(-counts)[:COMMON]
                raise ValueError(f"{url}: the alpha sample is not one value ({len(values)} values; the most "
                                 "frequent, as value: pixels, "
                                 + ", ".join(f"{int(values[i])}: {int(counts[i])}" for i in most)
                                 + "). This snippet reads masks whose colours are opaque: what a partly "
                                 "transparent colour is depends on what it is laid over, which the file does not "
                                 "say")
        return a[..., :3], depth

    def _ids(self, k: int) -> np.ndarray:
        """File k as (Y, X) instance ids, checked against params.objects."""
        url = self._urls[k]
        rgb, depth = self._rgb(k)
        key = rgb[..., 0].astype(np.uint64) << 32 | rgb[..., 1].astype(np.uint64) << 16 | rgb[..., 2]
        ground = self._ground[0] << 32 | self._ground[1] << 16 | self._ground[2]
        outside = key == ground
        if not outside.any():
            raise ValueError(f"{url}: no pixel has the background colour {_show(self._ground, depth)} "
                             f"(params.background, black when absent). {_common(key, depth)}. Set "
                             "params.background to the colour that lies between the objects; a file that has "
                             "none (a photograph, an overlay) is not an instance mask")
        flat = _flat(key, ground)
        piece = _pieces(key, np.isin(key, np.unique(key[flat])))        # of the pixels of the colours of flat blocks
        is_object = np.zeros(int(piece.max()) + 1, bool)
        is_object[piece[flat]] = True
        n = int(np.count_nonzero(is_object))
        if n > MAX_IDS:
            raise ValueError(f"{url}: {n} objects, more than the {MAX_IDS} ids of uint16; this does not look like "
                             "a mask in which each object is filled with one flat colour")
        ids = (np.cumsum(is_object) * is_object)[piece].astype(np.uint16)       # pieces are in reading order
        colours = np.zeros((n + 1, 3), rgb.dtype)
        first = np.unique(ids, return_index=True)[1][-n:] if n else np.zeros(0, np.int64)
        colours[1:] = rgb.reshape(-1, 3)[first]
        edge = ~outside & (ids == 0)
        edges = int(np.count_nonzero(edge))
        if n == 0 and edges:
            raise ValueError(f"{url}: {edges} pixels are not the background colour {_show(self._ground, depth)} "
                             "(params.background, black when absent), but no 3x3 block of one other colour exists, "
                             "so the file holds no object that this snippet can find: outlines without a filling, "
                             f"a picture without flat colours, or another background. {_common(key, depth)}")
        size = np.bincount(ids.ravel(), minlength=n + 1)        # the pixels of each object's own colour
        joined = _grow(ids, rgb, colours, np.asarray(self._ground), edge) if n and edges else 0
        want = None if self._objects is None else self._objects[k]
        if want is not None and want != n:
            raise ValueError(self._report(url, ids, colours, size, depth, want, edges, joined))
        return ids

    def _report(self, url: str, ids: np.ndarray, colours: np.ndarray, size: np.ndarray, depth: int, want: int,
                edges: int, joined: int) -> str:
        """The error for a file that does not hold the number of objects the binding says: what it holds."""
        n = len(colours) - 1
        total = np.bincount(ids.ravel(), minlength=n + 1)
        ys, xs = np.nonzero(ids)
        of = ids[ys, xs]
        top, left = np.full(n + 1, ids.shape[0]), np.full(n + 1, ids.shape[1])
        bottom, right = np.zeros(n + 1, np.int64), np.zeros(n + 1, np.int64)
        np.minimum.at(top, of, ys), np.minimum.at(left, of, xs)
        np.maximum.at(bottom, of, ys), np.maximum.at(right, of, xs)
        shown = [f"id {i} {_show(colours[i].tolist(), depth)} {int(total[i])} px ({int(size[i])} flat, "
                 f"{int(total[i] - size[i])} edge) at y {int(top[i])}..{int(bottom[i])}, x {int(left[i])}.."
                 f"{int(right[i])}" for i in range(1, min(n, SHOWN) + 1)]
        distinct = len(np.unique(colours[1:], axis=0))
        # what was found comes first: a report may keep only the start of an error
        return (f"{url}: the file holds {n} objects in {distinct} colours, params.objects says {want}. "
                f"Background {_show(self._ground, depth)}; {edges} edge pixels (blended colours), of which "
                f"{joined} joined the object they touch and {edges - joined} read 0. The objects, colours as "
                f"[r, g, b] in the file's {depth} bit samples: " + " | ".join(shown)
                + (f" | and {n - SHOWN} more" if n > SHOWN else "")
                + ". An object is a set of pixels of one colour that touch by an edge and hold a 3x3 block of "
                "that colour; set params.objects to the number the file holds once it is the number expected, "
                "or leave it out")


def open_array(src: Source, io: IO) -> Array:
    ground = src.params.get("background", [0, 0, 0])
    if (not isinstance(ground, (list, tuple)) or len(ground) != 3
            or not all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 65535 for v in ground)):
        raise ValueError("params.background must be one colour [r, g, b] in the file's own samples (integers "
                         f"0..255 for an 8 bit file, 0..65535 for a 16 bit file) or absent (black), got {ground!r}")
    if not src.urls:
        raise ValueError("the binding gives no url")
    urls = [u for url in src.urls for u in io.expand(url)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    objects = src.params.get("objects")
    if objects is not None and (not isinstance(objects, (list, tuple)) or len(objects) != len(urls) or not all(
            isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in objects)):
        raise ValueError("params.objects must be a list of the number of objects each file holds, one integer >= 0 "
                         f"for each of the array's {len(urls)} files in their order, or absent (no check), got "
                         f"{objects!r}")
    return _Planes(io, urls, list(ground), None if objects is None else list(objects))
