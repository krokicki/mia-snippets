"""A time series kept as one JPEG per frame in a gzip-compressed tar (.tar.gz), one folder per series: the members
of ONE folder that a glob over their names takes are the frames of one array with a `t` axis, in the order of the
frame number in each name (`..._RUN34.jpeg` is 34), compared as a number. Grey frames are `tyx`, colour frames
`tcyx` (c = R, G, B).

A tar.gz has no index and cannot be read by range, and such an archive may be far larger than a job may fetch (a
video of 30 MB in an archive of 12 GB). So the reader inflates the archive from its first byte, once for all the
arrays of a job that name it, and only as far as the arrays need:

- the glob names the series' folder (its text before the first wildcard, up to the last `/`), and a tar written
  from a folder tree holds each folder's tree as one run of members. The series is complete when the scan meets
  the first member outside its folder after the members inside it (or the archive's end), and the scan stops there;
- `scan_bytes` bounds the scan (compressed bytes from the archive's start, SCAN when left out). A series whose
  run has not ended by then is refused, never presented in part.

The scan reads each member's tar header and the JPEG frame header (SOF) of every file, and keeps no pixels. For
each member it keeps a copy of the inflater's state at the 1 MiB step of the archive the member starts in; `read`
re-enters the stream there, so a frame costs its own member and at most 1 MiB of compressed bytes before it, from
io's block cache, not the archive again."""
import re
import tarfile
import threading
import weakref
import zlib
from typing import Any, BinaryIO, Callable, NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "jpeg-targz-folder-frames-i1611"
STEP = 1 << 20          # compressed bytes inflated at a time; the stream can be re-entered at each: io's cache block
AHEAD = 32 << 20        # the most compressed bytes the scan asks of io at a time: four 8 MiB range requests side by
                        # side. It asks for 1 MiB first and doubles, so a series at the archive's start stays cheap
SCAN = 256 << 20        # params.scan_bytes when it is left out
HEAD = 1 << 16          # the bytes of a member the scan looks at for its JPEG frame header
GROUPS = 40             # folders an error lists
SHOWN = 12              # names or numbers an error quotes
DIGITS = re.compile(r"[0-9]+")
# JPEG start-of-frame markers this reader takes: baseline, extended sequential and progressive DCT, Huffman coded
SOF = {0xC0: "baseline", 0xC1: "extended sequential", 0xC2: "progressive"}
OTHER_SOF = frozenset(range(0xC3, 0xD0)) - {0xC4, 0xC8, 0xCC}      # lossless, hierarchical, arithmetic coded


class _Bound(Exception):
    """The scan reached the compressed bytes it may inflate."""


class _Point(NamedTuple):
    """Where the gzip stream can be re-entered: `state` is the inflater before compressed byte `at`, with `out`
    bytes of the tar produced so far."""
    at: int
    out: int
    state: Any          # a zlib decompressobj; never fed, only copied


class _Kind(NamedTuple):
    """What a JPEG's frame header says."""
    height: int
    width: int
    components: int
    bits: int
    marker: int

    def said(self) -> str:
        return (f"{self.height}x{self.width} (y by x), {self.bits} bit, {self.components} component(s), "
                f"{SOF.get(self.marker, f'SOF marker {self.marker:#x}')}")


class _Entry(NamedTuple):
    """One member of the tar."""
    name: str           # a leading ./ dropped
    reg: bool           # a regular file; folders and links are entries too: they tell where a folder's run ends
    offset: int         # of the member's data in the tar (the inflated stream)
    size: int
    point: _Point       # the last re-entry point at or before `offset`
    known: int          # the compressed bytes a scan has inflated when it has read this member's header
    kind: _Kind | str | None        # the JPEG frame header; why the file is not a JPEG; None: not within HEAD


