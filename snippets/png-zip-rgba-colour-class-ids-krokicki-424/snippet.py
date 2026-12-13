"""Colour-coded class masks saved as 8-bit RGB PNGs with or without an alpha sample (PNG colour types 6 and 2,
mixed or not), each class painted in one flat colour, one file per z plane (`zyx`), from zip members or an HTTP
directory chosen by glob (or plain urls). Every pixel's [r, g, b] is replaced by its class id, the position of
that colour in the binding's `colours` table, so a plane is `uint8` ids and never colour samples.

- The alpha sample says nothing about the class and is left out, which is only right where it is opaque: a file
  with a pixel that is not fully opaque raises at `read`, saying how many there are, their alpha range and the
  colours under them. A transparent colour named by a `tRNS` chunk counts the same way.
- The table is the binding's, not collected from the files, so a colour has the same id in every file and array
  bound with it, whichever colours one file happens to hold. A pixel whose colour the table does not list raises
  at `read`, naming the colours and their pixel counts: nothing is mapped to a nearest colour.
- Without `colours`, `open_array` raises with the colours of the first file and their pixel counts, to write the
  table from.

`open_array` expands the urls and reads the first file's PNG header; `read` fetches and decodes the files of
the planes it is asked for, whole: a PNG has no smaller unit.
"""
import struct

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33               # a PNG's signature (8) and its IHDR chunk (length 4, type 4, data 13, CRC 4)
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}      # IHDR colour types
MAX_COLOURS = 256       # ids are uint8
STRIP = 1 << 22         # pixels turned into ids at a time, so a large mask costs its decoded samples and little more
SHOWN = 16              # colours that an error lists; a file with more is not a mask of one colour per class
TOO_MANY = 4096         # distinct colours at which counting them stops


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


def _keys(colours: object) -> list[int]:
    """params.colours as one 24-bit number per colour (r << 16 | g << 8 | b), in id order."""
    if not isinstance(colours, list) or not 1 <= len(colours) <= MAX_COLOURS:
        raise ValueError(f"params.colours must be a list of 1 to {MAX_COLOURS} [r, g, b] colours, the colour of "
                         f"id 0 first, got {colours!r}")
    keys = []
    for k, c in enumerate(colours):
        if not (isinstance(c, list) and len(c) == 3 and all(type(v) is int and 0 <= v <= 255 for v in c)):
            raise ValueError(f"params.colours[{k}] must be [r, g, b] with integers 0..255 (the alpha sample is "
                             f"not part of a colour), got {c!r}")
        keys.append(c[0] << 16 | c[1] << 8 | c[2])
    if len(set(keys)) != len(keys):
        twice = sorted({k for k in keys if keys.count(k) > 1})
        raise ValueError("params.colours lists a colour twice: " + ", ".join(_rgb(k) for k in twice)
                         + "; a colour has one id")
    return keys


def _header(head: bytes, url: str) -> tuple[int, int]:
    """(height, width) from the first HEAD bytes of an 8-bit RGB or RGBA PNG; any other file raises, saying what
    it is."""
    if head[:8] != PNG:
        raise ValueError(f"{url} is not a PNG (starts {head[:8]!r})")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{url}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind not in (2, 6) or depth != 8:
        raise ValueError(f"{url}: the PNG is {depth} bit {KINDS.get(kind, f'colour type {kind}')}; this snippet "
                         "reads 8 bit RGB masks, with or without an alpha sample, in which each class has a "
                         "colour of its own. A grey mask stores its ids as its values and a palette mask as its "
                         "indices, which other snippets read as stored")
    return height, width


def _packed(a: np.ndarray) -> np.ndarray:
    """(..., 3 or more) uint8 samples as one 24-bit number per pixel, r << 16 | g << 8 | b."""
    return a[..., 0].astype(np.uint32) << 16 | a[..., 1].astype(np.uint32) << 8 | a[..., 2]


def _count(into: dict[int, int], values: np.ndarray) -> None:
    """Add the pixel count of each distinct value to `into`."""
    for key, n in zip(*np.unique(values, return_counts=True)):
        into[int(key)] = into.get(int(key), 0) + int(n)


def _listed(count: dict[int, int]) -> str:
    """Colours with their pixel counts, the colour of most pixels first, SHOWN of them at most."""
    order = sorted(count.items(), key=lambda kn: (-kn[1], kn[0]))
    return ", ".join(f"{_rgb(k)} ({n} px)" for k, n in order[:SHOWN])


