"""A numbered series of grey PNG files over HTTP, one file per z plane, as zyx, where every file is checked
against its own chunks before it is decoded.

Each url is a plain file url or a glob over an HTTP directory index (`<dir url>/::<glob>`); `io.expand` resolves
it. The files of one glob are ordered by the numbers in their names (mask_2.png before mask_10.png), the urls are
concatenated in binding order, and z is the position in that list. Values are the stored ones (a 0/255 mask
stays 0/255).

It is written for a host that drops and cuts connections over a pass of hundreds of files:

- every step that makes requests (a directory index; one file's read) is tried again when it fails in transit (a
  timeout, a dropped or cut connection, a proxy or gateway error, a 5xx, 429 or 408 answer, a body of another
  length than the file's size), 8 times over more than three minutes; a step that still fails raises an error
  that names its url;
- a file's bytes are walked chunk by chunk before the decoder sees them. Bytes that end before a chunk the file
  itself announces, or before its IEND, are a `ShortFile`, which names the url, the size that came and the chunk
  wanted, and never a decoder's error about its input stream.
"""
import re
import struct
import time
import zlib
from typing import Callable, NamedTuple, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "png-series-glob-i677"
SIGNATURE = b"\x89PNG\r\n\x1a\n"
HEAD = 33                                # the signature and the IHDR chunk: 8 + (4 + 4 + 13 + 4) bytes
COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
COUNTER = re.compile(r"\d+(?=\D*$)")     # the last digit run of the file name
DIGITS = re.compile(r"(\d+)")
WAITS = (2, 4, 8, 16, 32, 64, 64)        # seconds before each further try of a step that failed in transit
SHORT_TRIES = 3                          # reads of a file that is shorter than its chunks say, WAITS apart
T = TypeVar("T")


class ShortFile(RuntimeError):
    """A file that ends before something it announces itself: received short, or cut where it is kept."""

    def __init__(self, url: str, size: int, what: str, offset: int, end: int, tries: int = 1):
        again = f"; the same on each of {tries} reads" if tries > 1 else ""
        super().__init__(f"{url}: short file: {size} bytes came, but its {what} starts at byte {offset} and ends "
                         f"at byte {end}{again}. The host stated or sent a shorter file than this one is, or it "
                         "was cut where it is cached. A job keeps the size a host first states for a file, so "
                         "the reads of one job see the same bytes: read it in a new job, and compare the size "
                         "with the directory listing's")
        self.url, self.size, self.what, self.offset, self.end = url, size, what, offset, end


class TransitFailure(RuntimeError):
    """A step that still failed in transit after its last try; the message names the url and the last error."""


class _Header(NamedTuple):
    """What a PNG's IHDR chunk states."""
    width: int
    height: int
    depth: int
    colour: int
    interlace: int


def _transient(e: Exception) -> bool:
    """A failure worth asking again for: the HTTP client's transport errors (timeouts, a connection dropped or
    cut inside a body, a server that disconnects without an answer, a proxy that answers 502 for the host),
    5xx/429/408 answers, and the plain OSError `io` raises for a body of another length than the file's size.
    Told by class name, since a snippet may not import the client."""
    names = {c.__name__ for c in type(e).__mro__}
    status = getattr(getattr(e, "response", None), "status_code", None)
    if "TransportError" in names or "ProxyError" in names:
        return True
    if "HTTPStatusError" in names:
        return isinstance(status, int) and (status >= 500 or status in (408, 429))
    return type(e) is OSError and e.errno is None       # not FileNotFoundError and the like: those are final


def _retry(step: Callable[[], T], url: str) -> T:
    """`step()`, tried again after each of WAITS while it fails in transit, and up to SHORT_TRIES times in all
    while the file it reads is short; any other error is raised at once. What still fails names `url`."""
    started, shorts = time.monotonic(), 0
    for attempt in range(len(WAITS) + 1):
        try:
            return step()
        except ShortFile as e:
            shorts += 1
            if shorts >= SHORT_TRIES or attempt == len(WAITS):
                raise ShortFile(e.url, e.size, e.what, e.offset, e.end, shorts) from None
        except Exception as e:      # BudgetExceeded, HostNotAllowed, a 404, ValueError: not transient
            if not _transient(e):
                raise
            if attempt == len(WAITS):
                raise TransitFailure(f"{url}: {type(e).__name__}: {e} (still failing on try {attempt + 1}, "
                                     f"{time.monotonic() - started:.0f} s after the first)") from e
        time.sleep(WAITS[attempt])
    raise AssertionError("unreachable")


