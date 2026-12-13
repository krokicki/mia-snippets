"""Binary masks saved as grey 8-bit JPEGs, one file per plane, from plain URLs, zip members or a glob over
either, as one uint8 array of 0 and 1: `yx` for one file, `zyx` for several (z is the order of the files).

A binary mask saved as JPEG no longer holds two values: the compression leaves values near 0 and near 255 (0, 1,
254 and 255 in the files this was written for). A pixel is 1 where the grey value is 128 or more, half the
range, and 0 elsewhere. The stored greys are not returned.

Only a grey 8-bit JPEG (one component) is read. A colour JPEG, a 12-bit one or a file that is not a JPEG raises
and says what the file is. Two more files raise when their plane is read: a grey JPEG with more than a tenth of
its pixels in the middle half of the range (64 to 191), which is a picture and not a mask, and a JPEG cut short,
whose missing part a decoder fills with grey without an error.

`open_array` reads the header of the first file only (its size). Every file must have that size; one that
differs raises when its plane is read.
"""
import struct

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

JPEG = b"\xff\xd8\xff"
HEAD = 1 << 16          # bytes of the first file read at open, where only its frame header is wanted
FOREGROUND = 128        # a pixel is 1 where its grey value is at least this
MIDDLE = (64, 192)      # greys from 64 up to 191: a binary mask has next to none there
MIDDLE_SHARE = 10       # a plane with more than 1 pixel in this many in MIDDLE is not a binary mask
END = b"\xff\xd9"       # the end-of-image marker

Size = tuple[int, int]  # (height, width)


def _frame(data: bytes) -> tuple[int, int, int, int, int] | None:
    """(precision, height, width, components, offset) from the frame header (SOFn) of the JPEG whose first bytes
    are `data`, `offset` being where that header starts, or None when the frame header lies past them."""
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            raise ValueError("no marker where one is due")
        marker = data[i + 1]
        if marker == 0xFF:                                      # a fill byte before a marker
            i += 1
        elif marker == 0x01 or 0xD0 <= marker <= 0xD8:          # markers without a segment
            i += 2
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):   # SOFn: length, precision, Y, X, Nf
            if i + 10 > len(data):
                return None
            precision, height, width, components = struct.unpack(">BHHB", data[i + 4:i + 10])
            return precision, height, width, components, i
        elif marker in (0xD9, 0xDA):
            raise ValueError("image data before any frame header")
        else:                                                   # a segment (APPn, DQT, DHT, ...): skip its length
            i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return None


def _size(data: bytes, url: str, whole: bool) -> Size | None:
    """(height, width) of the grey 8-bit JPEG whose first bytes are `data` (all of them when `whole`), or None
    when the frame header lies past them. Raises on a file this snippet does not read, saying what it is, and
    on a whole file that does not reach its end marker."""
    if data[:3] != JPEG:
        raise ValueError(f"{url} is not a JPEG (it starts {data[:8]!r}); this snippet reads binary masks saved "
                         "as grey 8-bit JPEGs")
    try:
        frame = _frame(data)
    except (ValueError, struct.error) as e:
        raise ValueError(f"{url}: not a readable JPEG header ({e})") from None
    if frame is None:
        if whole:
            raise ValueError(f"{url}: a JPEG without a frame header")
        return None
    precision, height, width, components, offset = frame
    if precision != 8 or components != 1:
        what = {3: " (a colour picture)", 4: " (a CMYK picture)"}.get(components, "")
        raise ValueError(f"{url} is a JPEG of {precision} bits and {components} components{what}, "
                         f"{height}x{width} (height x width); this snippet reads a binary mask saved as a grey "
                         "8-bit JPEG (one component) and does not reduce a colour picture to a mask")
    # Image data never holds the two bytes of END, and the thumbnail of an EXIF block lies before the frame header
    if whole and data.find(END, offset) < 0:
        raise ValueError(f"{url}: the JPEG has no end-of-image marker after its {len(data)} bytes, so it is cut "
                         "short; a decoder fills the missing part with grey, which is not read as a mask")
    return height, width


