"""One colour-coded mask PNG per file (8-bit RGB or RGB with alpha, each class painted in one colour), from plain
URLs, zip members or files chosen by glob, stacked along z. Every pixel's colour is replaced by its class id: the
position of that colour in the binding's `colours` table, so the array is one integer plane per file (`yx` /
`zyx`) and never the R, G, B samples.

An alpha sample carries no class. It is left out where it is 255 on every pixel of the file, which is what a
program that always writes four samples leaves behind; a file with a pixel that is not opaque raises at `read`,
because a pixel that is partly or wholly transparent is not the colour stored under it.

The table is the binding's, not collected from the files: the same colour then has the same id in every file,
whichever colours a file happens to hold. A pixel whose colour the table does not list raises at `read`, naming
the colours, so an incomplete table is never read as a class. `open_array` reads the first file's header only
(a binding without `colours` has it decode that file and raise with the colours it holds); `read` fetches and
decodes the files it needs, one file per z plane.
"""
import struct

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEADER = 33             # the signature (8 bytes) and the IHDR chunk (length 4, type 4, data 13, CRC 4)
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
RGB, RGBA = 2, 6        # the two this snippet reads
MAX_COLOURS = 256       # ids are uint8
UNLISTED = 0xFFFF       # the table's value for a colour params.colours does not list
STRIP = 1 << 22         # pixels mapped at a time, so a large mask costs its decoded samples and little more
SHOWN = 16              # colours named in an error; a file with more is not a colour-coded mask


def _rgb(key: int) -> str:
    return f"[{key >> 16}, {key >> 8 & 255}, {key & 255}]"


def _keys(colours: object) -> list[int]:
    """params.colours as one 24-bit number per colour (r << 16 | g << 8 | b), in id order."""
    if not isinstance(colours, list) or not 1 <= len(colours) <= MAX_COLOURS:
        raise ValueError(f"params.colours must be a list of 1 to {MAX_COLOURS} [r, g, b] colours, id 0 first, "
                         f"got {colours!r}")
    keys = []
    for k, c in enumerate(colours):
        if not (isinstance(c, list) and len(c) == 3 and all(type(v) is int and 0 <= v <= 255 for v in c)):
            raise ValueError(f"params.colours[{k}] must be [r, g, b] with integers 0..255, got {c!r}. A colour "
                             "has three samples here also when the files have four: the alpha sample is not "
                             "part of it")
        keys.append(c[0] << 16 | c[1] << 8 | c[2])
    if len(set(keys)) != len(keys):
        twice = sorted({k for k in keys if keys.count(k) > 1})
        raise ValueError("params.colours lists a colour twice: " + ", ".join(_rgb(k) for k in twice))
    return keys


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


