"""Grey PNG images or masks, one file per z plane (`zyx`), from zip members chosen by glob (or plain PNG urls),
whatever PNG colour type each file was saved with.

One folder can hold the same kind of grey picture in several colour types, because its files went through
different programs: plain grey, grey with an alpha sample, RGB, RGB with alpha. Each file is one plane here:

- grey (colour type 0): the stored values;
- grey with alpha (4): the grey sample. The alpha sample must be fully opaque, or `alpha: ignore` leaves it out
  whatever it holds;
- RGB (2): the one value the three samples share. Samples that differ raise, or `rgb: red | green | blue` reads
  that sample alone;
- RGB with alpha (6): both rules.

`open_array` expands the urls and reads the first file's PNG header; `read` fetches and decodes the files of the
planes it is asked for and checks each against the first (height, width, bit depth). What a file does not
satisfy is raised at `read` of its plane, with what the file holds and the params that would read it; `skip`
leaves files out of the array.
"""
import struct
from fnmatch import fnmatchcase

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33                   # a PNG's signature (8) and its IHDR chunk (length 4, type 4, data 13, CRC 4)
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}      # IHDR colour types
RGB = {"red": 0, "green": 1, "blue": 2}


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    """What params.skip is matched against: a zip member's name, a plain file's whole url."""
    return _split(url)[1] or url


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


def _header(head: bytes, url: str) -> tuple[int, int, int, int]:
    """(height, width, bit depth, colour type) from the first HEAD bytes of a PNG that this snippet reads."""
    if head[:8] != PNG:
        raise ValueError(f"{url} is not a PNG (starts {head[:8]!r})")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{url}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind == 3:
        raise ValueError(f"{url}: a palette PNG ({depth} bit). Its pixels are indices into a colour table, and "
                         "whether the index or the colour is the value is not something the file says; this "
                         "snippet reads grey, grey with alpha, RGB and RGB with alpha PNGs")
    if kind not in KINDS or depth not in (8, 16):
        raise ValueError(f"{url}: a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG; this snippet reads 8 "
                         "and 16 bit files (the decoder rescales 1, 2 and 4 bit values to 0..255, so the stored "
                         "values would be lost)")
    return height, width, depth, kind


