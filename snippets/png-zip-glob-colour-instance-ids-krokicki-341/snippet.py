"""Colour-coded object masks, one 8-bit RGB PNG per z plane (`zyx`), from zip members chosen by glob (or an HTTP
directory glob, or plain PNG urls): every object of a file is painted in a colour of its own on one background
colour, and the binding has no colour table, because the colours belong to the objects of one file and not to
classes.

Each file is read as integer ids, never as its R, G, B samples: a pixel of the background colour is 0, and the
other colours of the file are numbered 1..n in the order of (r, g, b). The ids are per file: the same colour in
two files is two objects, and may be two different ids. A pixel is labelled where the file paints it and nowhere
else: a file that draws only the outline of each object gives outline ids, and nothing is filled.

`open_array` expands the urls and reads the first file's PNG header; `read` fetches and decodes the file of each
plane it is asked for, whole: an id is the rank of a colour among all the colours of its file.
"""
import struct

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33                   # a PNG's signature (8) and its IHDR chunk (length 4, type 4, data 13, CRC 4)
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}      # IHDR colour types
BLACK = [0, 0, 0]
MAX_IDS = 255               # params.max_ids when the binding gives none
TOP_IDS = 65535             # the ids are uint16
STRIP = 1 << 22             # pixels mapped at a time, so a large mask costs its decoded samples and little more
SHOWN = 12                  # colours named in an error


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
    """(height, width) from the first HEAD bytes of an 8-bit RGB PNG, with or without alpha; other files raise."""
    if head[:8] != PNG:
        raise ValueError(f"{url} is not a PNG (starts {head[:8]!r})")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{url}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind not in (2, 6) or depth != 8:
        raise ValueError(f"{url}: a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG; this snippet reads "
                         "8 bit RGB masks (with an alpha sample only when it is opaque throughout), one colour per "
                         "object. A grey mask's ids are its stored values and a palette mask's are its indices: "
                         "those are for a reader of grey or palette PNGs")
    return height, width


class _Planes:
    """One PNG per z plane, as ids. The last file decoded is kept, so the patches of one plane cost one decoding."""
    axes = "zyx"
    dtype = np.dtype(np.uint16)
    access = "plane"            # one file per z plane: any region of it costs fetching and decoding the file
    voxel_size_nm = None        # a PNG's pHYs chunk is a print resolution, not a pixel size

    def __init__(self, io: IO, urls: list[str], background: int, max_ids: int):
        self._io, self._urls, self._background, self._max_ids = io, urls, background, max_ids
        self.shape = (len(urls), *_header(self._bytes(0, HEAD), urls[0]))
        self._table: np.ndarray | None = None       # 24-bit colour -> id, all zero between two files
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
        """File k as (Y, X) ids: 0 on the background colour, 1..n on its other colours in (r, g, b) order."""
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
        if a.ndim != 3 or a.shape[:2] != (height, width) or a.shape[2] not in (3, 4) or a.dtype != np.uint8:
            raise ValueError(f"{url}: an 8 bit RGB PNG of {height}x{width} decoded to {a.dtype} {a.shape}, which "
                             "is not what its header says")
        if a.shape[2] == 4:     # an alpha sample: stored (colour type 6), or made by the decoder from a tRNS chunk
            clear = a[..., 3][a[..., 3] != 255]
            if clear.size:
                raise ValueError(f"{url}: {clear.size} of the {height * width} pixels are not opaque (alpha "
                                 f"{int(clear.min())}..{int(clear.max())}), so the mask is not its colours alone; "
                                 "this snippet reads opaque masks and has no param for transparency")
        flat = a.reshape(-1, a.shape[2])
        if self._table is None:
            self._table = np.zeros(1 << 24, np.uint16)
        table = self._table

        def keys(start: int) -> np.ndarray:
            s = flat[start:start + STRIP]
            return s[:, 0].astype(np.uint32) << 16 | s[:, 1].astype(np.uint32) << 8 | s[:, 2]

        for start in range(0, len(flat), STRIP):
            table[keys(start)] = 1
        colours = np.flatnonzero(table)             # every colour of the file, in (r, g, b) order
        table[colours] = 0
        objects = colours[colours != self._background]
        if len(objects) == len(colours) or len(objects) > self._max_ids:
            count = np.zeros(len(colours), np.int64)
            for start in range(0, len(flat), STRIP):
                count += np.bincount(np.searchsorted(colours, keys(start)), minlength=len(colours))
            order = np.argsort(-count, kind="stable")[:SHOWN]
            most = ", ".join(f"{_rgb(int(colours[i]))} on {int(count[i])} pixels" for i in order)
            most += f", ... ({len(colours)} colours)" if len(colours) > SHOWN else ""
            if len(objects) == len(colours):
                raise ValueError(
                    f"{url}: no pixel has the background colour {_rgb(self._background)} (params.background, black "
                    f"when the binding gives none). The file's colours, the most frequent first: {most}. "
                    "params.background names the colour that is no object, as [r, g, b]; a file that objects "
                    "cover completely cannot be read")
            raise ValueError(
                f"{url}: {len(objects)} colours besides the background {_rgb(self._background)}, more than "
                f"params.max_ids ({self._max_ids}). The most frequent of all its colours: {most}. Every colour is "
                f"one object here, so a mask with that many objects needs params.max_ids {len(objects)} or more "
                f"(up to {TOP_IDS}); a picture with in-between colours at the borders of its objects "
                "(anti-aliasing, JPEG), a grey image saved as RGB or a photograph is not a one-colour-per-object "
                "mask, and no param reads it as one")
        table[objects] = np.arange(1, len(objects) + 1, dtype=np.uint16)
        try:
            ids = np.empty(len(flat), np.uint16)
            for start in range(0, len(flat), STRIP):
                ids[start:start + STRIP] = table[keys(start)]
        finally:
            table[objects] = 0
        return ids.reshape(height, width)


def open_array(src: Source, io: IO) -> Array:
    background, max_ids = src.params.get("background", BLACK), src.params.get("max_ids", MAX_IDS)
    if not (isinstance(background, list) and len(background) == 3
            and all(type(v) is int and 0 <= v <= 255 for v in background)):
        raise ValueError("params.background must be the colour that is no object as [r, g, b] with integers "
                         f"0..255, e.g. [255, 255, 255] for masks on white (absent: black), got {background!r}")
    if type(max_ids) is not int or not 1 <= max_ids <= TOP_IDS:
        raise ValueError(f"params.max_ids must be an integer 1..{TOP_IDS}, the most colours besides the background "
                         f"that one file may hold (absent: {MAX_IDS}), got {max_ids!r}")
    if not src.urls:
        raise ValueError("the binding gives no url")
    urls = [u for url in src.urls for u in _expand(url, io)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return _Planes(io, urls, background[0] << 16 | background[1] << 8 | background[2], max_ids)
