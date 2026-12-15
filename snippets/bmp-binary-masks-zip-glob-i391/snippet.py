"""Binary masks kept as uncompressed BMP files, one mask per file, from zip members or directory files chosen by
glob (or listed one by one): one mask per z plane (zyx, uint8), 1 where the file's pixel is white (255) and 0
where it is black (0). There is no c axis, whichever kind of BMP holds the mask.

It is for sets that mix kinds of BMP under one numbering. A mask is read from

- a 24-bit BMP that holds grey as three identical samples per pixel (the three are checked to be equal);
- a palette BMP of 1 or 8 bits per pixel, each pixel mapped through the file's own colour table, so a 1-bit file
  whose table is (white, black) reads the same as one whose table is (black, white).

A file whose pixels are anything but black and white raises: it is a picture, or a mask of several classes, and
this snippet does not threshold. Files are opened lazily: `open_array` reads the first file's header only; `read`
fetches the files it needs, one file per z plane.
"""
import struct

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BMP = b"BM"
HEADER = 54             # the 14-byte file header and the 40 bytes of a BITMAPINFOHEADER
PALETTE_BITS = (1, 8)   # bits per pixel of the palette BMPs read here; 24 is the grey-as-RGB kind
SHOWN = 12              # values, colours, folders an error quotes


class _Header:
    """What a BMP's headers say, checked: the kinds this snippet does not read raise here."""

    def __init__(self, data: bytes, url: str):
        if data[:2] != BMP:
            raise ValueError(f"{url}: not a BMP file (starts {data[:8]!r}); the urls name the BMP masks")
        if len(data) < HEADER:
            raise ValueError(f"{url}: a BMP of {len(data)} bytes has no complete header")
        self.offset = struct.unpack_from("<I", data, 10)[0]
        size, width, height, planes, bits, compression = struct.unpack_from("<IiiHHI", data, 14)
        if (size < 40 or planes != 1 or bits not in (*PALETTE_BITS, 24) or compression != 0 or width <= 0
                or height == 0):
            raise ValueError(f"{url}: BMP with header size {size}, {width}x{height} (width x height), {bits} bits "
                             f"per pixel, compression {compression}; this snippet reads uncompressed BMP "
                             "(BITMAPINFOHEADER or later, BI_RGB) of 1 or 8 bits per pixel with a colour table, "
                             "or of 24 bits per pixel, only")
        self.bits, self.width, self.rows, self.bottom_up = bits, width, abs(height), height > 0
        self.stride = (width * bits + 31) // 32 * 4         # a row is padded to a multiple of 4 bytes
        self.table = 14 + size                              # where the colour table starts
        self.colours = 0                                    # entries of the colour table (none in a 24-bit file)
        if bits != 24:
            self.colours = struct.unpack_from("<I", data, 46)[0] or 1 << bits    # 0 means all 2 ** bits
            if self.colours > 1 << bits:
                raise ValueError(f"{url}: a {bits}-bit BMP that says its colour table has {self.colours} entries")
        if self.offset < self.table + 4 * self.colours or self.offset + self.rows * self.stride > len(data):
            raise ValueError(f"{url}: BMP pixel data at byte {self.offset} ({self.rows} rows of {self.stride} "
                             f"bytes) does not fit the file's {len(data)} bytes after its headers and colour "
                             f"table ({self.table + 4 * self.colours} bytes)")


def _grey(data: bytes, h: _Header, url: str) -> np.ndarray:
    """The file's picture as grey (Y, X) uint8, row 0 the top. Raises when a pixel is not grey (its three samples
    differ), which a mask's are not."""
    rows = np.frombuffer(data, np.uint8, h.rows * h.stride, h.offset).reshape(h.rows, h.stride)
    if h.bits == 24:                                    # B, G, R per pixel
        bgr = rows[:, :h.width * 3].reshape(h.rows, h.width, 3)
        grey = bgr[:, :, 0]
        differ = (grey != bgr[:, :, 1]) | (grey != bgr[:, :, 2])
        if differ.any():
            y, x = (int(v) for v in np.argwhere(differ)[0])
            b, g, r = (int(v) for v in bgr[y, x])
            raise ValueError(f"{url}: a 24-bit BMP whose three samples differ in {int(differ.sum())} of "
                             f"{differ.size} pixels (the first: R, G, B = {r}, {g}, {b}); a mask stored as RGB "
                             "holds the same grey three times, so this is a colour picture. Do the urls name the "
                             "masks, not the images?")
    else:                                               # an index per pixel into the colour table (B, G, R, 0)
        index = np.unpackbits(rows, axis=1)[:, :h.width] if h.bits == 1 else rows[:, :h.width]
        table = np.frombuffer(data, np.uint8, 4 * h.colours, h.table).reshape(h.colours, 4)[:, :3]
        used = np.unique(index)
        if int(used[-1]) >= h.colours:
            raise ValueError(f"{url}: a pixel has colour index {int(used[-1])}, the file's colour table has "
                             f"{h.colours} entries")
        coloured = [int(i) for i in used if len(set(table[i].tolist())) > 1]
        if coloured:
            shown = ", ".join(f"{i}: R, G, B = {', '.join(str(int(v)) for v in table[i][::-1])}"
                              for i in coloured[:SHOWN])
            raise ValueError(f"{url}: a {h.bits}-bit palette BMP whose pixels use colours that are not grey "
                             f"({shown}); a mask's colour table is black and white. Do the urls name the masks?")
        grey = table[:, 0][index]
    return grey[::-1] if h.bottom_up else grey          # positive height: the file's first row is the bottom one