class _Inflate:
    """The inflated stream of a gzip file, read forward from its start or from a re-entry point. It inflates one
    STEP only when everything inflated so far has been handed out, so `point`, the state before the last step,
    never lies behind a byte the reader has not been given yet. `limit` is the compressed bytes it may inflate,
    a multiple of STEP: a read that needs more raises _Bound. A scan's steps therefore end at the same bytes
    whatever its limit, the multiples of STEP."""

    def __init__(self, opener: Callable[[], BinaryIO], point: _Point | None = None, most: int = STEP):
        self._opener, self._ask, self._most = opener, STEP, most    # asked of io next, and at most
        self.limit: int | None = None
        self._d = point.state.copy() if point else zlib.decompressobj(31)
        self.at = point.at if point else 0              # compressed bytes inflated
        self.out = point.out if point else 0            # tar bytes produced
        self._block, self._used = b"", 0                # compressed bytes read from io, and how many are inflated
        self._buf = bytearray()                         # produced, not handed out yet
        self.point = point or _Point(0, 0, self._d.copy())

    def _step(self) -> bool:
        """Inflate the next STEP of compressed bytes into the buffer; False at the end of the file."""
        if self._used >= len(self._block):
            ask = self._ask if self.limit is None else min(self._ask, self.limit - self.at)
            if ask <= 0:
                raise _Bound()
            with self._opener() as raw:         # opened for each read, so that no scan keeps its job's io alive
                raw.seek(self.at)
                self._block, self._used = raw.read(ask), 0
            self._ask = min(2 * self._ask, self._most)
            if not self._block:
                return False
        self.point = _Point(self.at, self.out, self._d.copy())
        data = memoryview(self._block)[self._used:self._used + STEP]
        self._used, self.at = self._used + len(data), self.at + len(data)
        got = self._d.decompress(data)
        while self._d.eof and self._d.unused_data:      # a gzip file may be several streams, one after another
            rest = self._d.unused_data
            self._d = zlib.decompressobj(31)
            got += self._d.decompress(rest)
        self.out += len(got)
        self._buf += got
        return True

    def read(self, n: int) -> bytes:
        """Up to n bytes; fewer when the buffer holds fewer (the caller asks again), b"" at the end."""
        while not self._buf:
            if not self._step():
                return b""
        data = bytes(self._buf[:n])
        del self._buf[:n]
        return data

    def take(self, skip: int, n: int) -> bytes:
        """The n bytes that follow the next `skip` bytes."""
        out = bytearray()
        while len(out) < n:
            data = self.read(min(skip, STEP) if skip else n - len(out))
            if not data:
                raise ValueError(f"the archive ends {skip + n - len(out)} bytes before the member does")
            if skip:
                skip -= len(data)
            else:
                out += data
        return bytes(out)


def _frame_header(data: bytes, whole: bool) -> _Kind | str | None:
    """A JPEG's frame header (SOFn) from the file's first bytes, walking the segments before it. A str says why
    the file is not a JPEG with one; None that `data`, not the whole file, ends before it."""
    if data[:2] != b"\xff\xd8":
        return f"not a JPEG file: it starts {data[:8]!r}"
    cut = "the JPEG ends before a frame header (SOF)" if whole else None
    pos = 2
    while True:
        if pos + 2 > len(data):
            return cut
        if data[pos] != 0xFF:
            return f"not read as a JPEG: byte {pos} is {data[pos]:#04x} where a segment marker (0xff) is due"
        marker = data[pos + 1]
        if marker == 0xFF:                              # a fill byte before the marker
            pos += 1
        elif marker == 0x01 or 0xD0 <= marker <= 0xD7:  # TEM and RSTn stand alone
            pos += 2
        elif marker in (0xD9, 0xDA):
            return "the JPEG has no frame header (SOF) before its image data"
        elif marker in SOF or marker in OTHER_SOF:      # length (2), precision (1), height (2), width (2), components (1)
            if pos + 10 > len(data):
                return cut
            return _Kind(int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big"),
                         data[pos + 9], data[pos + 4], marker)
        else:
            if pos + 4 > len(data):
                return cut
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")


