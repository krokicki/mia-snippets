"""A numbered series of single-page grey TIFF files over HTTP, one file per z plane, as zyx, where every file is
checked against its own header before a pixel of it is used, and a host that answers a file's url from something
that is not the file is waited out.

Each url is a plain file url or a glob over an HTTP directory index (`<dir url>/::<glob>`); `io.expand` resolves
it. The files of one glob are ordered by the numbers in their names (image2.tif before image10.tif), the urls
are concatenated in binding order, and z is the position in that list. This is what
tiff-series-glob-checked-i584 presents, with the same check: the header, the first IFD, every tag value kept
outside the IFD and every strip or tile must lie inside the size the host states. Rows are read from the strips
that hold them.

What differs is what is done when the host's answer is not the file. ftp.ebi.ac.uk answers a file's url in turns,
for minutes at a time, from something shorter: a copy cut at 4096 bytes, or a redirect to the url with a trailing
slash and there a 951-byte Apache `Index of` page. A step that makes requests (a directory index; the first look
at a file: its size, header, IFD and strip table; a read of rows) is tried again after 2, 4, 8, 16, 32, 64 and
64 s, then after 60 s and every 120 s, until a try that began `params.patience_s` seconds (2400 unless the
binding says otherwise) or more after the step's first fails as well. Tried again are:

- what fails in transit: a timeout, a dropped or cut connection, a proxy or gateway error, a 5xx, 429 or 408
  answer, a body of another length than was asked for;
- what the host answers in place of the file: a 416 for a range (every range asked for lies inside the size
  stated), an error status for the url with a trailing slash, a body that starts with `<`, a size below what the
  file's own header, IFD and strip table reach, and, once a file of the series has come by range, a range answered
  with a whole body or a file stated without a size. Such a file is never fetched whole.

`io` keeps the size a job first hears for a url, by the url's text. A first look that was answered with something
that is not the file is therefore made again under another spelling of the url, `<url>#ask=<n>`: a fragment is
not sent, the host gets the request it got before, and `io` asks the size anew. The size and the strip offsets of
a look that came good are the file's from then on: reads go to that spelling, and no later answer replaces them.

Raised at once: a 404 and any other status not named above, the byte cap, a host that is not allowed, a body
that is neither a TIFF nor a page of the host's, a TIFF this reader does not read, a file whose shape or dtype
differs from the first.
"""
import re
import struct
import time
from collections import OrderedDict
from io import RawIOBase
from pathlib import Path
from typing import Any, BinaryIO, Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-series-glob-wait-i1743"
COUNTER = re.compile(r"\d+(?=\D*$)")     # the last digit run of the file name
DIGITS = re.compile(r"(\d+)")
WAITS = (2, 4, 8, 16, 32, 64, 64)        # seconds before each of the first further tries of a step
SLOW = (60, 120)                         # seconds before each try after those, the last value for every later one
PATIENCE = 2400                          # seconds: a try begun this long after its step's first, or later, is the
#                                          last, unless params.patience_s says otherwise
KEPT = 4                                 # files whose page and strip table are held; the others keep ask and size
GAP = 1 << 16                            # bytes between two strips that are still asked for in one read
BATCH = 64 << 20                         # bytes of strips asked for in one read, of a box that covers more
QUOTED = 64                              # bytes of a body that an error quotes
JPEG = (6, 7, 33007, 34892)              # compressions whose strips need the page's tables: decoded by tifffile
MAGICS = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")       # how a TIFF or a BigTIFF starts, in either byte order
# bytes per value of each TIFF field type (TIFF 6.0 and BigTIFF); a type not listed is taken as 1 byte per value
TYPE_BYTES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4, 16: 8, 17: 8, 18: 8}
T = TypeVar("T")
_ASKS: dict[str, int] = {}               # url -> the ask (0 the first) that gave the file in this process, where it
#                                          was not the first: another open of the series starts there


