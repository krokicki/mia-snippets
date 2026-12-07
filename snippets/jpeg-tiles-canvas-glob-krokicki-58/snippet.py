"""JPEG images of differing height and width, one file each, chosen by glob from an HTTP directory index or a
zip's members (or listed one by one), one image per z plane. An array has one shape, so every plane is
`params.canvas` (height, width): an image's pixels sit unchanged in the centre of its plane and the rest of the
plane is 0. Nothing is cropped or resampled: an image larger than the canvas raises.

The canvas is the one thing the binding cannot know without looking at every file, so the snippet measures it
when asked to: without `params.canvas`, or with one that an image does not fit, it reads the frame header of
every file of the array (no pixel is decoded) and raises an error that names the largest height and the largest
width, which is the canvas to give.

A colour JPEG's samples (R, G, B) are the c axis. Files are opened lazily: `open_array` lists the files and
decodes the first one; `read` fetches the files it needs.
"""
from typing import BinaryIO

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SOI = b"\xff\xd8"
# the frame headers SOF0 to SOF15, which hold the height and width; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC) are
# other segments in the same range
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})    # markers with no length field: TEM, RSTn, SOI
STEP = 1 << 16      # bytes read at a time while looking for the frame header: it lies in the first few hundred
#                     bytes unless an EXIF block, a thumbnail or a colour profile precedes it
KINDS = {2: "grey", 3: "colour"}


def _frame_size(fh: BinaryIO, url: str) -> tuple[int, int]:
    """(height, width) from the JPEG's frame header (SOFn), walking the segments before it. Only the bytes up to
    that header are read; nothing is decoded."""
    buf = fh.read(STEP)
    if buf[:2] != SOI:
        raise ValueError(f"{url} is not a JPEG (starts {buf[:4]!r})")
    pos = 2
    while True:
        while len(buf) < pos + 9:       # a marker, its length and the 5 bytes of a frame header that give the size
            more = fh.read(max(STEP, pos + 9 - len(buf)))
            if not more:
                raise ValueError(f"{url}: the JPEG ends after {len(buf)} bytes, before a frame header (SOF)")
            buf += more
        if buf[pos] != 0xFF:
            raise ValueError(f"{url}: no JPEG marker at byte {pos} (found {buf[pos:pos + 2]!r})")
        marker = buf[pos + 1]
        if marker == 0xFF:              # a fill byte before a marker
            pos += 1
        elif marker in BARE:
            pos += 2
        elif marker in SOF:             # FF Cn, length (2), precision (1), height (2), width (2)
            h, w = int.from_bytes(buf[pos + 5:pos + 7], "big"), int.from_bytes(buf[pos + 7:pos + 9], "big")
            if h == 0 or w == 0:        # height 0 means a DNL segment after the first scan gives it
                raise ValueError(f"{url}: the JPEG's frame header gives {h}x{w} (height x width); a height that "
                                 "is defined after the scan (DNL) is not read")
            return h, w
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{url}: the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(buf[pos + 2:pos + 4], "big")


class _Canvas:
    access = "plane"            # one file per z plane: any y/x region costs fetching and decoding that whole image
    voxel_size_nm = None        # a JPEG's JFIF density is a print size, not a pixel size

    def __init__(self, io: IO, urls: list[str], canvas: tuple[int, int] | None):
        self._io, self._urls = io, urls
        if canvas is None:
            raise ValueError("params.canvas is missing: [height, width] of every plane, at least the largest "
                             f"height and the largest width among the array's images. {self._measured()}")
        self._canvas = canvas
        first = self._decode(0)
        self._ndim, self.dtype = first.ndim, np.dtype(first.dtype)      # every file must match both
        self.axes = "zcyx" if first.ndim == 3 else "zyx"
        self._plane_shape = ((3,) if first.ndim == 3 else ()) + canvas
        self.shape = (len(urls), *self._plane_shape)
        # the last plane built (the c planes of one file share it); a first file larger than the canvas raises here
        self._last: tuple[int, np.ndarray] = (0, self._place(0, first))

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._urls))[z])[idx]      # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._urls))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self._plane_shape, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k: image k centred on a canvas of zeros."""
        if self._last[0] != k:
            self._last = (k, self._place(k, self._decode(k)))
        return self._last[1]

    def _place(self, k: int, img: np.ndarray) -> np.ndarray:
        """`img`, the decoded image of file k, on a canvas of zeros: (Y, X), or (C, Y, X) with its samples as c.
        Raises when the image is larger than the canvas or differs from the first file in dtype or kind."""
        if img.ndim != self._ndim or img.dtype != self.dtype:
            raise ValueError(f"{self._urls[k]}: a {KINDS[img.ndim]} {img.dtype} image, but the first file is "
                             f"{KINDS[self._ndim]} {self.dtype}; all files of one array must agree")
        (h, w), (H, W) = img.shape[:2], self._canvas
        if h > H or w > W:
            raise ValueError(f"{self._urls[k]}: the image is {h}x{w} (height x width), larger than params.canvas "
                             f"{H}x{W}; nothing is cropped. {self._measured()}")
        y, x = (H - h) // 2, (W - w) // 2
        plane = np.zeros(self._plane_shape, self.dtype)
        if img.ndim == 2:
            plane[y:y + h, x:x + w] = img
        else:
            plane[:, y:y + h, x:x + w] = np.moveaxis(img, 2, 0)
        return plane

    def _decode(self, k: int) -> np.ndarray:
        """The decoded image of file k as stored: (Y, X) or (Y, X, 3)."""
        url = self._urls[k]
        try:
            with self._io.open(url) as fh:
                data = fh.read()
        except NeedsFetch:      # a deflated zip member, or a server without Range: stage the whole file
            data = self._io.fetch(url).read_bytes()
        if data[:2] != SOI:
            raise ValueError(f"{url} is not a JPEG (starts {data[:4]!r})")
        a = np.asarray(imagecodecs.jpeg_decode(data))
        if a.ndim not in (2, 3) or (a.ndim == 3 and a.shape[2] != 3):
            raise ValueError(f"{url}: decoded as {a.dtype} {a.shape}; this snippet reads grey (Y, X) and "
                             "three-sample (Y, X, 3) JPEGs only")
        return a

    def _measured(self) -> str:
        """What the canvas has to hold, from the frame header of every file of the array: one read per file, and
        only on the way to an error, so that the error names the canvas to give."""
        sizes = []
        for url in self._urls:
            try:
                with self._io.open(url) as fh:
                    sizes.append(_frame_size(fh, url))
            except NeedsFetch:
                with open(self._io.fetch(url), "rb") as fh:
                    sizes.append(_frame_size(fh, url))
        hs, ws = [s[0] for s in sizes], [s[1] for s in sizes]
        kh, kw = int(np.argmax(hs)), int(np.argmax(ws))
        return (f"Measured from the JPEG frame header of each of the array's {len(sizes)} files: heights "
                f"{min(hs)} to {hs[kh]} (the tallest is {self._urls[kh]}, {hs[kh]}x{ws[kh]}), widths {min(ws)} to "
                f"{ws[kw]} (the widest is {self._urls[kw]}, {hs[kw]}x{ws[kw]}), height x width. The smallest "
                f"canvas that holds them all is canvas: [{hs[kh]}, {ws[kw]}]")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    canvas = src.params.get("canvas")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "leave it out to have the error name the largest height and width among the files")
    urls = [u for url in src.urls for u in io.expand(url)]      # a glob's files sorted by name, urls in binding order
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return _Canvas(io, urls, (canvas[0], canvas[1]) if canvas is not None else None)
