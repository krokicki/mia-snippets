"""A numbered series of grey PNG files over HTTP, one file per z plane, as zyx, where every file is checked
against its own chunks before it is decoded, and a file whose size the host stated short is asked for again.

Each url is a plain file url or a glob over an HTTP directory index (`<dir url>/::<glob>`); `io.expand` resolves
it. The files of one glob are ordered by the numbers in their names (mask_2.png before mask_10.png), the urls are
concatenated in binding order, and z is the position in that list. Values are the stored ones (a 0/255 mask
stays 0/255). This is what png-series-glob-i677 presents, read the same way:

- every step that makes requests (a directory index; one file's size request and read) is tried again when it
  fails in transit (a timeout, a dropped or cut connection, a proxy or gateway error, a 5xx, 429 or 408 answer, a
  body of another length than the file's size), 8 times over more than three minutes; a step that still fails
  raises an error that names its url;
- a file's bytes are walked chunk by chunk before the decoder sees them. Bytes that end before a chunk the file
  itself announces, or before its IEND, are short, and never reach the decoder.

What it adds: a host may state a file shorter than it is (ftp.ebi.ac.uk keeps, beside some files, a copy cut at
4096 bytes, and answers a size request from either). `io` asks a file's size once per job and per url and keeps
it, so the same url gives the same bytes for the rest of the job. A short file is therefore asked for again
under another spelling of its url, `<url>#ask=<n>`: the fragment is never sent, so the host gets the very
request it got before, and `io`, to which the spelling is a file it has not met, asks its size anew. ASKS asks in
all, WAITS apart. Each answer goes through the whole check; only a file that is short on every ask raises
`ShortFile`, which names the url and the bytes that came each time.
"""
import re
import struct
import time
import zlib
from typing import Callable, NamedTuple, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, HostNotAllowed, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "png-series-glob-i1728"
SIGNATURE = b"\x89PNG\r\n\x1a\n"
HEAD = 33                                # the signature and the IHDR chunk: 8 + (4 + 4 + 13 + 4) bytes
COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
COUNTER = re.compile(r"\d+(?=\D*$)")     # the last digit run of the file name
DIGITS = re.compile(r"(\d+)")
WAITS = (2, 4, 8, 16, 32, 64, 64)        # seconds before each further try of a step that failed in transit, and
#                                          before each further ask of a file that came short
ASKS = len(WAITS) + 1                    # asks of one file in all: its url, then the spellings #ask=2 ... #ask=8
T = TypeVar("T")


class ShortFile(RuntimeError):
    """A file that ends before something it announces itself, on every ask. `.url`, `.size` (the bytes of the
    last ask), `.what`, `.offset`, `.end`, `.sizes` (the bytes of each ask, in order)."""

    def __init__(self, url: str, size: int, what: str, offset: int, end: int, sizes: tuple[int, ...] = (),
                 seconds: float = 0.0, note: str = ""):
        asked = ""
        if len(sizes) > 1:
            came = (f"{size} bytes came each time" if len(set(sizes)) == 1
                    else "the bytes that came were " + ", ".join(map(str, sizes)))
            asked = (f"; the host was asked for the file {len(sizes)} times over {seconds:.0f} s, its size anew "
                     f"each time (as {_spelled(url, 1)} ... {_spelled(url, len(sizes) - 1)}), and {came}")
        super().__init__(f"{url}: short file: {size} bytes came, but its {what} starts at byte {offset} and ends "
                         f"at byte {end}{asked}{note}. The file is cut on the host, or where it is cached: "
                         "compare the size with the directory listing's")
        self.url, self.size, self.what, self.offset, self.end = url, size, what, offset, end
        self.sizes = sizes or (size,)


class TransitFailure(RuntimeError):
    """A step that still failed in transit after its last try; the message names the url and the last error."""


class _Header(NamedTuple):
    """What a PNG's IHDR chunk states."""
    width: int
    height: int
    depth: int
    colour: int
    interlace: int


def _spelled(url: str, ask: int) -> str:
    """The url of ask number `ask` (0 the first) of a file: the url itself, then the url with a fragment that
    numbers the ask. A fragment is not part of a request, so the host is asked what it was asked before; `io`
    keeps what it knows of a file by the url's text, so it asks the size again and keeps nothing of the last ask."""
    return url if ask == 0 else f"{url}{'&' if '#' in url else '#'}ask={ask + 1}"


def _member(url: str) -> bool:
    """Whether the url names a zip member (`<zip url>::<member>`): its size is the zip directory's, not an
    answer of the host's to this url, and a fragment would change the member's name."""
    return url.find("::", max(url.find("/", url.find("://") + 3), 0)) >= 0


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
    """`step()`, tried again after each of WAITS while it fails in transit; any other error is raised at once.
    What still fails names `url`."""
    started = time.monotonic()
    for attempt in range(len(WAITS) + 1):
        try:
            return step()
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
        self._ask: dict[int, int] = {}  # file -> the ask that gave it whole, so a later read starts there
        first = self._file(0, HEAD)[1]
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
        plane = self._plane(k)
        box = plane[y, x]
        return box if box.size == plane.size else box.copy()

    def _file(self, k: int, limit: int | None) -> tuple[bytes, _Header]:
        """File k's bytes and its IHDR: the whole file, walked to its IEND, or its first `limit` bytes, which
        must hold the IHDR. Bytes that come short are not the file: it is asked for again after each of WAITS
        under the next spelling of its url, whose size `io` asks anew, and every answer is checked alike. Each
        ask has the transit tries of `_retry`. A file short on its last ask raises ShortFile with every ask's
        size; any other error is raised at once."""
        url = self._urls[k]
        started, sizes = time.monotonic(), []
        for ask in range(self._ask.get(k, 0), ASKS):
            spelled = _spelled(url, ask)
            try:
                data, stated = _retry(lambda: _plain(self._io, spelled, limit), spelled)
                header = _header(data, url) if limit is not None else _checked(data, url, stated)
                self._ask[k] = ask
                return data, header
            except ShortFile as e:
                short = e
                sizes.append(e.size)
            except HostNotAllowed as e:
                if not sizes:       # the file's own url: the job may not read it at all
                    raise
                # a job without the host (it reads what an earlier job cached) holds the short bytes and no more
                raise ShortFile(url, short.size, short.what, short.offset, short.end, tuple(sizes),
                                time.monotonic() - started,
                                f"; this job may not ask the host again ({type(e).__name__}: {e})") from e
            if ask + 1 == ASKS or _member(url):
                raise ShortFile(url, short.size, short.what, short.offset, short.end, tuple(sizes),
                                time.monotonic() - started) from None
            time.sleep(WAITS[ask])
        raise AssertionError("unreachable")

    def _plane(self, k: int) -> np.ndarray:
        """File k, read whole, checked chunk by chunk and decoded: (Y, X) in the first file's shape and dtype."""
        url = self._urls[k]
        data, header = self._file(k, None)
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