def _folders(name: str, is_dir: bool) -> list[str]:
    """The folders a member lies under, each with its closing /; a folder's own entry is part of its run."""
    parts = name.split("/")
    return ["/".join(parts[:k]) + "/" for k in range(1, len(parts) + (1 if is_dir else 0))]


class _Scan:
    """The members of the start of one archive, read as far as the arrays of a job have needed so far. The scan
    goes on from where it stopped when a later array needs more of the archive."""

    def __init__(self, opener: Callable[[], BinaryIO], url: str, size: int):
        self.opener, self.url, self.size = opener, url, size
        self.lock = threading.Lock()
        self.opened: dict[str, int] = {}        # folder of an opened array -> the entries its run had
        self._stopped: int | None = None        # the limit a scan stopped at: its tar reader cannot go on
        self._reset()

    def _reset(self) -> None:
        self.entries: list[_Entry] = []
        self.spans: dict[str, list[int]] = {}   # folder -> [first, last, number] of the entries under it
        self.ended = False                      # the scan reached the archive's end
        self.at = 0                             # compressed bytes inflated
        self._gz: _Inflate | None = None
        self._tar: tarfile.TarFile | None = None
        self._broken = False

    def end(self, folder: str) -> int | None:
        """The compressed bytes a scan inflates to know every member under `folder`: to the first entry outside
        it that follows them, or to the archive's end; None while this scan has not got there. Without a folder
        ('': the glob starts with a wildcard) only the archive's end says that all are known."""
        span = self.spans.get(folder) if folder else None
        if span is not None and span[1] < len(self.entries) - 1:
            return self.entries[span[1] + 1].known
        return self.size if self.ended else None

    def reach(self, done: Callable[[], bool], limit: int) -> None:
        """Scan on until `done()`, the archive's end or `limit` compressed bytes, a multiple of STEP. Where the
        arrays opened before have taken the scan past `limit` already, nothing is read."""
        if self._broken:
            if self._stopped is not None and limit <= self._stopped:
                return                          # the same scan would stop where this one did
            self._reset()                       # from the start again: the bytes are in io's block cache
        if done() or self.ended or self.at >= limit:
            return
        try:
            if self._gz is None:
                self._gz = _Inflate(self.opener, most=AHEAD)
            self._gz.limit = limit
            if self._tar is None:
                self._tar = tarfile.open(fileobj=self._gz, mode="r|", bufsize=STEP)
            while not done():
                info = self._tar.next()
                if info is None:
                    self.ended = True
                    break
                self._add(info)
        except _Bound:
            self._broken, self._stopped = True, limit
        except (tarfile.TarError, zlib.error, EOFError) as e:
            self._broken = True
            raise ValueError(f"{NAME}: {self.url} is not read as a gzip-compressed tar after "
                             f"{self._gz.at if self._gz else 0:,} compressed bytes and {len(self.entries):,} "
                             f"members ({type(e).__name__}: {e})") from None
        except BaseException:                   # the byte cap, a host: the tar reader is left mid-member
            self._broken = True
            raise
        finally:
            if self._gz is not None:
                self.at = self._gz.at

    def _add(self, info: tarfile.TarInfo) -> None:
        point = self._gz.point
        if point.out > info.offset_data:
            raise RuntimeError(f"{info.name}: the stream was inflated past the member's start")
        reg = info.isreg() and not info.issparse()
        known, kind = self._gz.at, None
        if reg:
            data = self._tar.extractfile(info)
            kind = _frame_header(data.read(HEAD) if data is not None else b"", info.size <= HEAD)
        name = info.name.removeprefix("./")
        index = len(self.entries)
        self.entries.append(_Entry(name, reg, info.offset_data, info.size, point, known, kind))
        for folder in _folders(name, info.isdir()):
            span = self.spans.setdefault(folder, [index, index, 0])
            span[1], span[2] = index, span[2] + 1

    def said(self) -> str:
        files = sum(e.reg for e in self.entries)
        if self.ended:
            return f"the scan read the whole archive ({self.size:,} compressed bytes, {files:,} files)"
        return (f"the scan read the first {self.at:,} of the archive's {self.size:,} compressed bytes "
                f"({files:,} files)")

    def offers(self, entries: list[_Entry] | None = None) -> str:
        """What the scanned part holds, short enough for an error: its files by folder and extension, each group
        as the glob that takes it, with its number of files, in the archive's order."""
        groups: dict[str, int] = {}
        for e in self.entries if entries is None else entries:
            if e.reg:
                folder, _, last = e.name.rpartition("/")
                dot = last.rfind(".")
                glob = (folder + "/" if folder else "") + ("*" + last[dot:] if dot > 0 else "*")
                groups[glob] = groups.get(glob, 0) + 1
        if not groups:
            return "no file"
        listed = ", ".join(f"{g!r} ({n})" for g, n in list(groups.items())[:GROUPS])
        more = f", ... ({len(groups)} folders in all)" if len(groups) > GROUPS else ""
        return listed + more