def _header(data: bytes, url: str) -> _Header:
    """The IHDR of a file from its first bytes (HEAD of them, or all there are). Raises ShortFile when they end
    inside the signature or the IHDR chunk, ValueError when they are no PNG or a PNG this snippet does not read."""
    size = len(data)
    if size < len(SIGNATURE) and SIGNATURE.startswith(data):
        raise ShortFile(url, size, "PNG signature", 0, len(SIGNATURE))
    if data[:8] != SIGNATURE:
        raise ValueError(f"{url}: not a PNG: the file starts with {data[:8]!r}")
    if size < HEAD:
        raise ShortFile(url, size, "IHDR chunk", 8, HEAD)
    length, kind = struct.unpack(">I4s", data[8:16])
    if kind != b"IHDR" or length != 13:
        raise ValueError(f"{url}: not a PNG this snippet reads: its first chunk is {kind!r} with {length} data "
                         "bytes, not IHDR with 13")
    width, height, depth, colour, _, _, interlace = struct.unpack(">IIBBBBB", data[16:29])
    if colour != 0 or depth not in (8, 16):
        raise ValueError(f"{url}: a {COLOURS.get(colour, f'colour type {colour}')} PNG of bit depth {depth}, "
                         f"{width}x{height}; {NAME} reads grey PNGs of bit depth 8 or 16 (colour type 0), whose "
                         "stored values the decoder returns unchanged. A decoder would rescale a 1-, 2- or 4-bit "
                         "file and replace a palette file's indices by colours; image-tiles-glob-i403 reads "
                         "colour PNGs as a c axis")
    if width == 0 or height == 0:
        raise ValueError(f"{url}: a PNG of {width}x{height} pixels")
    return _Header(width, height, depth, colour, interlace)


def _checked(data: bytes, url: str, stated: int | None) -> _Header:
    """The file's IHDR, after walking its chunks to IEND: each must lie inside the bytes that came and carry the
    CRC it states. Raises ShortFile for the first chunk that does not fit, and when fewer bytes were read than
    the handle states; ValueError for bytes that are whole and are not a PNG of this kind."""
    size = len(data)
    if stated is not None and size < stated:
        raise ShortFile(url, size, f"last byte, by the size of {stated} bytes its handle states", stated - 1, stated)
    header = _header(data, url)
    pos, pixels = 8, 0
    while True:
        if pos + 8 > size:
            what = "next chunk (no IEND chunk so far)" if pos == size else "next chunk's length and type"
            raise ShortFile(url, size, what, pos, pos + 8)
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        if not (kind.isalpha() and kind.isascii()) or length >= 1 << 31:
            raise ValueError(f"{url}: damaged PNG: the bytes at offset {pos} of {size} are no chunk (length "
                             f"{length}, type {kind!r}); the file is whole up to there and not a PNG after it")
        end = pos + 12 + length
        name = kind.decode("ascii")
        if end > size:
            raise ShortFile(url, size, f"{name} chunk ({length} data bytes)", pos, end)
        crc, = struct.unpack(">I", data[end - 4:end])
        if zlib.crc32(data[pos + 4:end - 4]) != crc:
            raise ValueError(f"{url}: damaged PNG: the {name} chunk at offset {pos} ({length} data bytes) does "
                             f"not have the CRC it states; {size} bytes were read")
        if kind == b"IDAT":
            pixels += length
        if kind == b"IEND":
            break
        pos = end
    if pixels == 0:
        raise ValueError(f"{url}: a PNG without pixel data: no IDAT chunk before its IEND at offset {pos}")
    return header


def _plain(io: IO, url: str, limit: int | None) -> tuple[bytes, int | None]:
    """(the file's first `limit` bytes, or all of them; the size its handle states). By range through io.open;
    staged whole by io.fetch when the host gives no size or ignores Range (NeedsFetch), with no stated size."""
    try:
        with io.open(url) as fh:
            stated = fh.seek(0, 2)
            fh.seek(0)
            want = stated if limit is None else min(limit, stated)
            data = b""
            while len(data) < want:
                more = fh.read(want - len(data))
                if not more:
                    break
                data += more
            return data, stated
    except NeedsFetch:
        with open(io.fetch(url), "rb") as fh:
            return (fh.read() if limit is None else fh.read(limit)), None