class _Planes:
    """One PNG per z plane. The last file decoded is kept, so the patches of one plane cost one decoding."""
    axes = "zyx"
    access = "plane"            # one file per z plane: any region of it costs fetching and decoding the file
    voxel_size_nm = None        # a PNG's pHYs chunk is a print resolution (72, 96, 300 dpi), not a pixel size

    def __init__(self, io: IO, urls: list[str], alpha: str | None, rgb: str | None):
        self._io, self._urls, self._alpha, self._rgb = io, urls, alpha, rgb
        height, width, depth, _ = _header(self._bytes(0, HEAD), urls[0])
        self.shape = (len(urls), height, width)
        self.dtype = np.dtype("uint8" if depth == 8 else "uint16")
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
            self._last = (k, self._grey(k))
        return self._last[1]

    def _grey(self, k: int) -> np.ndarray:
        """File k as its one grey plane (Y, X), checked against the first file and the params."""
        url, first = self._urls[k], self._urls[0]
        data = self._bytes(k)
        height, width, depth, kind = _header(data[:HEAD], url)
        skip = f"params.skip leaves a file out, e.g. ['*/{_name(url).rpartition('/')[2]}'] (give the array it " \
               "pairs with the same skip)"
        if (height, width) != self.shape[1:]:
            raise ValueError(f"{url} is {height}x{width} (height x width), but the planes of the array are "
                             f"{self.shape[1]}x{self.shape[2]}, the size of its first file {first}; an array has "
                             f"one shape. {skip}")
        if depth != 8 * self.dtype.itemsize:
            raise ValueError(f"{url} is a {depth} bit PNG, but the array is {self.dtype}, as its first file "
                             f"{first} is stored; the files of one array must have one bit depth. {skip}")
        try:
            a = np.asarray(imagecodecs.png_decode(data))
        except imagecodecs.PngError as e:
            raise ValueError(f"{url}: the PNG does not decode: {e}") from e
        colours = 3 if kind in (2, 6) else 1
        samples = a.shape[2] if a.ndim == 3 else 1
        # an alpha sample follows the colours when the file stores one (colour types 4 and 6), and when it names a
        # transparent colour in a tRNS chunk: the decoder then makes the sample, 0 on the pixels of that colour
        if a.ndim not in (2, 3) or a.shape[:2] != (height, width) or a.dtype != self.dtype \
                or samples not in (colours, colours + 1):
            raise ValueError(f"{url}: a {depth} bit {KINDS[kind]} PNG of {height}x{width} decoded to {a.dtype} "
                             f"{a.shape}, which is not what its header says")
        a = a.reshape(height, width, samples)
        if samples > colours and self._alpha is None:
            clear = a[..., -1] != np.iinfo(self.dtype).max
            if clear.any():
                alphas, under = a[..., -1][clear], a[..., 0][clear]
                raise ValueError(
                    f"{url}: {int(clear.sum())} of the {height * width} pixels are not opaque (alpha "
                    f"{int(alphas.min())}..{int(alphas.max())}, over stored {'R' if colours == 3 else 'grey'} values "
                    f"{int(under.min())}..{int(under.max())}), so the picture is not its colour samples alone. "
                    "params.alpha 'ignore' reads the colour samples as stored and leaves the alpha out whatever it "
                    f"holds. {skip}")
        if colours == 3 and self._rgb is None:
            differ = (a[..., 0] != a[..., 1]) | (a[..., 0] != a[..., 2])
            if differ.any():
                y, x = (int(v[0]) for v in np.nonzero(differ))
                raise ValueError(
                    f"{url}: R, G and B differ on {int(differ.sum())} of the {height * width} pixels (first at y "
                    f"{y}, x {x}: {', '.join(str(int(v)) for v in a[y, x, :3])}), so this is not a grey picture "
                    "saved as RGB. params.rgb 'red', 'green' or 'blue' reads that one sample of every RGB file. "
                    f"{skip}")
        return np.ascontiguousarray(a[..., RGB[self._rgb] if colours == 3 and self._rgb else 0])


def open_array(src: Source, io: IO) -> Array:
    alpha, rgb, skip = src.params.get("alpha"), src.params.get("rgb"), src.params.get("skip")
    if alpha not in (None, "ignore"):
        raise ValueError(f"params.alpha must be 'ignore' (the alpha sample is left out whatever it holds) or absent "
                         f"(a file with a pixel that is not opaque raises), got {alpha!r}")
    if rgb not in (None, *RGB):
        raise ValueError(f"params.rgb must be one of {list(RGB)} (that sample of every RGB file is its plane) or "
                         f"absent (an RGB file whose samples differ raises), got {rgb!r}")
    if skip is not None and not (isinstance(skip, list) and skip and all(isinstance(s, str) and s for s in skip)):
        raise ValueError("params.skip must be a list of file name patterns such as ['*/img_007.png'], got "
                         f"{skip!r}")
    if not src.urls:
        raise ValueError("the binding gives no url")
    urls = [u for url in src.urls for u in _expand(url, io)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    for pattern in skip or []:
        if not any(fnmatchcase(_name(u), pattern) for u in urls):
            raise ValueError(f"params.skip pattern {pattern!r} matches none of the {len(urls)} files the urls name "
                             f"(the first is {_name(urls[0])!r}, the last {_name(urls[-1])!r}); a pattern is "
                             "matched against a zip member's whole name, folders included, or a plain file's url, "
                             "and '*' also crosses '/'")
    kept = [u for u in urls if not any(fnmatchcase(_name(u), pattern) for pattern in skip or [])]
    if not kept:
        raise ValueError(f"params.skip leaves none of the {len(urls)} files the urls name")
    return _Planes(io, kept, alpha, rgb)
