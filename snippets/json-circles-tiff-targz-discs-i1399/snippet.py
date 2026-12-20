"""A label only. The circles that a JSON member of a gzip-compressed tar archive lists for the TIFF member of the
same name (`<folder>/<stem>.json` beside `<folder>/<stem>.tif`), drawn as filled discs on that TIFF's pixel grid,
one z plane per TIFF in the order `tiff-targz-page-glob-krokicki-128` gives the same members.

The JSON is the ground truth of a circle-detection set (Zenodo 20639196: synthetic "punch hole" images and real
dPCR droplet images):

    {"domain": {"width": 1.0, "height": 0.8023},            the image area in the units of the circles
     "camera": {"resolution": [2752, 2208], ...},           [width, height] in pixels
     "circles": [{"centre": {"x": .., "y": ..}, "radius": .., ...}, ...]}

Centres and radii are in domain units. One domain unit is `image width / domain.width` pixels, the image width
being the TIFF's own (its first directory). x runs along the columns from the left edge; y runs UP from the
bottom edge (measured, see the README), so a centre lies at column x * f and row (domain.height - y) * f, where
pixel (row r, column c) covers [c, c + 1) x [r, r + 1).

A tar.gz has no index: the archive is inflated once, front to back, when the array is opened. The compressed
bytes come through `io.open` (range requests, counted against the job's cap); of the inflated stream only the
JSON members and the first bytes of each TIFF (its first directory) are looked at, and nothing else is held. A
read then draws its region from the circles kept in memory and fetches nothing."""
import json
import math
import re
import struct
import tarfile
import zlib
from fnmatch import fnmatchcase
from typing import Any, Callable, NamedTuple

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "json-circles-tiff-targz-discs-i1399"
READ = 8 << 20          # compressed bytes asked of the file below at a time: one range request of io
FEED = 1 << 16          # compressed bytes handed to zlib at a time
PIECE = 4 << 20         # inflated bytes produced at a time, at most: what bounds the memory of the scan
JSON_MAX = 64 << 20     # a JSON member longer than this is not read
ENTRIES_MAX = 4096      # a TIFF directory with more entries than this is not one
SHOWN = 12              # names, and folders of an archive, an error lists
CUT = 60                # characters of a string a file states that an error quotes
GLOB_CHARS = "*?["
TIFF = (".tif", ".tiff")
SQUARE = 1e-3           # how far width / domain.width and height / domain.height may differ, as a fraction


class _Circles(NamedTuple):
    """What one JSON member says, checked as far as it can be without its image."""
    width: float            # domain.width
    height: float           # domain.height
    resolution: tuple[int, int] | None      # camera.resolution as [width, height], when the file states it
    xyr: np.ndarray         # (n, 3) float64: centre x, centre y, radius, in domain units, in file order


class _Plane(NamedTuple):
    """One z plane: a TIFF member and the circles of its JSON, in pixels of the TIFF's grid."""
    tiff: str
    json: str
    cx: np.ndarray          # centre, in columns from the left edge of column 0
    cy: np.ndarray          # centre, in rows from the top edge of row 0
    r: np.ndarray           # radius in pixels