class _ClassPlanes:
    """One mask PNG per z plane. The last file read is kept as ids, so the patches of one plane cost one file."""
    axes = "zyx"
    dtype = np.dtype("uint8")
    access = "plane"            # one file per z plane: any region of it costs fetching and decoding the file
    voxel_size_nm = None        # a PNG's pHYs chunk is a print resolution, not a pixel size

    def __init__(self, io: IO, urls: list[str], colours: object):
        self._io, self._urls = io, urls
        self._table = None if colours is None else _keys(colours)       # checked before any request is made
        self.shape = (len(urls), *_header(self._bytes(0, HEAD), urls[0]))
        if self._table is None:
            raise ValueError(self._offer())
        keys = np.asarray(self._table, np.uint32)
        order = np.argsort(keys)
        self._sorted, self._id = keys[order], order.astype(np.uint8)    # the table, sorted to look a colour up in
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
            self._last = (k, self._ids(self._samples(k), self._urls[k]))
        return self._last[1]

    def _samples(self, k: int) -> np.ndarray:
        """File k decoded, (Y, X, 3) uint8: checked against the first file's size, its alpha sample left out
        once every pixel is seen to be opaque."""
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
        if a.dtype != np.uint8 or a.shape not in ((height, width, 3), (height, width, 4)):
            raise ValueError(f"{url}: an 8 bit RGB PNG of {height}x{width} decoded to {a.dtype} {a.shape}, which "
                             "is not what its header says")
        if a.shape[2] == 4:     # stored (colour type 6), or made by the decoder from a tRNS chunk
            clear = a[..., 3] != 255
            n = int(np.count_nonzero(clear))
            if n:
                under: dict[int, int] = {}
                _count(under, _packed(a[clear]))
                alpha = a[..., 3][clear]
                raise ValueError(f"{url}: {n} of {height * width} pixels are not opaque (alpha {int(alpha.min())}"
                                 f"..{int(alpha.max())}); the colours stored under them: {_listed(under)}"
                                 + (f", and {len(under) - SHOWN} more" if len(under) > SHOWN else "")
                                 + ". This snippet reads a class from a pixel's colour and leaves the alpha "
                                 "sample out only where it is fully opaque: the file does not say whether a "
                                 "transparent pixel is the class of the colour under it or no class at all")
            a = a[..., :3]
        return a

    def _ids(self, a: np.ndarray, url: str) -> np.ndarray:
        """(Y, X, 3) colours as (Y, X) ids; raises when a colour is not in the table."""
        out = np.empty(a.shape[:2], np.uint8)
        unlisted: dict[int, int] = {}       # colour -> pixels
        rows = max(1, STRIP // max(1, a.shape[1]))
        for y in range(0, a.shape[0], rows):
            packed = _packed(a[y:y + rows])
            at = np.minimum(np.searchsorted(self._sorted, packed), len(self._sorted) - 1)
            miss = self._sorted[at] != packed
            if miss.any():
                _count(unlisted, packed[miss])
                if len(unlisted) > TOO_MANY:
                    break
            out[y:y + rows] = self._id[at]
        if len(unlisted) > SHOWN:
            raise ValueError(f"{url}: {'more than ' if len(unlisted) > TOO_MANY else ''}{len(unlisted)} colours "
                             f"that params.colours does not list, e.g. {_listed(unlisted)}; this does not look "
                             "like a mask with one flat colour per class (a photograph, or a mask whose class "
                             "borders are blended?)")
        if unlisted:
            raise ValueError(f"{url}: {sum(unlisted.values())} of {out.size} pixels have a colour that "
                             f"params.colours does not list: {_listed(unlisted)}. Append each to the table (the "
                             "ids already given keep their meaning); the table lists "
                             + ", ".join(f"{k}: {_rgb(key)}" for k, key in enumerate(self._table[:SHOWN]))
                             + (f", and {len(self._table) - SHOWN} more" if len(self._table) > SHOWN else ""))
        return out

    def _offer(self) -> str:
        """The error for a binding without params.colours: what the first file holds, to write the table from."""
        url = self._urls[0]
        a = self._samples(0)
        count: dict[int, int] = {}
        rows = max(1, STRIP // max(1, a.shape[1]))
        for y in range(0, a.shape[0], rows):
            _count(count, _packed(a[y:y + rows]))
            if len(count) > TOO_MANY:
                return (f"params.colours is needed, the [r, g, b] colour of each class id, id 0 first; but {url}, "
                        f"the first of {len(self._urls)} files, holds more than {len(count)} colours, e.g. "
                        f"{_listed(count)}: this does not look like a mask with one flat colour per class (a "
                        "photograph, or a mask whose class borders are blended?)")
        return (f"params.colours is needed: the [r, g, b] colour of each class id as a list, the colour of id 0 "
                f"(the background, which the harness takes as unlabelled) first, e.g. [[0, 0, 0], [255, 0, 0]]. "
                f"{url}, the first of {len(self._urls)} files, holds {len(count)} colours: {_listed(count)}"
                + (f", and {len(count) - SHOWN} more" if len(count) > SHOWN else "")
                + ". The other files were not read: one that holds a colour the table lacks raises at read and "
                "names it")


def open_array(src: Source, io: IO) -> Array:
    if not src.urls:
        raise ValueError("the binding gives no url")
    urls = [u for url in src.urls for u in _expand(url, io)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return _ClassPlanes(io, urls, src.params.get("colours"))
