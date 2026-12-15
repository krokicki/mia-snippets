"""Binary masks kept as grey 8-bit JPEGs, one file per URL: one mask per z plane, 1 where the stored grey is 128
or more and 0 elsewhere.

JPEG is lossy, so a mask drawn as 0 and 255 comes back with a few greys next to each (0, 1, 254 and 255 in the
files this was written for). Read as stored, those are several "classes"; this snippet gives the two the mask
was drawn with.

Each url is one mask: a plain file URL, a zip member `<zip url>::<member>`, or a glob (`<zip url>::<pattern>`,
`<dir url>/::<pattern>`) that `io.expand` turns into its files. The planes keep the order of the urls, which is
how they pair with the pictures of the raw array. `open_array` reads the first file and parses its frame header;
`read` fetches and decodes the planes it is asked for.
"""
import struct

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

THRESHOLD = 128         # a pixel is 1 where the stored grey is at least this
MID = (64, 192)         # the greys [64, 192) that a 0/255 mask keeps next to none of through JPEG
MAX_MID = 0.05          # a file with a larger share of them is a picture, not a binary mask
FRAME = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}   # the markers of a frame header (SOF0 ... SOF15)
BARE = frozenset(range(0xD0, 0xD9)) | {0x01}                # markers with no length after them


class _Masks:
    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls                 # one url per z plane
        self._size = _frame(self._bytes(0), urls[0])    # (Y, X) of the first mask; every file must match
        self._last: tuple[int, np.ndarray] | None = None    # the last mask made: the crops of one plane share it
        n = len(urls)
        self.axes = "zyx" if n > 1 else "yx"
        self.shape = ((n,) if n > 1 else ()) + self._size
        self.dtype = np.dtype(np.uint8)
        self.voxel_size_nm = None       # a JPEG's JFIF density is a print size, not a pixel size
        self.access = "plane"           # one file per plane: any y/x region costs decoding that whole mask

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if "z" not in self.axes:
            return self._mask(0)[y, x]
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._mask(range(len(self._urls))[z])[y, x]      # IndexError like numpy
        planes = [self._mask(k)[y, x] for k in range(len(self._urls))[z]]
        if planes:
            return np.stack(planes)
        blank = np.empty(self._size, np.uint8)[y, x]                # an empty z range, as numpy
        return np.empty((0, *blank.shape), np.uint8)

    def _bytes(self, k: int) -> bytes:
        """File k whole: by range where `io.open` can, staged where it cannot (a deflated zip member, a server
        without Range). `io` keeps what it has read, so the first file costs its bytes once."""
        try:
            with self._io.open(self._urls[k]) as fh:
                return fh.read()
        except NeedsFetch:
            return self._io.fetch(self._urls[k]).read_bytes()

    def _mask(self, k: int) -> np.ndarray:
        """Mask k as 0/1 (Y, X), checked against the first file."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        url = self._urls[k]
        data = self._bytes(k)
        size = _frame(data, url)            # refuses a colour JPEG before it is decoded
        if size != self._size:
            raise ValueError(f"{url} is {size[0]} x {size[1]} (height x width), the first mask "
                             f"{self._size[0]} x {self._size[1]}; all masks of one array must have one size "
                             "(bind masks of another size as another array)")
        grey = np.asarray(imagecodecs.jpeg_decode(data))
        if grey.shape != size or grey.dtype != np.uint8:
            raise ValueError(f"{url}: decoded as {grey.dtype} {grey.shape}, its header says uint8 {size}")
        mid = int(np.count_nonzero((grey >= MID[0]) & (grey < MID[1])))
        if mid > MAX_MID * grey.size:
            raise ValueError(f"{url}: {mid / grey.size:.1%} of its pixels are greys from {MID[0]} to {MID[1] - 1} "
                             f"(stored values {int(grey.min())} to {int(grey.max())}); a binary mask saved as JPEG "
                             f"has next to none (at most {MAX_MID:.0%} are taken), so this is a picture or a mask "
                             "of several classes, which this snippet does not threshold. Do the urls name the "
                             "masks?")
        mask = (grey >= THRESHOLD).astype(np.uint8)
        self._last = (k, mask)
        return mask


def _frame(data: bytes, what: str) -> tuple[int, int]:
    """(height, width) of a grey 8-bit JPEG, from its frame header; any other file raises."""
    if data[:2] != b"\xff\xd8":
        raise ValueError(f"{what} is not a JPEG (starts {data[:8]!r}); the urls name the JPEG masks, one each")
    i = 2
    while i + 4 <= len(data) and data[i] == 0xFF:
        marker = data[i + 1]
        if marker == 0xFF:                  # a fill byte before the marker
            i += 1
        elif marker in BARE:
            i += 2
        elif marker in FRAME and i + 10 <= len(data):
            bits, height, width, parts = struct.unpack_from(">BHHB", data, i + 4)
            if parts != 1:
                raise ValueError(f"{what} is a colour JPEG ({parts} components, {height} x {width}); this "
                                 "snippet reads grey masks (one component) only. Do the urls name the masks, "
                                 "not the pictures?")
            if bits != 8:
                raise ValueError(f"{what} is a {bits}-bit JPEG; this snippet reads 8-bit masks only")
            return height, width
        elif marker in (0xDA, 0xD9) or marker in FRAME:     # the scan, or the end, before any whole frame header
            break
        else:
            i += 2 + struct.unpack_from(">H", data, i + 2)[0]
    raise ValueError(f"{what}: no JPEG frame header in its {len(data)} bytes (cut short or damaged)")


def open_array(src: Source, io: IO) -> Array:
    urls = [u for url in src.urls for u in io.expand(url)]      # a glob url becomes its files, sorted by name
    if not urls:
        raise ValueError("no urls: each url names one JPEG mask (a file, a zip member or a glob over either)")
    if len(set(urls)) != len(urls):
        twice = sorted({u for u in urls if urls.count(u) > 1})
        raise ValueError(f"the urls (after glob expansion) name the same file twice: {twice[0]}"
                         + (f" and {len(twice) - 1} more" if len(twice) > 1 else ""))
    return _Masks(io, urls)
