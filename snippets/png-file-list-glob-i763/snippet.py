"""Grey PNG files named by a text file list, chosen by a glob over the list's paths and stacked along z, one
file per plane, with the stored values unchanged.

The one url is the file list: a text file that names one file per line in its first tab-separated cell (a
BioStudies file list: `Files<TAB>...` as its first line). Its paths are resolved against `params.base`, or
without it against the deposit's `Files/` folder, which is the url up to its last `/Files/`: a BioStudies list
writes its paths from there, wherever the list itself lies (`Files/Princeton_Data/file_list.tsv` names
`Princeton_Data/Dataset_C/10/....png`). Every byte of a path that a url cannot hold as it is, a space for one,
is percent-encoded.

No directory index is asked for, whatever the number of folders: the list is fetched once, and then the files.

Planes are ordered by their folders, name by name from the top: a name that reads as a decimal number (`3.5`,
`10`, `46.25`) is ordered by its value, before the names that do not, which are ordered as text. The files of
one folder keep the list's order.

Every step that makes requests (the list; one file) is tried again when it fails in transit, 8 times over more
than three minutes, and a file's bytes are walked chunk by chunk before the decoder sees them.
"""
import re
import struct
import time
import zlib
from fnmatch import fnmatchcase
from typing import Callable, NamedTuple, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "png-file-list-glob-i763"
SIGNATURE = b"\x89PNG\r\n\x1a\n"
HEAD = 33                                # the signature and the IHDR chunk: 8 + (4 + 4 + 13 + 4) bytes
WHOLE = 8 << 20                          # a first file up to this long is staged whole at open: one request of io
COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
WAITS = (2, 4, 8, 16, 32, 64, 64)        # seconds before each further try of a step that failed in transit
HEADER = "files"                         # first cell of a BioStudies file list's first line
FILES = "/Files/"                        # the folder of a BioStudies deposit that its file lists' paths start at
NUMBER = re.compile(r"([0-9]+)(?:\.([0-9]+))?")
UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/")
GROUPS = 8                               # groups of files an error describes
TAKES = ("this snippet takes one url, a text file list (one path per line in the first tab-separated cell, e.g. "
         "a BioStudies file_list.tsv), and chooses its files with params.glob")
T = TypeVar("T")
Path_ = tuple[str, ...]                  # a path of the list, split at its `/`


class ShortFile(RuntimeError):
    """A file that ends before something it announces itself: received short, or cut where it is kept."""

    def __init__(self, url: str, size: int, what: str, offset: int, end: int):
        super().__init__(f"{url}: short file: {size} bytes came, but its {what} starts at byte {offset} and ends "
                         f"at byte {end}. The host stated or sent a shorter file than this one is, or it was cut "
                         "where it is cached. A job keeps the size a host first states for a file and the file "
                         "it staged, so the reads of one job see the same bytes: read it in a new job")
        self.url, self.size, self.what, self.offset, self.end = url, size, what, offset, end


class TransitFailure(RuntimeError):
    """A step that still failed in transit after its last try; the message names the url and the last error."""


class _Header(NamedTuple):
    """What a PNG's IHDR chunk states."""
    width: int
    height: int
    depth: int


# -- transit

def _status(e: BaseException) -> int | None:
    """The HTTP status an error carries, or None. Told without the client's classes: a snippet may not import it."""
    status = getattr(getattr(e, "response", None), "status_code", None)
    return status if isinstance(status, int) else None


def _transient(e: Exception) -> bool:
    """A failure worth asking again for: the HTTP client's transport errors (timeouts, a connection dropped or
    cut inside a body, a server that disconnects without an answer, a proxy that answers 502 for the host),
    5xx/429/408 answers, and the plain OSError `io` raises for a body of another length than the file's size."""
    names = {c.__name__ for c in type(e).__mro__}
    if "TransportError" in names or "ProxyError" in names:
        return True
    if "HTTPStatusError" in names:
        status = _status(e)
        return status is not None and (status >= 500 or status in (408, 429))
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


# -- the file list