def _mask(data: bytes, h: _Header, url: str) -> np.ndarray:
    """The file's mask as (Y, X) uint8: 1 where the pixel is white (255), 0 where it is black (0). Raises on any
    other grey."""
    grey = _grey(data, h, url)
    white = grey == 255
    other = ~white & (grey != 0)
    if other.any():
        values, counts = np.unique(grey[other], return_counts=True)
        shown = ", ".join(f"{int(v)} ({int(n)} pixels)" for v, n in zip(values[:SHOWN], counts[:SHOWN]))
        raise ValueError(f"{url}: {int(other.sum())} of {grey.size} pixels are neither 0 nor 255: {len(values)} "
                         f"other values, {shown}{', ...' if len(values) > SHOWN else ''}; this snippet reads "
                         "binary masks drawn as black and white and does not threshold or relabel, so a file "
                         "of greys or of several class ids is not for it")
    return white.astype(np.uint8)


class _Masks:
    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        self._last: tuple[int, np.ndarray] | None = None    # the last mask made: the crops of one plane share it
        first = _Header(self._bytes(0), urls[0])            # the first file's headers; every file must match
        self._size = (first.rows, first.width)
        n = len(urls)
        self.axes = "zyx" if n > 1 else "yx"
        self.shape = ((n,) if n > 1 else ()) + self._size
        self.dtype = np.dtype(np.uint8)
        self.voxel_size_nm = None       # a BMP's pixels per metre are a print size (96 dpi by default)
        self.access = "plane"           # one file per z plane; a deflated member is inflated whole for any region

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if "z" not in self.axes:
            return self._plane(0)[y, x]
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._urls))[z])[y, x]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[y, x] for k in range(len(self._urls))[z]]
        if planes:
            return np.stack(planes)
        blank = np.empty(self._size, np.uint8)[y, x]                # an empty z range, as numpy
        return np.empty((0, *blank.shape), np.uint8)

    def _plane(self, k: int) -> np.ndarray:
        """Mask k as 0/1 (Y, X), checked against the first file's size."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        url, data = self._urls[k], self._bytes(k)
        h = _Header(data, url)
        if (h.rows, h.width) != self._size:
            raise ValueError(f"{url} is {h.rows} x {h.width} (height x width), the first mask {self._urls[0]} "
                             f"{self._size[0]} x {self._size[1]}; all masks of one array must have one size")
        mask = _mask(data, h, url)
        self._last = (k, mask)
        return mask

    def _bytes(self, k: int) -> bytes:
        url = self._urls[k]
        try:
            with self._io.open(url) as fh:
                return fh.read()
        except NeedsFetch:      # a deflated member, or a server without Range: stage the whole file
            return self._io.fetch(url).read_bytes()


def _member(url: str) -> int:
    """Where the `::` that splits a url into its zip (or directory) and the member name or glob is; -1 if none."""
    return url.find("::", max(url.find("/", url.find("://") + 3), 0))


def _offers(container: str, io: IO) -> str:
    """What a zip or a directory offers a glob, for an error: its folders that hold .bmp files, with how many and
    the first name of each."""
    names = sorted(n for n in io.list(container) if not n.endswith("/"))
    folders: dict[str, list[str]] = {}
    for n in names:
        if n.lower().endswith(".bmp"):
            folders.setdefault(n.rpartition("/")[0], []).append(n.rpartition("/")[2])
    if not folders:
        shown = ", ".join(repr(n) for n in names[:SHOWN]) + (", ..." if len(names) > SHOWN else "")
        return f"{container} has no file named .bmp among its {len(names)}: {shown}"
    rows = [(f"{folder + '/'!r}" if folder else "(top level)") + f" {len(files)} (e.g. {files[0]!r})"
            for folder, files in list(folders.items())[:SHOWN]]
    more = f"; ... ({len(folders)} folders in all)" if len(folders) > SHOWN else ""
    return f"{container} holds .bmp files in these folders: " + "; ".join(rows) + more


def _expand(urls: tuple[str, ...], io: IO) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching files, sorted by name; other urls
    pass through. Binding order is kept across urls. A glob that matches nothing raises with what its zip or
    directory offers."""
    out: list[str] = []
    for url in urls:
        try:
            out += io.expand(url)
        except ValueError as e:         # nothing matches the glob: say what there is to match
            at = _member(url)
            if at < 0:
                raise
            try:
                offers = _offers(url[:at], io)
            except ValueError:          # the container cannot be listed either: the first error says why
                raise e from None
            raise ValueError(f"{e}. {offers}") from e
    if not out:
        raise ValueError("no urls: each url is a BMP mask, `<zip url>::<member>`, or a glob over a zip's members "
                         "(`<zip url>::<pattern>`) or a directory's files (`<dir url>/::<pattern>`)")
    seen: set[str] = set()
    twice = sorted({u for u in out if u in seen or seen.add(u)})
    if twice:
        raise ValueError(f"the urls (after glob expansion) name {len(twice)} of the files twice, e.g. {twice[0]}; "
                         "the globs of one array must not overlap")
    return out


def open_array(src: Source, io: IO) -> Array:
    return _Masks(io, _expand(src.urls, io))
