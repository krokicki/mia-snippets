"""PNG tiles and their masks, two members per tile of one gzip-compressed tar archive, told apart by the ending
of their names (`<stem>_HE.png` and `<stem>_mask.png`) and stored in an order that has nothing to do with the
names: a tile's two members may lie far apart, either one first.

A tar.gz has no index and cannot be read by range, and such an archive may be far larger than a job may fetch. So
the reader scans the START of the archive, once, as far as the binding says (`scan_members`: that many files;
`scan_bytes`: that many compressed bytes), and presents the tiles that are complete there: the stems for which
BOTH members lie in the scanned part. Every other member is left out, whichever of the two it is. The complete
stems, sorted, are the z planes. A raw bound with `suffix: _HE.png`, `pair_suffix: _mask.png` and a label bound
with the two exchanged, on the same url and the same scan, therefore hold the same stems in the same order: plane
k of the label is the mask of plane k of the raw.

The scan inflates the gzip stream from its first byte: the compressed bytes come through `io.open` (range
requests, cached in blocks, counted against the job's cap). It reads each member's tar header and the PNG header
(IHDR) of the members that end in one of the two suffixes, and keeps no pixels. For each of this array's members
it keeps a copy of the inflater's state at the 1 MiB step of the archive the member starts in; `read` re-enters
the stream there, so a plane costs its own member and at most 1 MiB of compressed bytes before it, from the block
cache, not the archive again."""
import struct
import tarfile
import zlib
from collections import Counter
from typing import Any, BinaryIO, Callable, NamedTuple, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "png-targz-stem-pairs-i1590"
STEP = 1 << 20          # compressed bytes inflated at a time; the stream can be re-entered at each: io's cache block
SCAN_READ = 32 << 20    # the most compressed bytes asked of io at a time during the scan: four 8 MiB range requests
                        # side by side. The scan asks for 1 MiB first and doubles, so a short scan stays cheap
PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33               # the signature and the IHDR chunk: all the scan reads of a member
# PNG colour type -> (what it is, samples per pixel, whether the last sample is alpha)
COLOUR = {0: ("grey", 1, False), 2: ("RGB", 3, False), 3: ("palette", 1, False),
          4: ("grey with alpha", 2, True), 6: ("RGB with alpha", 4, True)}
ALPHA = ("drop", "ignore")
T = TypeVar("T")


class _Point(NamedTuple):
    """Where the gzip stream can be re-entered: `state` is the inflater before compressed byte `at`, with `out`
    bytes of the tar produced so far."""
    at: int
    out: int
    state: Any          # a zlib decompressobj; never fed, only copied


class _Png(NamedTuple):
    """What a member's IHDR says."""
    height: int
    width: int
    bits: int
    colour: int

    def kind(self) -> str:
        what = COLOUR[self.colour][0] if self.colour in COLOUR else f"colour type {self.colour}"
        return f"{self.height}x{self.width} {what} {self.bits} bit"


class _Member(NamedTuple):
    name: str
    offset: int         # of the member's data in the tar (the inflated stream)
    size: int
    png: _Png | None    # None: the member does not start as a PNG file
    point: _Point | None    # the last re-entry point at or before `offset`; kept for this array's members only


class _Scan(NamedTuple):
    own: dict[str, _Member]     # stem -> this array's member (params.suffix)
    pair: dict[str, _Member]    # stem -> the other array's member (params.pair_suffix)
    names: list[str]            # every file of the scanned part
    compressed: int             # compressed bytes inflated
    size: int                   # of the archive, compressed
    ended: bool                 # the scan reached the archive's end

    def stems(self) -> list[str]:
        """The complete stems: both members lie in the scanned part."""
        return sorted(stem for stem in self.own if stem in self.pair)

    def said(self, suffix: str | None, pair_suffix: str | None) -> str:
        """What the scan found, for every error: the match agent chooses the scan and the suffixes from it."""
        where = "the whole archive" if self.ended else "the start of the archive"
        text = (f"the scan read {where}: {len(self.names):,} files in {self.compressed:,} of its {self.size:,} "
                "compressed bytes")
        if suffix is not None and pair_suffix is not None:
            text += (f"; {len(self.own):,} end in {suffix!r}, {len(self.pair):,} in {pair_suffix!r}, and "
                     f"{len(self.stems()):,} stems are complete (have both)")
        return text

    def endings(self) -> str:
        """The endings of the scanned files' names with their numbers: what a suffix is chosen from."""
        if not self.names:
            return "no file lies whole in the scanned part"

        def ending(name: str, marks: str) -> str:
            base = name.rsplit("/", 1)[-1]
            cut = next((base.rfind(mark) for mark in marks if mark in base), 0)
            return base[cut:]

        found = Counter(ending(name, "_.") for name in self.names)
        if len(found) > 8:      # the part behind the last _ is not a kind of file here (a number): the extension
            found = Counter(ending(name, ".") for name in self.names)
        listed = ", ".join(f"{end!r} ({n:,})" for end, n in found.most_common(8))
        more = f" and {len(found) - 8} other endings" if len(found) > 8 else ""
        return (f"the names of the scanned files end in {listed}{more}, e.g. "
                + ", ".join(repr(name) for name in self.names[:3]))