def _show(size: Size) -> str:
    return f"{size[0]}x{size[1]}"


class _Masks:
    access = "plane"            # one file per plane: any y/x region costs decoding that whole file
    voxel_size_nm = None        # a JPEG's JFIF density and EXIF resolution are print sizes, not pixel sizes
    dtype = np.dtype(np.uint8)

    def __init__(self, io: IO, urls: list[str], size: Size):
        self._io, self._urls, self._size = io, urls, size
        self.axes = "zyx" if len(urls) > 1 else "yx"
        self.shape = ((len(urls),) if len(urls) > 1 else ()) + size
        self._last: tuple[int, np.ndarray] | None = None    # the last plane decoded: crops of one plane share it

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        if "z" not in self.axes:
            return self._plane(0)[idx]
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._urls))[z])[idx]      # IndexError when out of range, as numpy
        planes = [self._plane(k)[idx] for k in range(len(self._urls))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self._size, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """File k as a uint8 (Y, X) mask of 0 and 1."""
        last = self._last
        if last is not None and last[0] == k:
            return last[1]
        url = self._urls[k]
        data = _bytes(self._io, url)
        size = _size(data, url, whole=True)
        if size != self._size:
            raise ValueError(f"{url} is {_show(size)} (height x width), not the {_show(self._size)} of the first "
                             f"file {self._urls[0]}; the files of one array are planes of one size, so bind "
                             "files of another size as another array")
        try:
            grey = np.asarray(imagecodecs.jpeg_decode(data))
        except Exception as e:      # the decoder's own error types: a cut or damaged file
            raise ValueError(f"{url}: the JPEG could not be decoded ({type(e).__name__}: {e})") from None
        if grey.dtype != np.uint8 or grey.shape != self._size:
            raise ValueError(f"{url} decoded as {grey.dtype} {grey.shape}, not the uint8 {self._size} its header "
                             "gave")
        middle = int(np.count_nonzero((grey >= MIDDLE[0]) & (grey < MIDDLE[1])))
        if middle * MIDDLE_SHARE > grey.size:
            raise ValueError(f"{url} is not a binary mask: {middle} of its {grey.size} pixels "
                             f"({100 * middle / grey.size:.1f}%) have a grey value from {MIDDLE[0]} to "
                             f"{MIDDLE[1] - 1} (its values run from {int(grey.min())} to {int(grey.max())}). A "
                             "binary mask saved as JPEG holds values near 0 and near 255; this snippet does not "
                             "threshold a grey picture")
        mask = (grey >= FOREGROUND).astype(np.uint8)
        self._last = (k, mask)
        return mask


def _bytes(io: IO, url: str, head: int | None = None) -> bytes:
    """The file's bytes, or its first `head`: by range where the file can be read so, else staged whole (a
    deflated zip member, a server without Range)."""
    try:
        with io.open(url) as fh:
            return fh.read() if head is None else fh.read(head)
    except NeedsFetch:
        return io.fetch(url).read_bytes()


def open_array(src: Source, io: IO) -> Array:
    urls = [u for url in src.urls for u in io.expand(url)]      # a glob url as its files, sorted by name
    if not urls:
        raise ValueError("the binding names no url: give the mask files, one per plane")
    if len(set(urls)) != len(urls):
        twice = sorted({u for u in urls if urls.count(u) > 1})
        raise ValueError(f"the urls (after glob expansion) name the same file twice: {', '.join(twice[:5])}")
    size = _size(_bytes(io, urls[0], HEAD), urls[0], whole=False)
    if size is None:            # metadata (EXIF, a colour profile, a thumbnail) longer than HEAD
        size = _size(_bytes(io, urls[0]), urls[0], whole=True)
    return _Masks(io, urls, size)