_SCANS: "weakref.WeakKeyDictionary[Any, dict[str, _Scan]]" = weakref.WeakKeyDictionary()


def _scan(io: IO, url: str) -> _Scan:
    """The one scan of `url` for the arrays of a job (one `io`); an `io` that cannot be a weak key gets a scan
    for each array."""
    try:
        known = _SCANS.setdefault(io, {})
    except TypeError:
        known = {}
    if url not in known:
        try:
            job = weakref.ref(io)       # the scan is kept under its io: a reference to it would keep both for good
        except TypeError:
            job = lambda: io

        def ranged() -> BinaryIO:
            owner = job()
            if owner is None:
                raise RuntimeError(f"{NAME}: the io this array of {url} was opened with is gone")
            return owner.open(url)

        try:
            with io.open(url) as raw:
                size = raw.seek(0, 2)
                raw.seek(0)
                head = raw.read(2)      # a server that ignores Range raises NeedsFetch at the first read
            opener: Callable[[], BinaryIO] = ranged
        except NeedsFetch:              # a server without Range or Content-Length: the archive is staged whole
            path = io.fetch(url)
            with open(path, "rb") as raw:
                size = raw.seek(0, 2)
                raw.seek(0)
                head = raw.read(2)
            opener = lambda: open(path, "rb")
        if head != b"\x1f\x8b":
            raise ValueError(f"{NAME}: {url} is not a gzip file (it starts {head!r}); this snippet reads a "
                             "gzip-compressed tar (.tar.gz) only")
        known[url] = _Scan(opener, url, size)
    return known[url]