class _Gunzip:
    """The inflated stream of a gzip file, read forward from its start or from a re-entry point, to `limit`
    compressed bytes where one is given. It inflates one STEP only when everything inflated so far has been
    handed out, so `point`, the state before the last step, never lies behind a byte the reader has not been
    given yet."""

    def __init__(self, raw: BinaryIO, point: _Point | None = None, most: int = STEP, limit: int | None = None):
        self._raw, self._ask, self._most, self._limit = raw, STEP, most, limit   # asked of io next, and at most
        self._d = point.state.copy() if point else zlib.decompressobj(31)
        self.at = point.at if point else 0              # compressed bytes inflated
        self.out = point.out if point else 0            # tar bytes produced
        self._block, self._used = b"", 0                # compressed bytes read from io, and how many are inflated
        self._buf = bytearray()                         # produced, not handed out yet
        self.point = point or _Point(0, 0, self._d.copy())
        raw.seek(self.at)

    def _step(self) -> bool:
        """Inflate the next STEP of compressed bytes into the buffer; False at the limit or the end of the file."""
        if self._used >= len(self._block):
            ask = self._ask if self._limit is None else min(self._ask, self._limit - self.at)
            if ask <= 0:
                return False
            self._block, self._used = self._raw.read(ask), 0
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


def _header(head: bytes) -> _Png | None:
    """A member's IHDR from its first bytes; None when they are not a PNG file's."""
    if len(head) < HEAD or head[:8] != PNG or head[12:16] != b"IHDR":
        return None
    width, height, bits, colour = struct.unpack(">IIBB", head[16:26])
    return _Png(height, width, bits, colour)


def _side(name: str, suffix: str | None, pair_suffix: str | None) -> tuple[bool, str] | None:
    """(whether the member is this array's, its stem), or None for a name that ends in neither suffix. A name
    that ends in both ('a_mask.png' with the suffixes '.png' and '_mask.png') belongs to the longer one."""
    sides = [(ending, own) for ending, own in ((suffix, True), (pair_suffix, False)) if ending]
    for ending, own in sorted(sides, key=lambda side: -len(side[0])):
        if name.endswith(ending):
            return own, name[:-len(ending)]
    return None


def _scan(raw: BinaryIO, suffix: str | None, pair_suffix: str | None, scan_members: int | None,
          scan_bytes: int | None) -> _Scan:
    """The files of the start of the archive: its first `scan_members` files, and of those the ones that lie
    whole in what its first `scan_bytes` compressed bytes inflate to."""
    size = raw.seek(0, 2)
    gz = _Gunzip(raw, most=SCAN_READ, limit=scan_bytes)
    seen: list[tuple[_Member, tuple[bool, str] | None]] = []
    stopped = False         # at scan_members, before the archive's end

    def cut() -> bool:      # the scan stopped at scan_bytes, before the archive's end
        return scan_bytes is not None and scan_bytes <= gz.at < size

    try:
        with tarfile.open(fileobj=gz, mode="r|", bufsize=STEP) as tar:
            for info in tar:
                if not info.isreg():
                    continue
                point = gz.point
                if point.out > info.offset_data:
                    raise RuntimeError(f"{info.name}: the stream was inflated past the member's start")
                side = _side(info.name, suffix, pair_suffix)
                png = None
                if side is not None:
                    data = tar.extractfile(info)
                    png = _header(data.read(HEAD) if data is not None else b"")
                seen.append((_Member(info.name, info.offset_data, info.size, png,
                                     point if side is not None and side[0] else None), side))
                if len(seen) == scan_members:
                    stopped = True
                    break
    except tarfile.ReadError:
        if not cut():       # a member or a header that scan_bytes cuts through reads as a truncated archive
            raise
    if cut():               # the files whose bytes all lie in the scanned part
        seen = [(m, side) for m, side in seen if m.offset + m.size <= gz.out]
    own: dict[str, _Member] = {}
    pair: dict[str, _Member] = {}
    for m, side in seen:    # of two members with one name the later one counts, as when the archive is unpacked
        if side is not None:
            (own if side[0] else pair)[side[1]] = m
    return _Scan(own, pair, [m.name for m, _ in seen], gz.at, size, not stopped and not cut())