def _listed(io: IO, url: str) -> list[Path_]:
    """The paths the file list names, in its order: the first tab-separated cell of each line, without the
    header line of a BioStudies file list. A path named on two lines is one file, and so one plane."""
    data = _retry(lambda: io.fetch(url).read_bytes(), url)
    try:
        if b"\0" in data:
            raise ValueError("it holds NUL bytes")
        text = data.decode("utf-8-sig")
    except ValueError as e:
        raise ValueError(f"{url} is not a text file list ({e}; it starts {data[:24]!r}); {TAKES}") from None
    if text.lstrip()[:1] in ("{", "[", "<"):
        raise ValueError(f"{url} is JSON, XML or HTML (it starts {text.lstrip()[:24]!r}), not a tab-separated "
                         f"file list; a BioStudies deposit keeps the same list as .tsv beside it. {TAKES}")
    cells = [line.split("\t")[0].strip() for line in text.splitlines()]
    if cells and cells[0].lower() == HEADER:
        cells = cells[1:]
    paths = list(dict.fromkeys(tuple(c.split("/")) for c in cells if c))
    if not paths:
        raise ValueError(f"{url} names no file ({len(data)} bytes, {len(text.splitlines())} lines); {TAKES}")
    for p in paths:
        if any(s in ("", ".", "..") for s in p) or "::" in "/".join(p) or ":" in p[0]:
            raise ValueError(f"{url}: the line {'/'.join(p)!r} is not a relative path of a file; {TAKES}")
    return paths


def _rank(name: str) -> tuple[int, int, str, str]:
    """Sort key of a folder name: one that reads as a decimal number by its value (whole part, then the
    fraction's digits without trailing zeros, which compare as text the way the fractions do), before any other."""
    m = NUMBER.fullmatch(name)
    return (0, int(m[1]), (m[2] or "").rstrip("0"), name) if m else (1, 0, "", name)


def _ordered(paths: list[Path_]) -> list[Path_]:
    """The paths in plane order: by folder names from the top, the files of one folder in the order given."""
    return sorted(paths, key=lambda p: tuple(_rank(name) for name in p[:-1]))


def _escaped(name: str) -> str:
    """A name as an fnmatch pattern that matches it alone."""
    return "".join(f"[{ch}]" if ch in "*?[" else ch for ch in name)


def _offers(paths: list[Path_]) -> str:
    """What the list names, as the globs that would choose it: its files grouped by the folder above their own
    and by the ending of their name, each group with its count, its folders and its first file in plane order."""
    groups: dict[str, list[Path_]] = {}
    for p in paths:
        dot = p[-1].rfind(".")
        above = [_escaped(name) for name in p[:-2]] + (["*"] if len(p) > 1 else [])
        groups.setdefault("/".join([*above, "*" + (_escaped(p[-1][dot:]) if dot > 0 else "")]), []).append(p)
    said = []
    for pattern, members in list(groups.items())[:GROUPS]:
        members = _ordered(members)
        folders = list(dict.fromkeys(p[-2] for p in members if len(p) > 1))
        where = "beside each other at the top" if not folders else (
            f"in {len(folders)} folders ({folders[0]}/ ... {folders[-1]}/)" if len(folders) > 1
            else f"in 1 folder ({folders[0]}/)")
        said.append(f"{pattern!r}: {len(members)} files {where}, the first {'/'.join(members[0])!r}")
    more = f"; and {len(groups) - GROUPS} more groups" if len(groups) > GROUPS else ""
    return (f"the list names {len(paths)} files. By the folder above their own and the ending of their name, as "
            f"the glob that chooses each group and the count it gives: {'; '.join(said)}{more}")