class _Inflated:
    """The inflated bytes of a gzip file (one stream or several, one after the other), read front to back, over a
    seekable file `raw` of the compressed bytes. A `raw` that turns out not to be readable by range (NeedsFetch at
    a read) is replaced by `staged()`, the same bytes."""

    def __init__(self, raw: Any, staged: Callable[[], Any], what: str):
        self._raw, self._staged, self._what = raw, staged, what
        self._z: Any = zlib.decompressobj(31)
        self._chunk, self._base, self._i = memoryview(b""), 0, 0   # compressed bytes held, their offset, the next
        self._done = False

    def read(self, n: int | None = -1) -> bytes:
        parts: list[bytes] = []
        left = n if n is not None and n >= 0 else -1
        while left:
            piece = self._inflate(PIECE if left < 0 else min(left, PIECE))
            if not piece:
                break
            parts.append(piece)
            left -= len(piece) if left > 0 else 0
        return b"".join(parts)

    def _inflate(self, n: int) -> bytes:
        """The next inflated bytes, `n` at most; none at the end of the last stream."""
        while not self._done:
            try:
                if self._z.eof and not self._another():
                    self._done = True
                    break
                if self._i == len(self._chunk):
                    self._load()
                piece = self._chunk[self._i:self._i + FEED]
                out = self._z.decompress(piece, n)
            except zlib.error as e:
                raise ValueError(f"{self._what} is not a gzip stream, or a broken one, at its byte "
                                 f"{self._base + self._i}: {e}") from None
            # what zlib left of the piece: behind a stream's end unused_data (unconsumed_tail may repeat it there)
            self._i += len(piece) - len(self._z.unused_data if self._z.eof else self._z.unconsumed_tail)
            if out:
                return out
            if not piece:
                raise ValueError(f"{self._what} ends at its byte {self._base + self._i}, inside its gzip stream: "
                                 "the file is cut short")
        return b""

    def _load(self) -> None:
        self._base += len(self._chunk)
        try:
            self._raw.seek(self._base)
            data = self._raw.read(READ)
        except NeedsFetch:      # a server that ignores Range says so at the first read, not when the file is opened
            self._raw = self._staged()
            self._raw.seek(self._base)
            data = self._raw.read(READ)
        self._chunk, self._i = memoryview(data or b""), 0

    def _another(self) -> bool:
        """At a gzip stream's end: whether another one follows, zero padding skipped. Anything else is the end."""
        while True:
            if self._i == len(self._chunk):
                self._load()
                if not len(self._chunk):
                    return False
            rest = bytes(self._chunk[self._i:]).lstrip(b"\0")
            self._i = len(self._chunk) - len(rest)
            if rest:
                if rest[0] != 0x1f:
                    return False
                self._z = zlib.decompressobj(31)
                return True


def _natural(name: str) -> tuple[list[Any], str]:
    """The key names are ordered by, the one of tiff-targz-page-glob-krokicki-128: runs of digits compare as
    numbers, so image_9 lies before image_10. Text and numbers alternate, so a text is only compared with a text."""
    parts = re.split(r"([0-9]{1,18})", name)
    return [int(p) if i % 2 else p for i, p in enumerate(parts)], name


def _folders(names: list[str]) -> str:
    """The names by folder: each folder with its number of names and its first and last, the first SHOWN."""
    by: dict[str, list[str]] = {}
    for n in sorted(names, key=_natural):
        by.setdefault(n.rpartition("/")[0], []).append(n.rpartition("/")[2])
    parts = [f"{folder + '/' if folder else ''}{{{files[0]}{' ... ' + files[-1] if len(files) > 1 else ''}}} "
             f"({len(files)})" for folder, files in list(by.items())[:SHOWN]]
    return "; ".join(parts) + (f"; and {len(by) - SHOWN} more folders" if len(by) > SHOWN else "")


def _quote(value: Any) -> str:
    """Something a file states, for an error: cut, and with what does not print escaped."""
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return repr(text[:CUT] + ("..." if len(text) > CUT else ""))


def _stem(name: str) -> str | None:
    """A TIFF member's name without its extension; None for a name that is not a TIFF's."""
    low = name.lower()
    for ext in TIFF:
        if low.endswith(ext):
            return name[:-len(ext)]
    return None