class _Tiles:
    def __init__(self, io: IO, url: str, suffix: str | None, pair_suffix: str | None, scan_members: int | None,
                 scan_bytes: int | None, alpha: str | None):
        self._io, self._url, self._alpha = io, url, alpha
        if scan_members is None and scan_bytes is None:
            size = self._archive(lambda raw: raw.seek(0, 2))
            raise ValueError(
                f"{NAME}: params.scan_members or params.scan_bytes is needed. {url} is {size:,} compressed bytes "
                "and a tar.gz has no index, so the reader scans its start only and presents the tiles whose two "
                "members both lie there: give the number of files (scan_members) or of compressed bytes "
                "(scan_bytes) to scan, within the job's byte cap; a scan_bytes of the archive's size or more "
                "scans it whole")
        scan = self._archive(lambda raw: _scan(raw, suffix, pair_suffix, scan_members, scan_bytes))
        said = scan.said(suffix, pair_suffix)
        if suffix is None or pair_suffix is None:
            raise ValueError(
                f"{NAME}: params.suffix and params.pair_suffix are needed: the ending of this array's member "
                f"names and of the other array's (a raw '_HE.png' with pair '_mask.png', its label the two "
                f"exchanged). {url}: {said}; {scan.endings()}")
        for which, ending, found in (("suffix", suffix, scan.own), ("pair_suffix", pair_suffix, scan.pair)):
            if not found:
                raise ValueError(f"{NAME}: no file of the scanned part of {url} ends in params.{which} "
                                 f"{ending!r}; {said}; {scan.endings()}")
        stems = scan.stems()
        if not stems:
            raise ValueError(
                f"{NAME}: no stem is complete in the scanned part of {url}: {said}. The archive stores a tile's "
                f"two members apart, e.g. {scan.own[min(scan.own)].name!r} without its {pair_suffix!r}: scan "
                "further (scan_members, scan_bytes)"
                + ("" if not scan.ended else "; the scan read the whole archive, so the suffixes do not pair "
                                             f"these names; {scan.endings()}"))
        self._members = [scan.own[stem] for stem in stems]
        self.stems = stems
        self._png = self._checked(scan, stems, suffix, pair_suffix, said)
        _, samples, has_alpha = COLOUR[self._png.colour]
        if alpha is not None and not has_alpha:
            raise ValueError(f"{NAME}: params.alpha {alpha!r} is given, but the members that end in {suffix!r} "
                             f"are {self._png.kind()}: they have no alpha sample. Leave params.alpha out")
        self._samples = samples - (1 if alpha is not None else 0)
        self._plane_shape = ((self._samples,) if self._samples > 1 else ()) + (self._png.height, self._png.width)
        self.axes = "z" + ("c" if self._samples > 1 else "") + "yx"
        self.shape = (len(stems),) + self._plane_shape
        self.dtype = np.dtype(np.uint8 if self._png.bits == 8 else np.uint16)
        self.access = "plane"           # one member per z plane: any region of it costs the whole member
        self.voxel_size_nm = None       # the tiles state none
        self._last: tuple[int, np.ndarray] | None = None    # the last member decoded: c planes are read one by one

    def _checked(self, scan: _Scan, stems: list[str], suffix: str, pair_suffix: str, said: str) -> _Png:
        """The one size and kind of this array's members, after the checks that make the complete stems one
        array on one grid with the other's: every member a PNG this reader decodes as stored, of one size and
        kind on this side and of the same size on the other."""
        url = self._url
        for members, ending in ((scan.own, suffix), (scan.pair, pair_suffix)):
            bad = [members[stem].name for stem in stems if members[stem].png is None]
            if bad:
                raise ValueError(f"{NAME}: {len(bad):,} of the {len(stems):,} complete stems' members that end in "
                                 f"{ending!r} do not start as a PNG file (signature and IHDR), e.g. {bad[:3]}; "
                                 f"{url}: {said}")
        kinds = Counter(scan.own[stem].png for stem in stems)
        if len(kinds) > 1:
            listed = "; ".join(
                f"{png.kind()}: {n:,}, e.g. {next(scan.own[s].name for s in stems if scan.own[s].png == png)!r}"
                for png, n in kinds.most_common())
            raise ValueError(f"{NAME}: the members that end in {suffix!r} differ in size or kind, and one array "
                             f"has one shape and dtype: {listed}. {url}: {said}")
        png = next(iter(kinds))
        if png.colour not in COLOUR or png.colour == 3 or png.bits not in (8, 16):
            raise ValueError(f"{NAME}: the members that end in {suffix!r} are {png.kind()}: a palette PNG or one "
                             "of 1, 2 or 4 bits is not read, since the decoder would replace the stored values "
                             f"by palette colours or rescale them to 0..255. {url}: {said}")
        apart = [stem for stem in stems
                 if (scan.pair[stem].png.height, scan.pair[stem].png.width) != (png.height, png.width)]
        if apart:
            first = scan.pair[apart[0]]
            raise ValueError(f"{NAME}: {len(apart):,} of the {len(stems):,} complete stems have members of two "
                             f"sizes, so they are not on one grid: {suffix!r} is {png.height}x{png.width}, and "
                             f"e.g. {first.name!r} is {first.png.height}x{first.png.width}. {url}: {said}")
        return png

    def _archive(self, work: Callable[[BinaryIO], T]) -> T:
        """`work` on the archive opened by range; on the whole file, staged once, when the server has no Range
        or Content-Length (NeedsFetch, which a server that ignores Range raises at the first read)."""
        try:
            with self._io.open(self._url) as raw:
                return work(raw)
        except NeedsFetch:
            with open(self._io.fetch(self._url), "rb") as raw:
                return work(raw)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in self.axes if k != "z")
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._members))[sel])[idx]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._members))[sel]]
        if not planes:
            return np.empty((0,) + np.empty(self._plane_shape, self.dtype)[idx].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Member k as (Y, X) or (C, Y, X)."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        m = self._members[k]
        data = self._archive(lambda raw: _Gunzip(raw, m.point).take(m.offset - m.point.out, m.size))
        if _header(data) != self._png:
            raise ValueError(f"{m.name}: the member read back is not the {self._png.kind()} PNG the scan saw")
        a = np.asarray(imagecodecs.png_decode(data))
        stored = COLOUR[self._png.colour][1]
        if a.shape != (self._png.height, self._png.width) + ((stored,) if stored > 1 else ()) \
                or a.dtype != self.dtype:
            raise ValueError(f"{m.name}: decoded to {a.dtype} {a.shape}, its header says {self._png.kind()}")
        if self._alpha is not None:
            if self._alpha == "drop":
                _opaque(a[..., -1], m.name)
            a = a[..., :-1] if self._samples > 1 else a[..., 0]
        a = np.ascontiguousarray(a if a.ndim == 2 else np.moveaxis(a, 2, 0))
        self._last = (k, a)
        return a


def _opaque(alpha: np.ndarray, name: str) -> None:
    """Raise where a pixel's alpha is not the largest value: `alpha: drop` leaves out only an alpha that says
    nothing."""
    full = np.iinfo(alpha.dtype).max
    rows, columns = np.nonzero(alpha != full)
    if rows.size:
        values = np.unique(alpha[rows, columns])
        raise ValueError(
            f"{name}: params.alpha 'drop' leaves the alpha sample out where it is {full} on every pixel, and "
            f"{rows.size:,} of this tile's {alpha.size:,} pixels have another alpha ({values.size} values from "
            f"{int(values[0])} to {int(values[-1])}) in rows {int(rows.min())}..{int(rows.max())} and columns "
            f"{int(columns.min())}..{int(columns.max())}. Bind without params.alpha to read alpha as the last c "
            "plane, or with 'ignore' to leave it out whatever it holds")


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the members of one archive, got {len(src.urls)} urls")
    params = src.params
    suffix, pair_suffix, alpha = params.get("suffix"), params.get("pair_suffix"), params.get("alpha")
    for key, value in (("suffix", suffix), ("pair_suffix", pair_suffix)):
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"{NAME}: params.{key} must be the ending of member names, e.g. '_HE.png', "
                             f"got {value!r}")
    if suffix is not None and suffix == pair_suffix:
        raise ValueError(f"{NAME}: params.suffix and params.pair_suffix are both {suffix!r}; they name the two "
                         "members of a tile, e.g. '_HE.png' and '_mask.png'")
    scan_members, scan_bytes = params.get("scan_members"), params.get("scan_bytes")
    for key, value in (("scan_members", scan_members), ("scan_bytes", scan_bytes)):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 1):
            raise ValueError(f"{NAME}: params.{key} must be a positive integer, got {value!r}")
    if alpha is not None and alpha not in ALPHA:
        raise ValueError(f"{NAME}: params.alpha must be one of {list(ALPHA)} or left out, got {alpha!r}")
    return _Tiles(io, src.urls[0], suffix, pair_suffix, scan_members, scan_bytes, alpha)