def _base(url: str, base: object) -> tuple[str, str]:
    """(the folder url the list's paths are resolved against, how it was chosen)."""
    if base is not None:
        if (not isinstance(base, str) or not base.startswith(("http://", "https://")) or not base.endswith("/")
                or any(ch in base for ch in "?# ") or "::" in base):
            raise ValueError(f"params.base must be the url of a folder, http(s) and ending in /, that the list's "
                             f"paths are below, got {base!r}")
        return base, "params.base"
    cut = url.rfind(FILES)
    if cut < 0:
        raise ValueError(f"params.base is needed: {url} does not lie below a {FILES} folder (a BioStudies "
                         "deposit's, where the paths of its file lists start), so nothing says which folder the "
                         "list's paths are below. Give that folder's url, ending in /; when the paths start at "
                         f"the list's own folder it is {url[:url.rfind('/') + 1]}")
    return url[:cut + len(FILES)], f"the url's {FILES} folder, where a BioStudies file list's paths start"


def _quote(path: str) -> str:
    """A path of the list as it stands in a url: every byte outside the unreserved set percent-encoded."""
    return "".join(chr(b) if b in UNRESERVED else f"%{b:02X}" for b in path.encode())


def _files(io: IO, url: str, glob: str | None, count: int | None, base: object) -> tuple[list[str], str]:
    """(the urls of the files that `glob` chooses from the list at `url`, in plane order; the folder they were
    resolved against and why that one, for the error of a file the host does not have)."""
    if "::" in url[url.find("://") + 3:] or url.endswith("/"):
        raise ValueError(f"{url} is a glob url or a folder; {TAKES}. No directory index is read")
    root, why = _base(url, base)
    listed = _listed(io, url)
    parts = [] if glob is None else glob.split("/")
    if glob is None or "" in parts:
        raise ValueError(f"params.glob {'is needed' if glob is None else f'{glob!r} has an empty segment'}: an "
                         "fnmatch pattern over the paths as the list writes them, one segment per folder level "
                         f"(`*` stays inside a name). {url}: {_offers(listed)}")
    found = _ordered([p for p in listed
                      if len(p) == len(parts) and all(fnmatchcase(name, part) for name, part in zip(p, parts))])
    if not found:
        raise ValueError(f"no path of {url} matches params.glob {glob!r} (one segment per folder level, `*` stays "
                         f"inside a name, the paths as the list writes them): {_offers(listed)}")
    if count is not None and count != len(found):
        raise ValueError(f"params.count is {count}, but params.glob {glob!r} matches {len(found)} files of {url} "
                         f"(first {'/'.join(found[0])!r}, last {'/'.join(found[-1])!r}); the list has changed, "
                         "or the count is another glob's")
    return [root + _quote("/".join(p)) for p in found], f"{root} ({why})"


# -- the files

def _header(data: bytes, url: str) -> _Header:
    """The IHDR of a file from its first bytes. Raises ShortFile when they end inside the signature or the IHDR
    chunk, ValueError when they are no PNG or a PNG this snippet does not read."""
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
    width, height, depth, colour = struct.unpack(">IIBB", data[16:26])
    if colour != 0 or depth not in (8, 16):
        raise ValueError(f"{url}: a {COLOURS.get(colour, f'colour type {colour}')} PNG of bit depth {depth}, "
                         f"{width}x{height}; {NAME} reads grey PNGs of bit depth 8 or 16 (colour type 0), whose "
                         "stored values the decoder returns unchanged. A decoder would rescale a 1-, 2- or 4-bit "
                         "file and replace a palette file's indices by colours, and this snippet has no c axis "
                         "for a colour file")
    if width == 0 or height == 0:
        raise ValueError(f"{url}: a PNG of {width}x{height} pixels")
    return _Header(width, height, depth)


def _checked(data: bytes, url: str) -> _Header:
    """The file's IHDR, after walking its chunks to IEND: each must lie inside the bytes that came and carry the
    CRC it states. Raises ShortFile for the first chunk that does not fit, ValueError for bytes that are whole
    and are not a PNG of this kind."""
    size = len(data)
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