def _number(value: Any) -> float | None:
    """A JSON number as a float; None for anything else (true and false are not numbers here)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _tiff_size(member: Any, where: str) -> tuple[int, int]:
    """(rows, columns) of a TIFF's first directory, read front to back from the start of the member: the header,
    the bytes up to the directory (dropped) and the directory's entries. No pixel is decoded."""
    def take(n: int) -> bytes:
        data = member.read(n)
        if len(data) != n:
            raise ValueError(f"{where} ends inside its TIFF header or first directory: it is not a whole TIFF")
        return data

    head = take(8)
    order = {b"II": "<", b"MM": ">"}.get(head[:2])
    magic = struct.unpack(order + "H", head[2:4])[0] if order else None
    if magic == 42:
        at, count_fmt, entry, value_at = struct.unpack(order + "I", head[4:8])[0], "H", 12, 8
        done = 8
    elif magic == 43:
        at, count_fmt, entry, value_at = struct.unpack(order + "Q", take(8))[0], "Q", 20, 12
        done = 16
    else:
        raise ValueError(f"{where} is not a TIFF file (it starts with {head[:4]!r}); narrow params.members to "
                         "the TIFF members")
    if at < done:
        raise ValueError(f"{where}: its TIFF header puts the first directory at byte {at}, inside the header")
    while done < at:                            # a directory behind the pixels: what lies before it is dropped
        done += len(take(min(at - done, PIECE)))
    count = struct.unpack(order + count_fmt, take(struct.calcsize(count_fmt)))[0]
    if not 0 < count <= ENTRIES_MAX:
        raise ValueError(f"{where}: its first TIFF directory states {count} entries; it is not read")
    entries = take(count * entry)
    size: dict[int, int] = {}
    for k in range(count):
        tag, kind, n = struct.unpack(order + ("HHI" if entry == 12 else "HHQ"), entries[k * entry:][:value_at])
        fmt = {3: "H", 4: "I", 16: "Q"}.get(kind)
        if tag in (256, 257) and fmt and n == 1:        # ImageWidth, ImageLength: one SHORT, LONG or LONG8
            size[tag] = struct.unpack(order + fmt, entries[k * entry + value_at:][:struct.calcsize(fmt)])[0]
    if len(size) != 2 or min(size.values()) < 1:
        raise ValueError(f"{where}: its first TIFF directory states no ImageWidth and ImageLength")
    return size[257], size[256]


def _circles(data: bytes, where: str) -> _Circles:
    """The circles of one JSON member; a ValueError that says what the file holds where it is not such a file."""
    try:
        doc = json.loads(data.decode("utf-8-sig"))      # NaN, as the real sets write their uncertainties, is read
    except (ValueError, RecursionError) as e:
        raise ValueError(f"{where} is not JSON: {e}") from None
    has = f"it holds {_quote(sorted(doc)) if isinstance(doc, dict) else type(doc).__name__}"
    if not isinstance(doc, dict) or not isinstance(doc.get("domain"), dict) or not isinstance(doc.get("circles"),
                                                                                              list):
        raise ValueError(f"{where} is not a circle file: an object with 'domain' {{width, height}} and a list "
                         f"'circles' is read, {has}")
    width, height = _number(doc["domain"].get("width")), _number(doc["domain"].get("height"))
    if (width is None or height is None or not (math.isfinite(width) and math.isfinite(height))
            or width <= 0 or height <= 0):
        raise ValueError(f"{where}: 'domain' must give a width and a height above 0, the size of the image in "
                         f"the units of the circles; it is {_quote(doc['domain'])}")
    resolution = None
    camera = doc.get("camera")
    if isinstance(camera, dict) and camera.get("resolution") is not None:
        res = camera["resolution"]
        if (not isinstance(res, list) or len(res) != 2
                or any(isinstance(v, bool) or not isinstance(v, int) or v < 1 for v in res)):
            raise ValueError(f"{where}: 'camera.resolution' must be [width, height] in pixels, it is {_quote(res)}")
        resolution = (res[0], res[1])
    xyr = np.empty((len(doc["circles"]), 3))
    for k, circle in enumerate(doc["circles"]):
        centre = circle.get("centre") if isinstance(circle, dict) else None
        x, y = (_number(centre.get("x")), _number(centre.get("y"))) if isinstance(centre, dict) else (None, None)
        r = _number(circle.get("radius")) if isinstance(circle, dict) else None
        if x is None or y is None or r is None or not (math.isfinite(x) and math.isfinite(y) and math.isfinite(r)):
            raise ValueError(f"{where}: circle {k + 1} of {len(doc['circles'])} (counted from 1) has no finite "
                             f"'centre' {{x, y}} and 'radius', it is {_quote(circle)}. A circle without a place "
                             "is not left out: the plane would say there is no object")
        if r <= 0:
            raise ValueError(f"{where}: circle {k + 1} of {len(doc['circles'])} (counted from 1) has the radius "
                             f"{r!r}; a radius above 0 is drawn")
        xyr[k] = x, y, r
    return _Circles(width, height, resolution, xyr)