class TransitFailure(RuntimeError):
    """A step that still failed on its last try. The message names the url, each kind of answer with its status
    or size and how often it came, the last answer, and the time spent. `.url`, `.answers` (kind -> tries),
    `.tries`, `.seconds`."""

    def __init__(self, url: str, answers: dict[str, int], tries: int, seconds: float, last: str, patience: float):
        self.url, self.answers, self.tries, self.seconds = url, dict(answers), tries, seconds
        kinds = "; ".join(f"{n} x {what}" for what, n in answers.items())
        minutes = f" ({seconds / 60:.0f} min)" if seconds >= 120 else ""
        host = ""
        if any(isinstance(e, str) and e.startswith(ANSWER) for e in answers):
            host = (" The host answered with something that is not the file: ftp.ebi.ac.uk answers a file's url "
                    "in turns, for minutes at a time, from a copy cut at 4096 bytes or as if it were a directory "
                    "(a redirect to the url with a trailing slash, an 'Index of' page, a 416 for a range). The "
                    "file is not gone and the record is not wrong: a later job reads it, and a larger "
                    "params.patience_s waits longer")
        super().__init__(f"{url}: still failing on try {tries}, {seconds:.0f} s{minutes} after the first "
                         f"(params.patience_s {patience:g}). The answers: {kinds}. The last: {last}.{host}")


class ShortFile(TransitFailure):
    """A file that the host stated, on the last try too, shorter than its own header, IFD or strip table reach.
    `.size`, `.what`, `.offset`, `.end` are the last answer's."""

    size, what, offset, end = 0, "", 0, 0


ANSWER = "the host's answer: "           # how the kind of an answer that is not the file starts


class _HostAnswer(RuntimeError):
    """An answer that is not the file: the host's own page, a copy cut short, what a host says of a url it takes
    for a directory. The step is tried again. `.kind` is what the giving-up error counts it under."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = ANSWER + kind


class _Short(_HostAnswer):
    """The size stated is below something the file's own header points at."""

    def __init__(self, url: str, size: int, what: str, offset: int, end: int):
        super().__init__(f"a size of {size} bytes, below what the file's own header, IFD and strips reach",
                         f"{url}: short file: {size} bytes are stated, but its {what} is at offset {offset} and "
                         f"ends at byte {end}")
        self.size, self.what, self.offset, self.end = size, what, offset, end


def _member(url: str) -> bool:
    """Whether the url names a zip member (`<zip url>::<member>`): its size is the zip directory's, not an
    answer of the host's to this url, and a fragment would change the member's name."""
    return url.find("::", max(url.find("/", url.find("://") + 3), 0)) >= 0


def _spelled(url: str, ask: int) -> str:
    """The url of ask number `ask` (0 the first) of a file: the url itself, then the url with a fragment that
    numbers the ask. A fragment is not part of a request, so the host is asked what it was asked before; `io`
    keeps what it knows of a file by the url's text, so it asks the size again and holds nothing of the last ask."""
    return url if ask == 0 or _member(url) else f"{url}{'&' if '#' in url else '#'}ask={ask + 1}"


def _status(e: Exception) -> int | None:
    status = getattr(getattr(e, "response", None), "status_code", None)
    return status if isinstance(status, int) else None


def _asked(e: Exception) -> str:
    """The url of the request an HTTP error answers, without its fragment and query; '' where it names none."""
    asked: Any = getattr(getattr(e, "request", None), "url", None)
    return "" if asked is None else str(asked).split("#")[0].split("?")[0]


def _slashed(e: Exception, url: str) -> bool:
    """Whether an HTTP error answers a request for the file's url with a trailing slash: `io` follows redirects,
    so the host sent the file's url there, as it sends a directory's."""
    return _asked(e).endswith("/") and not url.split("#")[0].split("?")[0].endswith("/")