class _Planes:
    def __init__(self, io: IO, urls: list[str], resolved: str):
        self._io, self._urls, self._resolved = io, urls, resolved
        self._first = first = self._opened()
        self.axes = "zyx"
        self.shape: tuple[int, ...] = (len(urls), first.height, first.width)
        self.dtype = np.dtype("uint8" if first.depth == 8 else "uint16")
        self.voxel_size_nm = None       # a pHYs chunk describes print size, and one array is many files
        self.access = "plane"           # one deflate stream per file: any region of a plane costs its whole file

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z, y, x = (region.get(k, slice(None)) for k in "zyx")
        if not isinstance(z, slice):
            return self._box(range(self.shape[0])[z], y, x)     # IndexError when out of range, like numpy
        planes = [self._box(k, y, x) for k in range(self.shape[0])[z]]
        return np.stack(planes) if planes else np.empty((0, *self.shape[1:]), self.dtype)[:, y, x]

    def _box(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """The region of plane k, as its own array: a view would keep the whole decoded plane alive."""
        plane = self._plane(k)
        box = plane[y, x]
        return box if box.size == plane.size else box.copy()

    def _asked(self, step: Callable[[], T], url: str) -> T:
        """`step()`, which asks the host for the file at `url`: tried again while it fails in transit, and a 404
        said as what it is here, a path of the list that the host does not have below the base."""
        try:
            return _retry(step, url)
        except Exception as e:
            if _status(e) != 404:
                raise
            raise FileNotFoundError(
                f"{url}: 404 Not Found. The file list names this file and the host has none at that url. The "
                f"list's paths were resolved against {self._resolved}; if they start at another folder, give "
                "its url as params.base") from e

    def _opened(self) -> _Header:
        """The first file's IHDR. A file of up to WHOLE bytes is staged whole and checked, as `read` will: one
        request, and the file is then in the dataset cache, where a job without the host finds it. Of a longer
        one only the first HEAD bytes are read, by range, so that a glob that chooses something else than PNGs
        (a 44 GB movie the list names beside them) is refused before it is staged."""
        url = self._urls[0]

        def start() -> bytes | None:
            try:
                with self._io.open(url) as fh:
                    if fh.seek(0, 2) <= WHOLE:
                        return None
                    fh.seek(0)
                    return fh.read(HEAD)
            except NeedsFetch:      # no size stated, or Range ignored: io.fetch is the only way to the file
                return None

        data = self._asked(start, url)
        return self._file(0)[0] if data is None else _header(data, url)

    def _file(self, k: int) -> tuple[_Header, bytes]:
        """File k whole, staged by io.fetch and checked chunk by chunk: (its IHDR, its bytes)."""
        url = self._urls[k]
        data = self._asked(lambda: self._io.fetch(url).read_bytes(), url)
        return _checked(data, url), data

    def _plane(self, k: int) -> np.ndarray:
        """File k decoded: (Y, X) in the first file's shape and dtype."""
        url = self._urls[k]
        header, data = self._file(k)
        if header != self._first:
            raise ValueError(f"{url}: {header.depth}-bit grey {(header.height, header.width)} differs from the "
                             f"first file's {self._first.depth}-bit grey {self.shape[1:]} (y, x), which is "
                             f"{self._urls[0]}; all files of one array must agree")
        try:
            a = np.asarray(imagecodecs.png_decode(data))
        except MemoryError:
            raise
        except Exception as e:      # every chunk is there with its CRC: the pixel stream itself is wrong
            raise ValueError(f"{url}: damaged PNG: its chunks are whole ({len(data)} bytes, CRCs right) and "
                             f"imagecodecs raised {type(e).__name__}: {e}") from e
        if a.shape != self.shape[1:] or a.dtype != self.dtype:
            raise ValueError(f"{url}: decoded to {a.dtype} {a.shape}, not {self.dtype} {self.shape[1:]} as its "
                             "IHDR says of a grey image (a tRNS chunk makes the decoder add an alpha sample); "
                             "this snippet does not read it")
        return a


def open_array(src: Source, io: IO) -> Array:
    glob, count, base = (src.params.get(k) for k in ("glob", "count", "base"))
    if glob is not None and not isinstance(glob, str):
        raise ValueError(f"params.glob must be a string, got {glob!r}")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be a positive integer, the number of files params.glob chooses, "
                         f"got {count!r}")
    if len(src.urls) != 1:
        raise ValueError(f"{len(src.urls)} urls: {TAKES}")
    return _Planes(io, *_files(io, src.urls[0], glob, count, base))