class _Scan(NamedTuple):
    """What one pass over an archive found."""
    tiffs: dict[str, tuple[int, int]]       # each chosen TIFF member, in archive order: (rows, columns)
    jsons: dict[str, _Circles | str]        # each JSON member beside a possible TIFF: its circles, or why not
    names: list[str]                        # every regular file the pass came by
    complete: bool                          # whether the pass reached the archive's end


def _scan(io: IO, url: str, members: str | None, count: int | None) -> _Scan:
    """One pass over the archive, front to back: the first directory of each TIFF the selection takes and the
    circles of each JSON whose name is such a TIFF's. With `count` the pass ends at the count-th TIFF once the
    JSON of each TIFF found has been seen (in the example a JSON lies before its TIFF)."""
    def staged() -> Any:        # a server without Range or Content-Length: the archive has to be staged whole
        return open(io.fetch(url), "rb")

    def chosen(name: str) -> bool:
        return fnmatchcase(name, members) if members is not None else name.lower().endswith(TIFF)

    try:
        raw = io.open(url)
    except NeedsFetch:
        raw = staged()
    tiffs: dict[str, tuple[int, int]] = {}
    jsons: dict[str, _Circles | str] = {}
    names: list[str] = []
    complete = False
    try:
        with tarfile.open(fileobj=_Inflated(raw, staged, url), mode="r|", bufsize=1 << 20) as tar:
            while True:
                if count is not None and len(tiffs) == count and all(_stem(n) + ".json" in jsons for n in tiffs):
                    break
                info = tar.next()
                if info is None:
                    complete = True
                    break
                if not info.isfile():
                    continue
                name = info.name
                names.append(name)
                if chosen(name) and (count is None or len(tiffs) < count):
                    if name in tiffs:
                        raise ValueError(f"{url} holds the member {name!r} twice; which one is the plane is not "
                                         "said")
                    if _stem(name) is None:
                        raise ValueError(f"params.members {members!r} matches {name!r} in {url}, which is not "
                                         "named .tif or .tiff: the glob names the TIFF members, as the raw's "
                                         "reader takes it, and the circles are read from the .json beside each")
                    tiffs[name] = _tiff_size(tar.extractfile(info), f"{url} member {name!r}")
                elif name.endswith(".json") and any(chosen(name[:-5] + ext) for ext in (".tif", ".tiff", ".TIF",
                                                                                         ".TIFF")):
                    if name in jsons:
                        raise ValueError(f"{url} holds the member {name!r} twice; which one holds the circles is "
                                         "not said")
                    if info.size > JSON_MAX:
                        jsons[name] = f"{url} member {name!r} is {info.size} bytes long; a circle file is not"
                        continue
                    try:
                        jsons[name] = _circles(tar.extractfile(info).read(), f"{url} member {name!r}")
                    except ValueError as e:     # said when the plane is asked for, not for a file no plane needs
                        jsons[name] = str(e)
    except tarfile.TarError as e:
        raise ValueError(f"{url} is not a tar archive under its gzip coding: {e}") from None
    return _Scan(tiffs, jsons, names, complete)


def _offers(scan: _Scan, url: str) -> str:
    """What the archive holds, for an error: its files by folder, with the first and last name of each."""
    tiffs = [n for n in scan.names if _stem(n) is not None]
    circles = [n for n in scan.names if n.endswith(".json")]
    other = [n for n in scan.names if _stem(n) is None and not n.endswith(".json")]
    return (f"{url} holds {len(scan.names)} files" + ("" if scan.complete else " up to where params.count ended "
                                                       "the scan")
            + f", {len(tiffs)} named .tif or .tiff: {_folders(tiffs) if tiffs else 'none'}; {len(circles)} named "
            f".json: {_folders(circles) if circles else 'none'}" + (f"; the others: {_folders(other)}" if other
                                                                     else ""))