def _transit(e: Exception, url: str) -> str | None:
    """How a failure is worth asking again for, or None where it is final. `transit`: the HTTP client's transport
    errors (timeouts, a connection dropped or cut inside a body, a proxy that answers 502 for the host), 5xx, 429
    and 408 answers, and the plain OSError that `io` and this reader raise for a body of the wrong length.
    `answer`: the host answered with something that is not the file (_HostAnswer; a 416, as every range this
    reader asks for lies inside the size stated; an error status for the file's url with a trailing slash). The
    client's errors are told by class name, since a snippet may not import the client."""
    names = {c.__name__ for c in type(e).__mro__}
    status = _status(e)
    if isinstance(e, _HostAnswer):
        return "answer"
    if "TransportError" in names or "ProxyError" in names:
        return "transit"
    if "HTTPStatusError" in names and status is not None:
        if status >= 500 or status in (408, 429):
            return "transit"
        return "answer" if status == 416 or (status >= 400 and _slashed(e, url)) else None
    return "transit" if type(e) is OSError and e.errno is None else None    # not FileNotFoundError and the like


def _kind(e: Exception, url: str) -> str:
    """What the giving-up error counts a failure under: its status or size, without what differs try by try."""
    status = _status(e)
    if isinstance(e, _HostAnswer):
        return e.kind
    if status == 416:
        said: Any = getattr(getattr(e, "response", None), "headers", {})
        held = re.fullmatch(r"(?:bytes )?\*/(\d+)", str(said.get("content-range", "")) if said else "")
        return (f"{ANSWER}status 416 for a range inside the size stated"
                + (f", from something of {held[1]} bytes" if held else ""))
    if status is not None and _slashed(e, url):
        return f"{ANSWER}status {status} for the url with a trailing slash"
    if status is not None:
        return f"status {status}"
    if type(e) is OSError:
        got = re.search(r"got (\d+)\b", str(e))
        return f"a body of {got[1]} bytes where more were asked for" if got else "a body of another length"
    return type(e).__name__


def _said(e: Exception, url: str) -> str:
    """A failure on one line, with the status and the url of the request where an HTTP error carries them."""
    said = " ".join(str(e).split())
    if isinstance(e, _HostAnswer):
        return said
    said = f"{type(e).__name__}: {said}"
    if _status(e) is not None and _asked(e):
        said += f" [status {_status(e)} for {_asked(e)}"
        said += (", the file's url with a trailing slash: the host redirected it there, as it does a directory's]"
                 if _slashed(e, url) else "]")
    return said


def _pause(tries: int) -> int:
    """Seconds to wait after a step's try number `tries` (1 the first) failed: WAITS in turn, then SLOW in turn,
    then SLOW's last value for as long as the tries go on."""
    return WAITS[tries - 1] if tries <= len(WAITS) else SLOW[min(tries - len(WAITS), len(SLOW)) - 1]


def _patient(step: Callable[[], T], url: str, patience: float, failed: Callable[[str], None] | None = None) -> T:
    """`step()`, tried again while it fails in a way `_transit` names, `_pause` apart; a try that began `patience`
    seconds or more after the first is the last, and the first len(WAITS) + 1 tries are always made. Any other
    error (the byte cap, a host that is not allowed, a 404, what a file holds) is raised at once. `failed` hears
    the kind of each failure that is tried again. What still fails names `url`, each kind of answer and the time."""
    started = time.monotonic()
    tries, answers = 0, {}
    while True:
        began = time.monotonic()
        tries += 1
        try:
            return step()
        except Exception as e:      # BudgetExceeded, HostNotAllowed, a 404, ValueError, MemoryError: at once
            kind = _transit(e, url)
            if kind is None:
                raise
            what = _kind(e, url)
            answers[what] = answers.get(what, 0) + 1
            if tries > len(WAITS) and began - started >= patience:
                spent = time.monotonic() - started
                if isinstance(e, _Short):
                    short = ShortFile(url, answers, tries, spent, _said(e, url), patience)
                    short.size, short.what, short.offset, short.end = e.size, e.what, e.offset, e.end
                    raise short from e
                raise TransitFailure(url, answers, tries, spent, _said(e, url), patience) from e
            if failed is not None:
                failed(kind)
        time.sleep(_pause(tries))