class _Series:
    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        first = _retry(lambda: _header(_plain(io, urls[0], HEAD)[0], urls[0]), urls[0])
        self._first = first
        self._plane_shape: tuple[int, int] = (first.height, first.width)
        nz = len(urls)
        self.shape: tuple[int, ...] = (nz, *self._plane_shape) if nz > 1 else self._plane_shape
        self.axes = "zyx" if nz > 1 else "yx"
        self.dtype = np.dtype("uint8" if first.depth == 8 else "uint16")
        self.voxel_size_nm = None       # a pHYs chunk describes print size, and one array is many files
        self.access = "plane"           # one deflate stream per file: any region of a plane costs its whole file

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if "z" not in self.axes:
            return self._box(0, y, x)
        sel = region.get("z", slice(None))
        if isinstance(sel, slice):
            planes = [self._box(k, y, x) for k in range(self.shape[0])[sel]]
            return np.stack(planes) if planes else np.empty((0, *self._plane_shape), self.dtype)[:, y, x]
        return self._box(range(self.shape[0])[sel], y, x)       # IndexError when out of range, like numpy

    def _box(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """The region of plane k, as its own array: a view would keep the whole decoded plane alive."""
        plane = _retry(lambda: self._plane(k), self._urls[k])
        box = plane[y, x]
        return box if box.size == plane.size else box.copy()

    def _plane(self, k: int) -> np.ndarray:
        """File k, read whole, checked chunk by chunk and decoded: (Y, X) in the first file's shape and dtype."""
        url = self._urls[k]
        data, stated = _plain(self._io, url, None)
        header = _checked(data, url, stated)
        if (header.height, header.width) != self._plane_shape or header.depth != self._first.depth:
            raise ValueError(f"{url}: {header.depth}-bit grey {(header.height, header.width)} differs from the "
                             f"first file's {self._first.depth}-bit grey {self._plane_shape} (y, x); all files "
                             "of one series must agree")
        try:
            a = np.asarray(imagecodecs.png_decode(data))
        except MemoryError:
            raise
        except Exception as e:      # every chunk is there with its CRC: the pixel stream itself is wrong
            raise ValueError(f"{url}: damaged PNG: its chunks are whole ({len(data)} bytes, CRCs right) and "
                             f"imagecodecs raised {type(e).__name__}: {e}") from e
        if a.shape != self._plane_shape or a.dtype != self.dtype:
            raise ValueError(f"{url}: decoded to {a.dtype} {a.shape}, not {self.dtype} {self._plane_shape} as "
                             "its IHDR says of a grey image (a tRNS chunk makes the decoder add an alpha "
                             "sample); this snippet does not read it")
        return a


def _natural(url: str) -> list[tuple[int, str]]:
    """Sort key that compares the digit runs of a name as numbers: mask_2.png < mask_10.png."""
    return [(int(part), "") if part.isdigit() else (-1, part) for part in DIGITS.split(url)]


def _counter(url: str) -> int | None:
    """The number of a file in its series: the last digit run of the file name, or None without one."""
    m = COUNTER.search(url, url.rfind("/") + 1)
    return int(m.group()) if m else None


def _absent(numbers: list[int | None]) -> str:
    """The numbers between the lowest and the highest that no file carries, as text for the count error."""
    known = [n for n in numbers if n is not None]
    if len(known) != len(numbers) or not known or max(known) - min(known) > 10 ** 6:
        return ""
    gaps = sorted(set(range(min(known), max(known) + 1)) - set(known))
    if not gaps:
        return f"; the files carry every number from {min(known)} to {max(known)}"
    shown = ", ".join(map(str, gaps[:20])) + (", ..." if len(gaps) > 20 else "")
    return f"; no file carries {len(gaps)} of the numbers from {min(known)} to {max(known)}: {shown}"


def _files(src: Source, io: IO, count: int | None) -> list[str]:
    """The planes' file urls in z order: each url's files in number order, the urls in binding order."""
    files: list[str] = []
    for url in src.urls:
        files += sorted(_retry(lambda: io.expand(url), url), key=_natural)
    if not files:
        raise ValueError(f"{NAME} needs at least one url")
    if len(set(files)) != len(files):
        raise ValueError("the urls name the same file twice")
    numbers = [_counter(f) for f in files]
    if count is not None and len(files) != count:
        raise ValueError(f"the urls stand for {len(files)} files ({files[0]} ... {files[-1]}), params.count "
                         f"says {count}{_absent(numbers)}")
    if len(files) > 1:
        # the order check: a folder out of place in the binding would shuffle z silently
        for a, b, fa, fb in zip(numbers, numbers[1:], files, files[1:]):
            if a is None or b is None:
                raise ValueError(f"{fa if a is None else fb}: no number in the file name to order the series by")
            if b <= a:
                raise ValueError(f"{fb} (number {b}) follows {fa} (number {a}): the file numbers must increase "
                                 "along the urls; put the urls in series order")
    return files


def open_array(src: Source, io: IO) -> Array:
    count = src.params.get("count")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be a positive integer, the number of files the urls stand for, "
                         f"got {count!r}")
    return _Series(io, _files(src, io, count))