def _planes(scan: _Scan, url: str, asked: str) -> tuple[list[_Plane], tuple[int, int]]:
    """The planes in the raw reader's order, each TIFF with the circles of its JSON in pixels."""
    files = sorted(scan.tiffs, key=_natural)
    rows, cols = scan.tiffs[files[0]]
    other = [n for n in files if scan.tiffs[n] != (rows, cols)]
    if other:
        raise ValueError(f"the {len(files)} members {asked} matches in {url} are not one grid: {files[0]!r} is "
                         f"{rows} x {cols} (rows x columns) and {len(other)} are not, the first {other[0]!r} "
                         f"with {scan.tiffs[other[0]][0]} x {scan.tiffs[other[0]][1]}. Narrow params.members to "
                         "members of one size")
    bare = [n for n in files if _stem(n) + ".json" not in scan.jsons]
    if bare:
        raise ValueError(f"{len(bare)} of the {len(files)} members {asked} matches have no circle file "
                         f"<stem>.json beside them, the first {bare[:SHOWN]}: such an image has no ground truth, "
                         "and an empty plane would say that it holds no circle. Narrow params.members, here and "
                         f"for the raw, to the images that have one; {_offers(scan, url)}")
    planes = []
    for name in files:
        member = _stem(name) + ".json"
        found = scan.jsons[member]
        if isinstance(found, str):
            raise ValueError(found)
        where = f"{url} member {member!r}"
        if found.resolution is not None and found.resolution != (cols, rows):
            raise ValueError(f"{where} states camera.resolution {list(found.resolution)} (width, height) and its "
                             f"image {name!r} is {cols} wide and {rows} high: the circles were not written for "
                             "these pixels")
        f = cols / found.width                  # pixels per domain unit, from the image's width
        if abs(rows / found.height - f) > SQUARE * f:
            raise ValueError(f"{where}: domain {found.width!r} x {found.height!r} on an image {cols} wide and "
                             f"{rows} high is {f:.6g} pixels per unit along x and {rows / found.height:.6g} "
                             "along y: a circle of the domain is not a circle of the image, and it is not drawn "
                             "as one")
        cx, cy, r = found.xyr[:, 0] * f, (found.height - found.xyr[:, 1]) * f, found.xyr[:, 2] * f
        out = np.flatnonzero((cx + r < 0) | (cx - r > cols) | (cy + r < 0) | (cy - r > rows))
        if out.size:
            k = int(out[0])
            raise ValueError(f"{where}: {out.size} of its {len(r)} circles lie wholly outside the image, the "
                             f"first circle {k + 1} with centre x {float(found.xyr[k, 0])!r}, y "
                             f"{float(found.xyr[k, 1])!r} and radius {float(found.xyr[k, 2])!r} in a domain of "
                             f"{found.width!r} x {found.height!r}: the circles are not in this domain's units")
        if len(r) > np.iinfo(np.uint16).max:
            raise ValueError(f"{where} lists {len(r)} circles; a plane holds at most 65535 ids")
        planes.append(_Plane(name, member, cx, cy, r))
    return planes, (rows, cols)