class _Bytes(RawIOBase):
    """Bytes [0, size) of a file as a file object for tifffile: every read is `get(start, end)`, which gives
    exactly those bytes or raises."""

    def __init__(self, get: Callable[[int, int], bytes], size: int):
        super().__init__()
        self._get, self._size, self._pos = get, size, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self._size)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        end = self._size if n is None or n < 0 else min(self._size, self._pos + n)
        if end <= self._pos:
            return b""
        data = self._get(self._pos, end)
        self._pos = end
        return data

    def readall(self) -> bytes:
        return self.read()

    def readinto(self, b: Any) -> int:
        m = memoryview(b).cast("B")     # len and slicing in bytes, whatever b's item type (numpy arrays)
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)


class _File:
    """One file of the series as a look found it: the spelling it was asked for under, the size stated, the
    staged copy where its host cannot be read by range, and, once the look came good, its page and strips."""

    def __init__(self, spelling: str, size: int, local: Path | None):
        self.spelling, self.size, self.local = spelling, size, local
        self.settled = False            # whether the look came good: size and offsets stay
        self.fh: BinaryIO | None = None
        self.tif: tifffile.TiffFile | None = None
        self.page: tifffile.TiffPage | None = None
        self.strips: tuple[int, bool] | None = None

    def close(self) -> None:
        try:
            if self.tif is not None:
                self.tif.close()
        finally:
            if self.fh is not None:
                self.fh.close()


def _check_header(fh: BinaryIO, url: str, size: int, quoted: str) -> None:
    """Checks that the TIFF header, the first IFD and every tag value kept outside the IFD lie inside `size`.
    Raises _Short for the one that reaches furthest past the end, ValueError for bytes that are no TIFF."""
    head = fh.read(min(size, 16)) if size else b""
    if size < 8:
        if size == 0 or any(magic.startswith(head[:4]) for magic in MAGICS):
            raise _Short(url, size, "TIFF header", 0, 8)
        raise ValueError(f"{url}: not a TIFF, and not a page of the host's: {quoted}")
    order = {b"II": "<", b"MM": ">"}.get(head[:2])
    version = struct.unpack(f"{order}H", head[2:4])[0] if order else None
    if version == 42:
        ifd, count_fmt, entry_fmt, inline = struct.unpack(f"{order}I", head[4:8])[0], "H", "HHII", 4
    elif version == 43 and size >= 16:
        ifd, count_fmt, entry_fmt, inline = struct.unpack(f"{order}Q", head[8:16])[0], "Q", "HHQQ", 8
    elif version == 43:
        raise _Short(url, size, "BigTIFF header", 0, 16)
    else:
        raise ValueError(f"{url}: not a TIFF, and not a page of the host's: {quoted}")
    if ifd == 0:
        raise ValueError(f"{url}: a TIFF whose header names no first IFD (offset 0): it holds no page")
    count_bytes, entry_bytes = struct.calcsize(f"={count_fmt}"), struct.calcsize(f"={entry_fmt}")
    if ifd + count_bytes > size:
        raise _Short(url, size, "first IFD", ifd, ifd + count_bytes)
    fh.seek(ifd)
    n = struct.unpack(f"{order}{count_fmt}", fh.read(count_bytes))[0]
    end = ifd + count_bytes + n * entry_bytes + inline       # the entries and the offset of the next IFD
    if end > size:
        raise _Short(url, size, f"first IFD ({n} tags)", ifd, end)
    entries = fh.read(n * entry_bytes)
    worst: tuple[int, int, int] | None = None                # (end, offset, tag) of the value that reaches furthest
    for i in range(n):
        tag, kind, count, value = struct.unpack_from(f"{order}{entry_fmt}", entries, i * entry_bytes)
        nbytes = count * TYPE_BYTES.get(kind, 1)
        if nbytes > inline and value + nbytes > size and (worst is None or value + nbytes > worst[0]):
            worst = (value + nbytes, value, tag)
    if worst is not None:
        raise _Short(url, size, f"value of tag {worst[2]}", worst[1], worst[0])
    fh.seek(0)