def _expand(urls: tuple[str, ...], io: IO) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching files, sorted by name; other urls
    pass through. Binding order is kept across urls. A zip glob that matches nothing says what the zip holds."""
    out: list[str] = []
    for url in urls:
        try:
            out += io.expand(url)
        except ValueError as e:
            container, member = _split(url)
            if member is None or container.endswith("/"):
                raise
            raise ValueError(f"{e}; the zip has {_folders(io.list(container))}") from e
    if not out:
        raise ValueError("the urls name no file")
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return out


def _header(head: bytes, url: str) -> tuple[int, int, int]:
    """(height, width, colour type) from the first HEADER bytes of an 8-bit RGB or RGB with alpha PNG; any other
    file raises."""
    if head[:8] != PNG:
        raise ValueError(f"{url}: not a PNG file: header={head[:8]!r}")
    if len(head) < HEADER or head[8:16] != b"\x00\x00\x00\rIHDR":
        raise ValueError(f"{url}: PNG does not start with a 13-byte IHDR chunk")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind not in (RGB, RGBA) or depth != 8:
        raise ValueError(f"{url}: a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG (colour type {kind}); "
                         "this snippet reads 8 bit RGB and RGB with alpha masks (colour types 2 and 6) only. A "
                         "palette PNG's ids are its stored indices (png-palette-index-glob); a grey PNG's are "
                         "its values (png-zip-grey-glob-krokicki-92)")
    return height, width, kind


def _counted(packed: np.ndarray, most: int = SHOWN) -> str:
    """The colours of some pixels (24-bit numbers) with their pixel counts, the most frequent first."""
    keys, counts = np.unique(packed, return_counts=True)
    order = np.lexsort((keys, -counts))
    named = ", ".join(f"{_rgb(int(keys[k]))} ({int(counts[k])} px)" for k in order[:most])
    return named + (f", ... ({len(keys)} colours)" if len(keys) > most else "")


def _pack(a: np.ndarray) -> np.ndarray:
    """(..., >= 3) uint8 samples as one 24-bit number per pixel, from the first three."""
    packed = a[..., 0].astype(np.uint32) << 16
    packed |= a[..., 1].astype(np.uint32) << 8
    packed |= a[..., 2]
    return packed


class _ClassPlanes:
    def __init__(self, io: IO, urls: list[str], colours: object):
        self._io, self._urls = io, urls
        self._last: tuple[int, np.ndarray] | None = None        # the last file decoded, as ids
        height, width, _ = _header(self._head(urls[0]), urls[0])
        self._plane_shape = (height, width)                     # every file must match
        if colours is None:
            raise ValueError(self._offer())
        keys = _keys(colours)
        self._table = np.full(1 << 24, UNLISTED, np.uint16)     # 24-bit colour -> id
        self._table[keys] = np.arange(len(keys), dtype=np.uint16)
        self.dtype = np.dtype(np.uint8)
        self.axes = "zyx" if len(urls) > 1 else "yx"
        self.shape = ((len(urls),) if len(urls) > 1 else ()) + self._plane_shape
        self.access = "plane"           # one file per z plane: any region of it costs the whole file, read by
        self.voxel_size_nm = None       # range (stored member, plain url) or staged (deflated member)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in "yx")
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
        """File k as (Y, X) class ids."""
        if self._last is None or self._last[0] != k:
            self._last = (k, self._ids(self._colours(k), self._urls[k]))
        return self._last[1]

    def _bytes(self, url: str, n: int = -1) -> bytes:
        """The first n bytes of a file (all of it by default): by range where the file can be read so (a stored
        member, a plain url), else from the staged file (a deflated member, a server without Range)."""
        try:
            with self._io.open(url) as fh:
                return fh.read(n)
        except NeedsFetch:
            with self._io.fetch(url).open("rb") as fh:
                return fh.read(n)

    def _head(self, url: str) -> bytes:
        return self._bytes(url, HEADER)

    def _colours(self, k: int) -> np.ndarray:
        """File k decoded and checked against its header and the first file: (Y, X, 3 or 4) uint8, of which the
        first three samples are the colour. A fourth sample is 255 on every pixel, or this raises."""
        url = self._urls[k]
        data = self._bytes(url)
        height, width, kind = _header(data[:HEADER], url)
        if (height, width) != self._plane_shape:
            raise ValueError(f"{url}: {(height, width)} differs from the first file's {self._plane_shape} (y, x); "
                             "all files of one array must agree")
        try:
            a = np.asarray(imagecodecs.png_decode(data))
        except imagecodecs.PngError as e:
            raise ValueError(f"{url}: the PNG does not decode: {e}") from e
        # a fourth sample is the file's own alpha (colour type 6), or one the decoder makes for an RGB file that
        # names a transparent colour in a tRNS chunk: 0 on the pixels of that colour, 255 elsewhere
        samples = (4,) if kind == RGBA else (3, 4)
        if a.ndim != 3 or a.shape[:2] != (height, width) or a.shape[2] not in samples or a.dtype != np.uint8:
            raise ValueError(f"{url}: an 8 bit {KINDS[kind]} PNG of {height}x{width} decoded to {a.dtype} "
                             f"{a.shape}, which is not what its header says")
        if a.shape[2] == 4:
            clear = a[..., 3] != 255
            if clear.any():
                alphas = a[..., 3][clear]
                how = "its alpha sample" if kind == RGBA else "the transparent colour its tRNS chunk names"
                raise ValueError(
                    f"{url}: {int(clear.sum())} of the {height * width} pixels are not opaque by {how} (alpha "
                    f"{int(alphas.min())}..{int(alphas.max())}), over the stored colours "
                    f"{_counted(_pack(a[clear]))}. This snippet leaves an alpha sample out only where it is 255 on "
                    "every pixel: a pixel that is not opaque is not the colour stored under it, and no param reads "
                    "it as a class")
        return a

    def _offer(self) -> str:
        """What a binding without params.colours is told: the colours of the first file, which it is decoded for."""
        url = self._urls[0]
        packed = _pack(self._colours(0))
        n = len(np.unique(packed))
        if n > MAX_COLOURS:
            return (f"{url}: params.colours is missing, and this file holds {n} colours, e.g. "
                    f"{_counted(packed, 4)}; this does not look like a colour-coded mask with one colour per class")
        return (f"params.colours is missing: the colour table, a list of [r, g, b] colours of which the first is "
                f"class id 0 (the background), the next id 1, and so on. The first of the {len(self._urls)} file(s), "
                f"{url}, holds {n} colour(s): {_counted(packed, MAX_COLOURS)}. Other files may hold more; a read "
                "names every colour the table lacks")

    def _ids(self, a: np.ndarray, url: str) -> np.ndarray:
        """(Y, X, 3 or 4) colours as (Y, X) ids; raises when a colour is not in the table."""
        out = np.empty(a.shape[:2], np.uint8)
        unlisted: dict[int, int] = {}       # colour -> pixels
        rows = max(1, STRIP // max(1, a.shape[1]))
        for y in range(0, a.shape[0], rows):
            packed = _pack(a[y:y + rows])
            ids = self._table[packed]
            bad = ids == UNLISTED
            if bad.any():
                for key, n in zip(*np.unique(packed[bad], return_counts=True)):
                    unlisted[int(key)] = unlisted.get(int(key), 0) + int(n)
                if len(unlisted) > SHOWN:
                    break
            out[y:y + rows] = ids.astype(np.uint8)
        if len(unlisted) > SHOWN:
            raise ValueError(f"{url}: more than {SHOWN} colours that params.colours does not list (so far "
                             f"{len(unlisted)}, e.g. {', '.join(_rgb(k) for k in sorted(unlisted)[:4])}); this "
                             "does not look like a colour-coded mask with one colour per class")
        if unlisted:
            named = ", ".join(f"{_rgb(k)} ({n} px)" for k, n in sorted(unlisted.items()))
            raise ValueError(f"{url}: {sum(unlisted.values())} of {out.size} pixels have a colour that "
                             f"params.colours does not list: {named}. Append each to the table (the ids "
                             "already given keep their meaning)")
        return out


def open_array(src: Source, io: IO) -> Array:
    return _ClassPlanes(io, _expand(src.urls, io), src.params.get("colours"))