class _Discs:
    """One zyx (yx for one member) instance label: a plane per TIFF member, the discs of its circles."""

    def __init__(self, planes: list[_Plane], grid: tuple[int, int]):
        self._planes, self._grid = planes, grid
        n = len(planes)
        self.axes = ("z" if n > 1 else "") + "yx"
        self.shape = ((n,) if n > 1 else ()) + grid
        self.dtype = np.dtype(np.uint16)
        self.voxel_size_nm = None       # neither the TIFFs nor the JSONs state one: the domain is normalised
        self.access = "plane"           # a member per plane, as the raw; a read draws its box and fetches nothing

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ysel, xsel = region.get("y", slice(None)), region.get("x", slice(None))
        rows = np.arange(self._grid[0])[ysel if isinstance(ysel, slice) else [range(self._grid[0])[ysel]]]
        cols = np.arange(self._grid[1])[xsel if isinstance(xsel, slice) else [range(self._grid[1])[xsel]]]
        inner = (slice(None) if isinstance(ysel, slice) else 0, slice(None) if isinstance(xsel, slice) else 0)
        n = len(self._planes)
        if "z" not in self.axes:
            return self._draw(0, rows, cols)[inner]
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._draw(range(n)[z], rows, cols)[inner]       # IndexError when out of range, like numpy
        out = np.zeros((len(range(n)[z]), len(rows), len(cols)), self.dtype)
        for i, k in enumerate(range(n)[z]):
            out[i] = self._draw(k, rows, cols)
        return out[(slice(None),) + inner]

    def _draw(self, k: int, rows: np.ndarray, cols: np.ndarray) -> np.ndarray:
        """Plane k at the pixels (rows x cols), any rows and columns of the grid in any order. A pixel belongs to
        a disc when its centre is no further from the circle's centre than the radius; where several discs hold
        it, to the one with the least power, distance squared less radius squared (the overlap of two discs is
        cut along the line through the two points where their circles cross), the earlier circle when equal. A
        pixel's value depends on the pixel alone, so a region is the same pixels as that cut of the plane."""
        plane = self._planes[k]
        out = np.zeros((len(rows), len(cols)), self.dtype)
        if not out.size:
            return out
        best = np.full(out.shape, np.inf)
        y, x = rows + 0.5, cols + 0.5               # pixel centres
        for i in range(len(plane.r)):
            cx, cy, r = plane.cx[i], plane.cy[i], plane.r[i]
            dy, dx = y - cy, x - cx
            ys, xs = np.flatnonzero(np.abs(dy) <= r), np.flatnonzero(np.abs(dx) <= r)
            if not ys.size or not xs.size:
                continue
            power = (dy[ys] ** 2)[:, None] + (dx[xs] ** 2)[None, :] - r * r
            window = np.ix_(ys, xs)
            take = (power <= 0) & (power < best[window])
            if take.any():
                best[window] = np.where(take, power, best[window])
                out[window] = np.where(take, i + 1, out[window])
        return out


def _params(src: Source) -> tuple[str | None, int | None]:
    members, count = src.params.get("members"), src.params.get("count")
    if members is not None and not (isinstance(members, str) and members):
        raise ValueError(f"params.members must be a member name or a glob over member names, got {members!r}")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be a positive integer, got {count!r}")
    if count is None and members is not None and not any(ch in members for ch in GLOB_CHARS):
        count = 1               # a plain name is one member: the scan stops at it
    return members, count


_OPENED: dict[tuple[int, str, str | None, int | None], tuple[IO, list[_Plane], tuple[int, int]]] = {}
# by io, url and params: an array opened again in one job does not inflate the archive again; the io is held so
# that its id stays its own


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the members of one archive, got {len(src.urls)} urls; several archives "
                         "are several label entries of the binding, one per raw")
    url = src.urls[0]
    if "::" in url:
        raise ValueError(f"{NAME} takes the archive's plain url and names its members with params.members (a "
                         f"glob over the TIFF members, the raw's own), got {url!r}: 'url::member' is a zip "
                         "member to io, and a tar.gz has none")
    members, count = _params(src)
    key = (id(io), url, members, count)
    if key not in _OPENED:
        asked = f"params.members {members!r}" if members is not None else "the default, every .tif or .tiff member,"
        scan = _scan(io, url, members, count)
        if not scan.tiffs:
            raise ValueError(f"no member of {url} matches {asked}; {_offers(scan, url)}")
        if src.params.get("count") is not None and len(scan.tiffs) < count:
            raise ValueError(f"{url}: only {len(scan.tiffs)} members match {asked} and params.count says "
                             f"{count}; {_offers(scan, url)}")
        planes, grid = _planes(scan, url, asked)
        _OPENED[key] = io, planes, grid
    return _Discs(_OPENED[key][1], _OPENED[key][2])
