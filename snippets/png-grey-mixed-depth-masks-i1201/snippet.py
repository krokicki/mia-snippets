"""Binary masks kept as grey PNGs whose bit depth differs from file to file, one file per z plane (zyx), from
plain URLs, zip members or files chosen by glob.

A writer that stores every image at the smallest bit depth that holds its values (ImageMagick does) turns one
series of masks into files of several kinds: a section that is pure black and white becomes a 1-bit file with
the samples 0 and 1, and a section in which a few pixels lie in between becomes an 8-bit file with 0, 255 and
those few. The stored samples of such a series do not mean the same from file to file. What does is a sample's
share of its own file's full scale, which is what a grey sample is in PNG: 1 of a 1-bit file is the white that
255 is of an 8-bit one.

Every file is read as that: a pixel is 1 where its sample is at least `threshold` of the file's full scale (half
unless given) and 0 elsewhere, `uint8`. A 1-bit file therefore comes as its stored samples, 0 and 1, whatever
the threshold, and a series of 1-bit files alone is the stored values.

`open_array` reads the first file's header only; `read` fetches and decodes the files it needs. A PNG is one
deflate stream from its first row, so a region of a plane costs its file.
"""
import math
import struct

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "png-grey-mixed-depth-masks-i1201"
SIGNATURE = b"\x89PNG\r\n\x1a\n"
HEAD = 33                           # the signature (8 bytes) and the IHDR chunk (length 4, type 4, data 13, CRC 4)
DEPTHS = (1, 2, 4, 8, 16)           # the bit depths of a grey PNG (colour type 0)
COLOURS = {2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
KEPT = (b"IHDR", b"IDAT", b"IEND")  # the chunks the decoder is given: what the samples are stored in


def _threshold(value: object) -> float:
    if value is None:
        return 0.5
    if type(value) not in (int, float) or not 0 < value <= 1:
        raise ValueError("params.threshold must be a number above 0 and at most 1, the share of a file's full "
                         "scale (1, 3, 15, 255 or 65535 by its bit depth) from which a pixel belongs to the mask; "
                         f"0.5 without it. Got {value!r}")
    return float(value)


def _header(head: bytes, url: str) -> tuple[int, int, int]:
    """(height, width, bit depth) from the first HEAD bytes of a grey PNG."""
    if head[:8] != SIGNATURE:
        raise ValueError(f"{url}: not a PNG file: it starts with {head[:8]!r}")
    if len(head) < HEAD or head[8:16] != b"\x00\x00\x00\rIHDR":
        raise ValueError(f"{url}: a PNG that does not start with a 13-byte IHDR chunk ({len(head)} bytes read)")
    width, height, depth, colour = struct.unpack(">IIBB", head[16:26])
    if colour != 0 or depth not in DEPTHS:
        raise ValueError(f"{url}: a {COLOURS.get(colour, f'colour type {colour}')} PNG of bit depth {depth}, "
                         f"{width}x{height}; {NAME} reads grey PNGs (colour type 0) of bit depth 1, 2, 4, 8 or 16 "
                         "as binary masks. A palette file's samples are indices into its colours and a colour "
                         "file has several samples per pixel: neither is a share of full scale")
    if not width or not height:
        raise ValueError(f"{url}: a PNG of {width}x{height} pixels")
    return height, width, depth


def _bare(data: bytes, url: str) -> bytes:
    """The file with its IHDR, IDAT and IEND chunks only, so the decoder returns the samples as they are stored:
    no transparency (tRNS), gamma, significant-bits or background chunk is there for it to apply. Raises
    ValueError for a file that ends inside a chunk or before its IEND, or that holds no IDAT."""
    out, pos, size, seen = [SIGNATURE], 8, len(data), set()
    while b"IEND" not in seen:
        if pos + 8 > size:
            raise ValueError(f"{url}: the file ends at byte {size}, before an IEND chunk: it is cut short")
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        end = pos + 12 + length
        if end > size:
            raise ValueError(f"{url}: the file ends at byte {size}, inside the {kind!r} chunk that starts at byte "
                             f"{pos} and ends at byte {end}: it is cut short")
        if kind in KEPT:
            out.append(data[pos:end])
            seen.add(kind)
        pos = end
    if b"IDAT" not in seen:
        raise ValueError(f"{url}: a PNG without pixel data: no IDAT chunk before its IEND")
    return b"".join(out)


def _samples(data: bytes, url: str, layout: tuple[int, int, int]) -> np.ndarray:
    """The file's stored samples, (Y, X): 0..1, 0..3 or 0..15 of a 1-, 2- or 4-bit file, not the 0..255 a decoder
    expands them to."""
    height, width, depth = layout
    bare = _bare(data, url)
    try:
        a = np.asarray(imagecodecs.png_decode(bare))
    except MemoryError:
        raise
    except Exception as e:
        raise ValueError(f"{url}: imagecodecs could not decode this PNG of {len(data)} bytes ({depth}-bit grey, "
                         f"{width}x{height} by its header): {type(e).__name__}: {e}") from e
    if a.shape != (height, width) or a.dtype != (np.uint16 if depth == 16 else np.uint8):
        raise ValueError(f"{url}: decoded as {a.dtype} {a.shape}, where its header says {depth}-bit grey "
                         f"({height}, {width})")
    if depth < 8:
        top = (1 << depth) - 1
        scale = 255 // top          # libpng expands 1/2/4-bit grey to 0..255: stored x 255, x 85 or x 17, exactly
        if not np.any(a % scale):
            a = a // scale          # (all zeros are the same either way)
        elif int(a.max()) > top:
            raise ValueError(f"{url}: a {depth}-bit grey PNG decoded to values that are neither 0..{top} nor "
                             f"multiples of {scale}; its stored samples cannot be told")
    return a


class _Masks:
    def __init__(self, io: IO, urls: list[str], threshold: float):
        self._io, self._urls, self._threshold = io, urls, threshold
        self._last: tuple[int, np.ndarray] | None = None        # the last file's mask: boxes on one plane share it
        height, width, _ = _header(self._bytes(urls[0], HEAD), urls[0])
        self._plane_shape = (height, width)                     # of every file; the bit depth is each file's own
        self.axes = "zyx" if len(urls) > 1 else "yx"
        self.shape: tuple[int, ...] = ((len(urls),) if len(urls) > 1 else ()) + self._plane_shape
        self.dtype = np.dtype(np.uint8)
        self.voxel_size_nm = None       # a pHYs chunk describes print size (72 dpi here), and one array is many files
        self.access = "plane"           # one deflate stream per file: any region of a plane costs its whole file

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in "yx")
        if "z" not in self.axes:
            return self._plane(0)[idx].copy()
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._urls))[sel])[idx].copy()     # IndexError out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._urls))[sel]]
        if not planes:
            return np.empty((0,) + np.empty(self._plane_shape, self.dtype)[idx].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """File k as (Y, X) 0/1: 1 where the sample is at least the threshold's share of this file's full scale."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        url = self._urls[k]
        data = self._bytes(url, None)
        layout = _header(data[:HEAD], url)
        if layout[:2] != self._plane_shape:
            raise ValueError(f"{url}: {layout[:2]} differs from the first file's {self._plane_shape} (y, x), "
                             f"{self._urls[0]}; all files of one array must have one height and width")
        full = (1 << layout[2]) - 1
        cut = max(1, math.ceil(self._threshold * full))
        plane = (_samples(data, url, layout) >= cut).astype(np.uint8)
        self._last = (k, plane)
        return plane

    def _bytes(self, url: str, limit: int | None) -> bytes:
        """The file's first `limit` bytes, or all of it: by range, or staged whole where ranges will not do (a
        deflated zip member, a server that ignores Range)."""
        try:
            with self._io.open(url) as fh:
                return fh.read() if limit is None else fh.read(limit)
        except NeedsFetch:
            with self._io.fetch(url).open("rb") as fh:
                return fh.read() if limit is None else fh.read(limit)


def _expand(urls: tuple[str, ...], io: IO) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) as its matching files, sorted by name; any other url as
    itself. The urls stay in binding order: z is the position in this list."""
    out = [u for url in urls for u in io.expand(url)]
    if not out:
        raise ValueError(f"{NAME} needs at least one url")
    if len(set(out)) != len(out):
        twice = sorted({u for u in out if out.count(u) > 1})
        raise ValueError(f"the urls (after glob expansion) name the same file twice: {', '.join(twice[:5])}")
    return out


def open_array(src: Source, io: IO) -> Array:
    threshold = _threshold(src.params.get("threshold"))
    return _Masks(io, _expand(src.urls, io), threshold)