class _Series:
    def __init__(self, io: IO, urls: list[str], patience: float = PATIENCE):
        self._io, self._urls, self._patience = io, urls, patience
        self._asks: dict[int, int] = {}     # file -> the ask its next look is made under
        self._sizes: dict[int, int] = {}    # file -> the size of the look that came good: never replaced
        self._looks: OrderedDict[int, _File] = OrderedDict()    # the last KEPT files looked at, with their pages
        self._ranged = False                # whether a file of the series has come by range: none is staged then
        self._page_shape: tuple[int, ...] | None = None
        self._file_dtype = np.dtype("uint8")
        first = self._wait(lambda: self._file(0), 0)
        assert first.page is not None
        self._page_shape, self._file_dtype = tuple(first.page.shape), np.dtype(first.page.dtype)
        nz, (ny, nx) = len(urls), self._page_shape
        by_rows = first.strips is not None and (first.strips[1] or first.strips[0] < ny)
        self.shape: tuple[int, ...] = (nz, ny, nx) if nz > 1 else (ny, nx)
        self.axes = "zyx" if nz > 1 else "yx"
        self.dtype = self._file_dtype
        self.voxel_size_nm = None       # plain TIFF resolution tags describe print size, not pixels
        # a read costs the strips under its rows; a page that decodes whole, or a file its host does not give
        # by range, costs the plane
        self.access = "chunk" if by_rows and first.local is None else "plane"

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        assert self._page_shape is not None
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if "z" not in self.axes:
            return self._plane(0, y, x)
        sel = region.get("z", slice(None))
        if isinstance(sel, slice):
            planes = [self._plane(k, y, x) for k in range(self.shape[0])[sel]]
            return np.stack(planes) if planes else np.empty((0, *self._page_shape), self.dtype)[:, y, x]
        return self._plane(range(self.shape[0])[sel], y, x)     # IndexError when out of range, like numpy

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        return self._wait(lambda: self._read_file(k, y, x), k)

    # -- the tries

    def _wait(self, step: Callable[[], T], k: int) -> T:
        return _patient(step, self._urls[k], self._patience, lambda kind: self._another(k, kind))

    def _another(self, k: int, kind: str) -> None:
        """After a failed try on file k. While no look at the file has come good, an answer that was not the
        file makes the next look another ask, under a spelling whose size `io` has not heard; what failed on the
        way (a 502, a timeout) is asked again under the same, of which `io` keeps what came. Once a look came
        good its spelling stays."""
        if kind == "answer" and k not in self._sizes:
            self._asks[k] = self._asks.get(k, _ASKS.get(self._urls[k], 0)) + 1

    # -- one file

    def _file(self, k: int) -> _File:
        """File k, looked at: from those held, or by a look, made once."""
        f = self._looks.get(k)
        if f is not None:
            self._looks.move_to_end(k)
            return f
        f = self._look(k)
        self._looks[k] = f
        while len(self._looks) > KEPT:
            self._looks.popitem(last=False)[1].close()
        return f

    def _look(self, k: int) -> _File:
        """One look at file k: its size, then its header, IFD and strip table, each judged (_parse). A file with
        no size, or whose first range is answered with a whole body, is staged whole and judged as a body, but
        only while no file of the series has come by range: after that such an answer is not the file's, and
        nothing is fetched for it."""
        url = self._urls[k]
        ask = self._asks.get(k, _ASKS.get(url, 0))
        spelling = _spelled(url, ask)
        f: _File | None = None
        try:
            try:
                with self._io.open(spelling) as fh:
                    f = _File(spelling, fh.seek(0, 2), None)
            except NeedsFetch as e:
                if self._ranged:
                    raise _HostAnswer("no size stated for the file",
                                      f"{url}: the size request was answered without a size ({_line(e)}), after "
                                      "files of the series had come by range: not the file's answer, and "
                                      "nothing is fetched whole for it") from e
                f = self._staged(spelling)
            kept = self._sizes.get(k)
            if kept is not None and f.size != kept:
                raise _HostAnswer(f"a size of {f.size} bytes for a file that was {kept}",
                                  f"{url}: {f.size} bytes are stated for the file, and {kept} were when it was "
                                  "first read: that size and the offsets read then are kept")
            try:
                self._parse(f, k)
            except NeedsFetch:      # a host that ignores Range says so at the first range request
                f.close()
                f = self._staged(spelling)
                self._parse(f, k)
        except BaseException:
            if f is not None:
                f.close()
            raise
        f.settled = True
        self._sizes[k], self._asks[k] = f.size, ask
        if ask:
            _ASKS[url] = ask
        if f.local is None:
            self._ranged = True
        return f

    def _staged(self, spelling: str) -> _File:
        """The file taken whole: its host gives no size or ignores Range, so it cannot be read in part."""
        local = self._io.fetch(spelling)
        return _File(spelling, local.stat().st_size, local)

    def _span(self, f: _File, start: int, end: int) -> bytes:
        """Exactly the bytes [start, end) of the file, which lie inside its size, asked for once. A body of
        another length is a plain OSError, tried again where it came from a host. Once the file's look came
        good, or a file of the series has come by range, a range answered with a whole body (NeedsFetch) is the
        host's answer for something that is not the file: tried again, and never taken."""
        if end <= start:
            return b""
        url = f.spelling.split("#")[0]
        if f.local is not None:
            with open(f.local, "rb") as fh:
                fh.seek(start)
                data = fh.read(end - start)
            if len(data) != end - start:
                raise ValueError(f"{url}: the staged copy gave {len(data)} of the {end - start} bytes at offset "
                                 f"{start}, of {f.size}")
            return data
        try:
            with self._io.open(f.spelling) as fh:
                if (size := fh.seek(0, 2)) != f.size:
                    raise _HostAnswer(f"a size of {size} bytes for a file that was {f.size}",
                                      f"{url}: {size} bytes are now stated for the file, and {f.size} were when "
                                      "it was opened: that size and the offsets read then are kept")
                fh.seek(start)
                data = b""
                while len(data) < end - start:
                    more = fh.read(end - start - len(data))
                    if not more:
                        break
                    data += more
        except NeedsFetch as e:
            if not (f.settled or self._ranged):
                raise
            raise _HostAnswer("a range answered with a whole body",
                              f"{url}: a range request was answered with a whole body ({_line(e)}), after "
                              f"ranges had come and for a file of {f.size} bytes: not the file's answer, and "
                              "nothing is fetched whole for it") from e
        if len(data) != end - start:
            raise OSError(f"{url}: {len(data)} of the {end - start} bytes at offset {start} came, of a file of "
                          f"{f.size} bytes")
        return data

    def _parse(self, f: _File, k: int) -> None:
        """Judge what a look brought and read its page: a body that starts with `<` is the host's page and one
        whose header, IFD, tag values or strips reach past the size stated is short (both asked for again); a
        body that is neither a TIFF nor such a page, and a TIFF this reader does not read, raise ValueError."""
        url = self._urls[k]
        f.fh = _Bytes(lambda start, end: self._span(f, start, end), f.size)
        start = f.fh.read(min(f.size, 4096)) if f.size else b""
        f.fh.seek(0)
        whole = "fetched whole, as the host stated no size or ignored Range" if f.local is not None else "stated"
        quoted = f"{f.size} bytes ({whole}) that start with {start[:QUOTED]!r}"
        if start.lstrip(b"\xef\xbb\xbf \t\r\n")[:1] == b"<":
            title = start.partition(b"<title>")[2].partition(b"</title>")[0][:200].decode("utf-8", "replace")
            page = f"a directory page ('{' '.join(title.split())}')" if b"Index of" in start else "an HTML page"
            raise _HostAnswer(f"an HTML page of {f.size} bytes in place of the file",
                              f"{url}: the host answered with {page} in place of the file: {quoted}")
        _check_header(f.fh, url, f.size, quoted)
        f.tif = tifffile.TiffFile(f.fh)
        f.page = self._page(f.tif, k)
        ends = [(o + c, o, i) for i, (o, c) in enumerate(zip(f.page.dataoffsets, f.page.databytecounts))]
        end, offset, i = max(ends, default=(0, 0, 0))
        if end > f.size:
            raise _Short(url, f.size, f"{'tile' if f.page.is_tiled else 'strip'} {i} of {len(ends)}", offset, end)
        f.strips = self._strips(f.page)

    def _page(self, tif: tifffile.TiffFile, k: int) -> tifffile.TiffPage:
        url = self._urls[k]
        if len(tif.pages) == 0 or len(tif.series) == 0:
            raise ValueError(f"{url}: tifffile finds {len(tif.pages)} page(s) and {len(tif.series)} series in a "
                             "file whose first IFD lies inside it; not a TIFF this snippet reads")
        s = tif.series[0]
        if len(tif.series) != 1 or len(tif.pages) != 1 or s.axes != "YX":
            raise ValueError(f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)}, {len(tif.pages)} page(s) in "
                             f"{len(tif.series)} series; this snippet reads a series of files that are each one "
                             "single-page grey YX TIFF (a lone multi-page stack is read by tiff-series-glob)")
        page = tif.pages[0]
        if page.dtype is None:
            raise ValueError(f"{url}: tifffile has no dtype for {page.bitspersample}-bit samples of format "
                             f"{page.sampleformat}")
        if self._page_shape is not None and (tuple(page.shape) != self._page_shape
                                             or np.dtype(page.dtype) != self._file_dtype):
            raise ValueError(f"{url}: {page.dtype} {tuple(page.shape)} differs from the first file's "
                             f"{self._file_dtype} {self._page_shape}; all files of one series must agree")
        return page

    @staticmethod
    def _strips(page: tifffile.TiffPage) -> tuple[int, bool] | None:
        """(rows per strip, stored raw) when the page is plain strips in row order that can be read one by one;
        None for tiles, JPEG and anything unusual, which tifffile decodes as a whole page."""
        ny, nx = page.shape
        if page.is_tiled or page.compression in JPEG or page.samplesperpixel != 1 or ny == 0 or nx == 0:
            return None
        rps = max(1, min(int(page.rowsperstrip), ny))
        offsets, counts = page.dataoffsets, page.databytecounts
        if len(offsets) != -(-ny // rps) or len(counts) != len(offsets) or not all(c > 0 for c in counts):
            return None
        row_bytes = nx * np.dtype(page.dtype).itemsize
        raw = (page.compression == 1 and page.predictor == 1 and page.fillorder == 1
               and page.bitspersample == np.dtype(page.dtype).itemsize * 8
               and all(c == (min(ny, (i + 1) * rps) - i * rps) * row_bytes for i, c in enumerate(counts)))
        return rps, raw

    def _read_file(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        assert self._page_shape is not None
        ny, nx = self._page_shape
        rows = range(ny)[y] if isinstance(y, slice) else range(range(ny)[y], range(ny)[y] + 1)
        if len(rows) == 0:
            return np.empty((ny, nx), self.dtype)[y, x]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        f = self._file(k)
        assert f.page is not None
        if f.strips is None:
            block = np.asarray(f.page.asarray())[lo:hi]
        else:
            block = self._rows(f, k, lo, hi, *f.strips)
        block = block.astype(self.dtype, copy=False)
        if not isinstance(y, slice):
            return block[0, x]
        picked = block if rows.step == 1 else block[np.arange(rows.start, rows.stop, rows.step) - lo]
        return picked[:, x]

    def _rows(self, f: _File, k: int, lo: int, hi: int, rps: int, raw: bool) -> np.ndarray:
        """Rows [lo, hi) of the page from the strips that hold them: the rows' own bytes of a raw strip, the whole
        of a compressed one. Strips that follow each other in the file are asked for in one read, BATCH at most."""
        assert self._page_shape is not None and f.page is not None and f.tif is not None
        ny, nx = self._page_shape
        page, url = f.page, self._urls[k]
        stored = np.dtype(page.dtype).newbyteorder(f.tif.byteorder)
        out = np.empty((hi - lo, nx), stored if raw else np.dtype(page.dtype))
        runs: list[list[tuple[int, int, int]]] = []          # strips (number, offset, bytes) read together
        for i in range(lo // rps, (hi - 1) // rps + 1):
            offset, count = page.dataoffsets[i], page.databytecounts[i]
            if raw:
                a, b = max(lo, i * rps), min(hi, ny, (i + 1) * rps)
                offset, count = offset + (a - i * rps) * nx * stored.itemsize, (b - a) * nx * stored.itemsize
            last = runs[-1] if runs else None
            if (last is not None and 0 <= offset - (last[-1][1] + last[-1][2]) <= GAP
                    and offset + count - last[0][1] <= BATCH):
                last.append((i, offset, count))
            else:
                runs.append([(i, offset, count)])
        for run in runs:
            start = run[0][1]
            data = self._span(f, start, run[-1][1] + run[-1][2])
            for i, offset, count in run:
                top, bottom = i * rps, min(ny, (i + 1) * rps)
                a, b = max(lo, top), min(hi, bottom)
                piece = data[offset - start:offset - start + count]
                if raw:
                    out[a - lo:b - lo] = np.frombuffer(piece, stored).reshape(b - a, nx)
                    continue
                segment = page.decode(piece, i)[0]
                if segment is None or segment.size != (bottom - top) * nx:
                    raise ValueError(f"{url}: strip {i} decodes to {None if segment is None else segment.shape}, "
                                     f"not rows {top}-{bottom - 1} of width {nx}")
                out[a - lo:b - lo] = segment.reshape(bottom - top, nx)[a - top:b - top]
        return out


def _line(e: Exception) -> str:
    return " ".join(str(e).split())


def _natural(url: str) -> list[tuple[int, str]]:
    """Sort key that compares the digit runs of a name as numbers: image2.tif < image10.tif."""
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


def _files(src: Source, io: IO, count: int | None, patience: float) -> list[str]:
    """The planes' file urls in z order: each url's files in number order, the urls in binding order."""
    files: list[str] = []
    for url in src.urls:
        files += sorted(_patient(lambda: io.expand(url), url, patience), key=_natural)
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
        raise ValueError("params.count must be a positive integer, the number of files the urls stand for, "
                         f"got {count!r}")
    patience = src.params.get("patience_s", PATIENCE)
    if isinstance(patience, bool) or not isinstance(patience, (int, float)) or not 0 <= patience < float("inf"):
        raise ValueError("params.patience_s must be a number of seconds, 0 or more: how long a step whose answer "
                         f"is not the file is tried again before it is an error ({PATIENCE} when it is left out; "
                         f"under {sum(WAITS)} it changes nothing, as the first {len(WAITS) + 1} tries are always "
                         f"made), got {patience!r}")
    return _Series(io, _files(src, io, count, patience), patience)
