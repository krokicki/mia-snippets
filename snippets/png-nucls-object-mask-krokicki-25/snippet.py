"""A label only: one NuCLS mask PNG decoded into one `yx` plane of nucleus instance ids or of class codes.

A NuCLS mask (the `mask/` folders of the NuCLS datasets, written by HistomicsTK as a "labeled object mask") is an
8-bit RGB PNG whose samples are not colours: sample 0 is the object's class code, and samples 1 and 2 are two
numbers whose product is the object's id. One object is not a nucleus: the field of view, the region the
annotators were asked to fill, has class code 253 and lies under the nuclei. It becomes background here.

The first url is the mask. An optional second url is the mask's RGB image, of which only the PNG header is read:
the array then has the image's size, and a mask that is one row and/or one column smaller than its image is
placed at the image's top-left corner, the image's last row or column staying 0. `open_array` reads the two
headers (33 bytes each); `read` gets and decodes the whole mask.
"""
import time
from typing import Callable, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

LABELS = {
    "instance": "one id per nucleus, sample 1 x sample 2 (uint16)",
    "class": "the nucleus class code, sample 0 (uint8)",
}
FOV = 253                               # class code of the field of view: a region, not a nucleus
CLASSES = {                             # nucleus_GTcodes.csv, the table the datasets' data-format page links
    1: "tumor", 2: "fibroblast", 3: "lymphocyte", 4: "plasma_cell", 5: "macrophage", 6: "mitotic_figure",
    7: "vascular_endothelium", 8: "myoepithelium", 9: "apoptotic_body", 10: "neutrophil",
    11: "ductal_epithelium", 12: "eosinophil", 99: "unlabeled",
}
SHORT = 1                               # rows or columns a mask may lack at the end of its image's
SIGNATURE = b"\x89PNG\r\n\x1a\n"
HEADER = 33                             # signature (8) + IHDR chunk (4 length, 4 type, 13 data, 4 crc)
MODES = {0: "grey", 2: "RGB", 3: "palette", 4: "grey+alpha", 6: "RGBA"}
KEEP = 2                                # decoded planes kept: the instance and the class label of one mask
WAITS = 5                               # times a 429 is waited out before it is raised
WAIT = 60.0                             # seconds to wait when the 429 names no Retry-After
LONGEST = 120.0                         # and the longest one wait may be, whatever Retry-After says
T = TypeVar("T")

_planes: list[tuple[IO, tuple[str, str, tuple[int, int]], np.ndarray]] = []    # the last KEEP planes of the job


def _patiently(call: Callable[[], T]) -> T:
    """`call()`, again after a wait when the host answers 429 Too Many Requests: the harness's own retries leave
    a 4xx final, and a binding of many small files is where a host starts to count requests. Any other error,
    and the 429 after WAITS waits, is raised as it came."""
    for left in range(WAITS, -1, -1):
        try:
            return call()
        except Exception as e:
            response = getattr(e, "response", None)     # httpx.HTTPStatusError carries it; snippets import no httpx
            if not left or getattr(response, "status_code", None) != 429:
                raise
            try:
                wait = float(response.headers.get("retry-after"))
            except (AttributeError, TypeError, ValueError):     # absent, or an HTTP date
                wait = WAIT
            time.sleep(min(max(wait, 0.0), LONGEST))
    raise AssertionError("unreachable")


def _start(io: IO, url: str) -> bytes:
    try:
        with io.open(url) as fh:
            return fh.read(HEADER)
    except NeedsFetch:                  # a deflated zip member, or a server without Range: the whole file, staged
        with open(io.fetch(url), "rb") as fh:
            return fh.read(HEADER)


def _header(io: IO, url: str) -> tuple[int, int, int, int]:
    """(height, width, bit depth, colour type) from the file's IHDR chunk."""
    head = _patiently(lambda: _start(io, url))
    if len(head) < HEADER or head[:8] != SIGNATURE or head[12:16] != b"IHDR":
        raise ValueError(f"{url}: not a PNG file: it starts with {head[:8]!r}")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    if not width or not height:
        raise ValueError(f"{url}: a PNG of {width}x{height} pixels")
    return height, width, head[24], head[25]


def _counts(values: np.ndarray) -> str:
    codes, n = np.unique(values, return_counts=True)
    return ", ".join(f"{int(c)} ({CLASSES.get(int(c), 'fov' if c == FOV else 'not in the table')}): {int(k)} px"
                     for c, k in zip(codes, n))