def _glob(pattern: str) -> re.Pattern[str]:
    """A glob over full member names as a regular expression. `*`, `?` and `[...]` stay inside one folder (they
    match no `/`), so `video/*.jpeg` takes the files of `video/` and not those of `video/copy/`; `**` crosses
    folders."""
    out, i, n = [], 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "*":
            j = i
            while j < n and pattern[j] == "*":
                j += 1
            out.append(".*" if j - i > 1 else "[^/]*")
            i = j
            continue
        if c == "?":
            out.append("[^/]")
        elif c == "[":
            j = i + 1
            if j < n and pattern[j] == "!":
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j >= n:                  # no closing bracket: a literal [
                out.append(re.escape(c))
            else:
                body = pattern[i + 1:j].replace("\\", "\\\\")
                if body[0] == "!":
                    body = "^" + body[1:]
                elif body[0] in "^[":
                    body = "\\" + body
                out.append(f"(?!/)[{body}]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("".join(out), re.DOTALL)


def _folder(glob: str) -> str:
    """The folder a glob names: its text before the first wildcard, up to and with the last `/`."""
    wild = re.search(r"[*?\[]", glob)
    literal = glob[:wild.start()] if wild else glob
    return literal[:literal.rfind("/") + 1]


def _quote(items: list, shown: int = SHOWN) -> str:
    return ", ".join(repr(i) for i in items[:shown]) + (f", ... ({len(items)} in all)" if len(items) > shown else "")


def _chosen(scan: _Scan, pattern: object, limit: int) -> list[_Entry]:
    """The files of the archive that the glob params.members takes, once its folder's run is known whole."""
    url = scan.url
    if not isinstance(pattern, str) or not pattern.removeprefix("./"):
        scan.reach(lambda: False, limit)
        raise ValueError(
            f"{NAME}: params.members is needed: a glob over the member names of {url} that takes the frames of "
            f"one series and names its folder before the first wildcard, e.g. 'videos/a/*.jpeg' (* stays inside "
            f"one folder), got {pattern!r}. {scan.said()}; it holds {scan.offers()}")
    glob = pattern.removeprefix("./")
    folder = _folder(glob)
    scan.reach(lambda: scan.end(folder) is not None, limit)
    span = scan.spans.get(folder) if folder else [0, len(scan.entries) - 1, len(scan.entries)]
    end = scan.end(folder)
    further = (f"A larger params.scan_bytes scans further (the bound of this array was {limit:,}; every job then "
               "fetches the archive's start up to the series' end)")
    if end is None or end > limit:
        if end is not None and span is not None:
            raise ValueError(
                f"{NAME}: the run of members under {folder!r}, the folder params.members {pattern!r} names, is "
                f"known whole after {end:,} compressed bytes of {url}, beyond the bound of this array "
                f"({limit:,}): give a params.scan_bytes of at least {end:,}; every job then fetches that much of "
                "the archive's start")
        if not folder:
            raise ValueError(
                f"{NAME}: params.members {pattern!r} names no folder before its first wildcard, so its members "
                f"may lie anywhere in {url} and only the archive's end tells that all are found. {scan.said()}. "
                f"Start the glob with the series' folder; the scanned part holds {scan.offers()}. {further}")
        if span is None:
            raise ValueError(
                f"{NAME}: no member of the scanned part of {url} lies under {folder!r}, the folder params.members "
                f"{pattern!r} names. {scan.said()}; it holds {scan.offers()}. {further}")
        raise ValueError(
            f"{NAME}: the run of members under {folder!r} has not ended where the scan of {url} stopped, so the "
            f"series is not known whole and is not presented in part: {span[2]:,} members so far. {scan.said()}. "
            f"{further}")
    if span is None:
        raise ValueError(f"{NAME}: no member of {url} lies under {folder!r}, the folder params.members {pattern!r} "
                         f"names. {scan.said()}; it holds {scan.offers()}")
    if not scan.ended and span[1] - span[0] + 1 != span[2]:
        raise ValueError(
            f"{NAME}: {url} holds the members under {folder!r} in more than one run ({span[2]:,} of the "
            f"{span[1] - span[0] + 1:,} members from the first to the last of them), so the archive was not "
            f"written folder by folder and only its end tells that a series is whole. {scan.said()}; a "
            f"params.scan_bytes of the archive's size ({scan.size:,}) scans it whole")
    if folder:
        scan.opened[folder] = span[2]
    for other, number in scan.opened.items():
        if other in scan.spans and scan.spans[other][2] != number:
            raise ValueError(
                f"{NAME}: {url} holds members under {other!r} after the run an array of this job was opened on "
                f"({number:,} members then, {scan.spans[other][2]:,} now): the archive was not written folder by "
                f"folder, and that array lacks frames. {scan.said()}; a params.scan_bytes of the archive's size "
                f"({scan.size:,}) on every array scans it whole")
    inside = scan.entries[span[0]:span[1] + 1] if span[2] else []
    rx = _glob(glob)
    files: dict[str, _Entry] = {}       # of two members with one name the later one counts, as when unpacked
    for e in inside:
        if e.reg and rx.fullmatch(e.name):
            files[e.name] = e
    if not files:
        under = [e for e in inside if e.name.startswith(folder)]
        raise ValueError(f"{NAME}: params.members {pattern!r} takes no file of {url}; under {folder!r} the archive "
                         f"holds {scan.offers(under)} (* stays inside one folder, ** crosses folders)")
    return list(files.values())


def _ordered(entries: list[_Entry], frame: re.Pattern[str] | None, allow_gaps: bool, pattern: str,
             scan: _Scan) -> list[tuple[int, _Entry]]:
    """(frame number, member) in the order of the number: the first group of the regular expression params.frame
    searched in the name (its whole match when it has no group), or without it the last run of digits of the file
    name before its extension. Numbers are compared as numbers, so RUN2 precedes RUN10."""
    rule = (f"params.frame {frame.pattern!r}" if frame
            else "the last run of digits of the file name before its extension (no params.frame)")
    numbered: dict[int, list[str]] = {}
    without = []
    for e in entries:
        if frame is None:
            last = e.name.rpartition("/")[2]
            runs = DIGITS.findall(last[:last.rfind(".")] if last.rfind(".") > 0 else last)
            text = runs[-1] if runs else None
        else:
            m = frame.search(e.name)
            text = None if m is None else m.group(1) if frame.groups else m.group(0)
        if text is None or not DIGITS.fullmatch(text):
            without.append(e.name)
        else:
            numbered.setdefault(int(text), []).append(e.name)
    if without:
        raise ValueError(f"{NAME}: {rule} gives no frame number for {len(without)} of the {len(entries)} members "
                         f"params.members {pattern!r} takes: {_quote(sorted(without), 3)}; set params.frame to a "
                         "regular expression whose first group is the number, or narrow params.members")
    twice = sorted(k for k, v in numbered.items() if len(v) > 1)
    if twice:
        raise ValueError(f"{NAME}: {rule} gives several members the same frame number ({len(twice)} of "
                         f"{len(numbered)} numbers), e.g. {twice[0]} to {_quote(sorted(numbered[twice[0]]), 3)}: "
                         f"params.members {pattern!r} takes more than one series, or the number found is not the "
                         f"frame's. One array is one series; it takes {scan.offers(entries)}")
    numbers = sorted(numbered)
    missing = sorted(set(range(numbers[0], numbers[-1] + 1)) - set(numbers))
    if missing and not allow_gaps:
        raise ValueError(f"{NAME}: the {len(numbers)} members params.members {pattern!r} takes have the frame "
                         f"numbers {numbers[0]}..{numbers[-1]} by {rule}, without {len(missing)}: "
                         f"{_quote(missing)}. The archive holds no member for those, in the series' whole folder. "
                         "Frame i of the array would not be number first + i; params.allow_gaps true presents the "
                         "frames there are, in the order of their numbers")
    by_name = {e.name: e for e in entries}
    return [(k, by_name[numbered[k][0]]) for k in numbers]


class _Series:
    def __init__(self, scan: _Scan, frames: list[tuple[int, _Entry]]):
        self._opener, self._url = scan.opener, scan.url
        self._members = [e for _, e in frames]
        self.frame_numbers = tuple(k for k, _ in frames)    # the number in each frame's name, frame by frame
        kinds: dict[_Kind, list[str]] = {}
        for k, e in enumerate(self._members):
            kind = e.kind
            if kind is None:            # a frame header beyond the bytes the scan looked at: the member is read
                kind = _frame_header(self._bytes(e), True)
                self._members[k] = e._replace(kind=kind)
            if not isinstance(kind, _Kind):
                raise ValueError(f"{NAME}: {self._url}: member {e.name!r}: {kind}; this snippet reads JPEG frames "
                                 "only")
            kinds.setdefault(kind, []).append(e.name)
        if len(kinds) > 1:
            raise ValueError(f"{NAME}: {self._url}: the {len(frames)} frames differ in size or kind, so they are "
                             "not one array: "
                             + "; ".join(f"{len(v)} of {k.said()}, e.g. {v[0]!r}" for k, v in kinds.items()))
        (kind,) = kinds
        if kind.marker not in SOF or kind.bits != 8 or kind.components not in (1, 3) or not kind.height:
            raise ValueError(f"{NAME}: {self._url}: the frames are {kind.said()}, e.g. {kinds[kind][0]!r}; this "
                             "snippet reads 8 bit baseline, extended sequential and progressive JPEGs of one "
                             "component (grey) or three (colour)")
        self._kind = kind
        self._frame_shape = (kind.height, kind.width) if kind.components == 1 else (3, kind.height, kind.width)
        self.axes = "tyx" if kind.components == 1 else "tcyx"   # always a series, also of one frame
        self.shape = (len(frames),) + self._frame_shape
        self.dtype = np.dtype(np.uint8)
        self.access = "plane"           # one member per frame, and a JPEG is decoded whole
        self.voxel_size_nm = None       # a JPEG's density (JFIF, EXIF) is a print size
        self._last: tuple[int, np.ndarray] | None = None    # the last frame decoded: its c planes are read in turn

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in self.axes[1:])
        t = region.get("t", slice(None))
        if not isinstance(t, slice):    # what the harness asks for: one frame a read
            return np.array(self._frame(range(len(self._members))[t])[idx])    # IndexError outside, like numpy
        frames = [self._frame(k)[idx] for k in range(len(self._members))[t]]
        if not frames:
            return np.empty((0,) + np.empty(self._frame_shape, self.dtype)[idx].shape, self.dtype)
        return np.stack(frames)

    def _bytes(self, e: _Entry) -> bytes:
        """A member's bytes: the stream is re-entered at the member's point and inflated to the member's end."""
        return _Inflate(self._opener, e.point).take(e.offset - e.point.out, e.size)

    def _frame(self, k: int) -> np.ndarray:
        """Frame k as (Y, X) or (C, Y, X), decoded whole and checked against what its header said."""
        last = self._last
        if last is not None and last[0] == k:
            return last[1]
        e = self._members[k]
        data = self._bytes(e)
        if _frame_header(data, True) != self._kind:
            raise ValueError(f"{self._url}: member {e.name!r} read back is not the JPEG the scan saw "
                             f"({self._kind.said()})")
        a = np.asarray(imagecodecs.jpeg_decode(data))
        if a.ndim == 3:
            a = np.ascontiguousarray(np.moveaxis(a, 2, 0))
        if a.shape != self._frame_shape or a.dtype != self.dtype:
            raise ValueError(f"{self._url}: member {e.name!r} decoded to {a.dtype} {a.shape}, its header said "
                             f"{self.dtype} {self._frame_shape}")
        self._last = (k, a)
        return a


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the frames of one series from one archive, got {len(src.urls)} urls")
    url = src.urls[0]
    if "::" in url:
        raise ValueError(f"{NAME}: {url}: give the archive's plain url; its members are chosen by params.members, "
                         "not by ::")
    params = src.params
    limit, frame, allow_gaps = params.get("scan_bytes"), params.get("frame"), params.get("allow_gaps")
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 1):
        raise ValueError(f"{NAME}: params.scan_bytes must be a positive integer, the compressed bytes of the "
                         f"archive's start the scan may inflate, got {limit!r}")
    if allow_gaps is not None and not isinstance(allow_gaps, bool):
        raise ValueError(f"{NAME}: params.allow_gaps must be true, false or left out, got {allow_gaps!r}")
    rx = None
    if frame is not None:
        if not isinstance(frame, str) or not frame:
            raise ValueError(f"{NAME}: params.frame must be a regular expression that finds the frame number in a "
                             f"member name, e.g. '_RUN([0-9]+)\\.jpeg$', got {frame!r}")
        try:
            rx = re.compile(frame)
        except re.error as e:
            raise ValueError(f"{NAME}: params.frame {frame!r} is not a regular expression: {e}") from None
    scan = _scan(io, url)
    with scan.lock:     # the bound in whole steps, as the scan inflates
        entries = _chosen(scan, params.get("members"), -(-(SCAN if limit is None else limit) // STEP) * STEP)
    return _Series(scan, _ordered(entries, rx, allow_gaps is True, params["members"], scan))