class _Mask:
    def __init__(self, io: IO, mask: str, image: str | None, label: str):
        self._io, self._url, self._label = io, mask, label
        height, width, depth, colour = _header(io, mask)
        if colour != 2 or depth != 8:
            raise ValueError(f"{mask}: a {depth}-bit {MODES.get(colour, colour)} PNG; a NuCLS mask is 8-bit RGB "
                             "(sample 0 the class code, samples 1 and 2 the object id's factors)")
        self._mask_shape = (height, width)
        self.shape = self._mask_shape
        if image is not None:
            self.shape = _header(io, image)[:2]
            if not all(m <= i <= m + SHORT for m, i in zip(self._mask_shape, self.shape)):
                raise ValueError(
                    f"the mask is {height} rows x {width} columns and its image {self.shape[0]} x {self.shape[1]} "
                    f"({mask}, {image}). This snippet places a mask that has its image's size or lacks its last "
                    f"row and/or last column (at most {SHORT} of each); a larger mask, or a smaller one than "
                    "that, is not placed. Check that the two urls are one field of view, mask first; a pair "
                    "that does differ so is left out of the binding")
        self.axes = "yx"
        self.dtype = np.dtype(np.uint16 if label == "instance" else np.uint8)
        self.voxel_size_nm = None       # the file states none
        self.access = "file"            # a PNG decodes whole: any region costs fetching and decoding the mask

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in self.axes)
        return np.array(self._plane()[idx])         # a copy: the caller may write to it, the kept plane stays

    def _bytes(self) -> bytes:
        try:
            with self._io.open(self._url) as fh:
                return fh.read()
        except NeedsFetch:
            return self._io.fetch(self._url).read_bytes()

    def _plane(self) -> np.ndarray:
        """The label on the array's grid, (Y, X)."""
        key = (self._url, self._label, self.shape)
        for io, k, plane in _planes:
            if io is self._io and k == key:
                return plane
        a = np.asarray(imagecodecs.png_decode(_patiently(self._bytes)))
        if a.shape != self._mask_shape + (3,) or a.dtype != np.uint8:
            raise ValueError(f"{self._url}: decoded as {a.dtype} {a.shape}, its header says uint8 "
                             f"{self._mask_shape + (3,)}; a tRNS chunk (transparency the decoder turns into an "
                             "alpha sample) does that, and this snippet does not read such a file")
        code, first, second = a[:, :, 0], a[:, :, 1], a[:, :, 2]
        empty = a == 0
        torn = int(np.count_nonzero(empty.any(axis=2) != empty.all(axis=2)))
        if torn:
            raise ValueError(f"{self._url}: {torn} pixels have a zero in one or two of their three samples. In a "
                             "NuCLS mask a pixel is 0, 0, 0 (no object) or has a class code and both factors of "
                             "an object id, so this is not such a mask (an RGB image, perhaps: the mask is the "
                             "first url)")
        if np.any(~np.isin(code, [0, FOV, *CLASSES])):
            raise ValueError(f"{self._url}: sample 0 holds codes that are not NuCLS class codes: "
                             f"{_counts(code[code != 0])}. The table (nucleus_GTcodes.csv) has "
                             f"{', '.join(f'{c} {n}' for c, n in CLASSES.items())} and {FOV} for the field of view")
        nucleus = (code != 0) & (code != FOV)
        if self._label == "class":
            out = np.where(nucleus, code, 0).astype(np.uint8)
        else:
            pairs = np.unique((first.astype(np.uint16) << 8 | second)[nucleus])
            products = (pairs >> 8) * (pairs & 255)
            ids, n = np.unique(products, return_counts=True)
            if np.any(n > 1):
                clash = [f"{int(p >> 8)} x {int(p & 255)}" for p in pairs[np.isin(products, ids[n > 1])]]
                raise ValueError(f"{self._url}: objects with different factors have one product ({', '.join(clash)}), "
                                 "so sample 1 x sample 2, the id the dataset documents, would merge them. That "
                                 "takes 255 objects in one mask; this snippet does not read such a mask")
            out = np.where(nucleus, first.astype(np.uint16) * second, 0).astype(np.uint16)
        plane = np.zeros(self.shape, self.dtype)    # the image's last row or column, where the mask lacks it: 0
        plane[:out.shape[0], :out.shape[1]] = out
        _planes.append((self._io, key, plane))
        del _planes[:-KEEP]
        return plane


def open_array(src: Source, io: IO) -> Array:
    label = src.params.get("label")
    if label not in LABELS:
        raise ValueError(f"params.label must be one of {', '.join(f'{k!r} ({v})' for k, v in LABELS.items())}; "
                         f"got {label!r}")
    urls = [u for url in src.urls for u in io.expand(url)]
    if len(urls) not in (1, 2):
        raise ValueError(f"the urls name {len(urls)} files; this snippet takes the mask PNG and, to put the mask "
                         "on its image's grid, that image's PNG as a second url")
    return _Mask(io, urls[0], urls[1] if len(urls) == 2 else None, label)
