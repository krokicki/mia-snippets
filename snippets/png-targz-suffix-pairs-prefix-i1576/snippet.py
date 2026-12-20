"""PNG tiles of one gzip-compressed tar archive that stores a tile as two members whose names differ in their
ending only (`<stem>_HE.png` the image, `<stem>_mask.png` its mask), in no order that keeps the two together.

An array holds the members that end in `params.suffix`, one per z plane, and only those whose partner, the member
with `params.pair_suffix` in place of the suffix, lies in the same part of the archive. That part is a prefix: the
first `params.scan_mib` MiB of the compressed file. The planes are sorted by stem (the member name without the
suffix), so the array bound with the two suffixes exchanged holds the partners, plane for plane. A member whose
partner lies behind the prefix is left out; how many were is in the error that asks for `params.pairs`, the number
of tiles the prefix holds, which every binding states.

A tar.gz has no index and cannot be read by range, so the prefix is inflated from the archive's first byte once,
at open: the compressed bytes come through `io.open` (range requests, cached in blocks, counted against the job's
cap) and none behind the prefix is asked for. That pass reads the PNG header (IHDR) of each member with one of the
two suffixes and keeps no pixels. It keeps, for each member of the array, a copy of the inflater's state at the
1 MiB step of the archive the member starts in; `read` re-enters the stream there, so a plane costs its own
member and at most 1 MiB of compressed bytes before it, from the block cache, not the prefix again."""
import tarfile
import zlib
from typing import Any, BinaryIO, Callable, NamedTuple, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

STEP = 1 << 20          # compressed bytes inflated at a time; the stream can be re-entered at each: io's cache block
SCAN_READ = 32 << 20    # the most compressed bytes asked of io at a time during the scan: four 8 MiB range requests
                        # side by side. The scan asks for 1 MiB first and doubles, so a short prefix stays cheap
PNG = b"\x89PNG\r\n\x1a\n"
IHDR = 26               # bytes of a PNG up to its colour type: signature, chunk length, "IHDR", width, height, depth
SAMPLES = {0: ("grey",), 2: ("red", "green", "blue"), 4: ("grey", "alpha"), 6: ("red", "green", "blue", "alpha")}
SHOWN = 20              # stems an error lists
T = TypeVar("T")


class _Point(NamedTuple):
    """Where the gzip stream can be re-entered: `state` is the inflater before compressed byte `at`, with `out`
    bytes of the tar produced so far."""
    at: int
    out: int
    state: Any          # a zlib decompressobj; never fed, only copied


class _Member(NamedTuple):
    name: str
    offset: int         # of the member's data in the tar (the inflated stream)
    size: int
    point: _Point       # the last re-entry point at or before `offset`
    head: bytes         # the member's first IHDR bytes


class _Header(NamedTuple):
    """What a PNG's IHDR says of its pixels."""
    height: int
    width: int
    depth: int
    colour: int

    @property
    def samples(self) -> tuple[str, ...]:
        return SAMPLES[self.colour]

    def __str__(self) -> str:
        return f"{self.height}x{self.width} {self.depth} bit {'+'.join(self.samples)}"


class _Scan(NamedTuple):
    """What the prefix holds: per stem the member with `suffix` and the one with `pair_suffix`, either of which
    may be missing; the members with neither suffix are counted."""
    mine: dict[str, _Member]
    partner: dict[str, _Member]
    others: int
    scanned: int        # compressed bytes inflated
    length: int         # of the archive, compressed


class _Gunzip:
    """The inflated stream of a gzip file, read forward from its start or from a re-entry point, up to the
    compressed byte `limit`. It inflates one STEP only when everything inflated so far has been handed out, so
    `point`, the state before the last step, never lies behind a byte the reader has not been given yet."""

    def __init__(self, raw: BinaryIO, point: _Point | None = None, most: int = STEP, limit: int | None = None):
        self._raw, self._ask, self._most = raw, STEP, most      # compressed bytes asked of io next, and at most
        self._limit = limit
        self._d = point.state.copy() if point else zlib.decompressobj(31)
        self.at = point.at if point else 0              # compressed bytes inflated
        self.out = point.out if point else 0            # tar bytes produced
        self._block, self._used = b"", 0                # compressed bytes read from io, and how many are inflated
        self._buf = bytearray()                         # produced, not handed out yet
        self.point = point or _Point(0, 0, self._d.copy())
        raw.seek(self.at)

    def _step(self) -> bool:
        """Inflate the next STEP of compressed bytes into the buffer; False at the end of the file or the limit."""
        if self._used >= len(self._block):
            ask = self._ask if self._limit is None else min(self._ask, self._limit - self.at)
            self._block, self._used = (self._raw.read(ask) if ask > 0 else b""), 0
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


def _header(m: _Member) -> _Header:
    """The member's IHDR; a member that is not a PNG this snippet reads raises."""
    head = m.head
    if len(head) < IHDR or head[:8] != PNG or head[12:16] != b"IHDR":
        raise ValueError(f"{m.name}: not a PNG file: its first bytes are {head[:16]!r}")
    h = _Header(int.from_bytes(head[20:24], "big"), int.from_bytes(head[16:20], "big"), head[24], head[25])
    if h.colour not in SAMPLES or h.depth not in (8, 16):
        # the decoder would replace palette indices by colours and rescale 1/2/4 bit values to 0..255
        raise ValueError(f"{m.name}: a PNG of bit depth {h.depth} and colour type {h.colour} "
                         f"({'a palette' if h.colour == 3 else 'fewer than 8 bits a sample'}); this snippet reads "
                         "grey and colour PNGs of 8 or 16 bit, whose stored values the decoder returns unchanged")
    return h


def _some(stems: list[str]) -> str:
    return ", ".join(stems[:SHOWN]) + (f", ... ({len(stems) - SHOWN} more)" if len(stems) > SHOWN else "")


class _Tiles:
    def __init__(self, io: IO, url: str, suffix: str, pair_suffix: str, scan_mib: int, pairs: int | None,
                 channels: list[int] | None):
        self._io, self._url = io, url
        scan = self._scan(suffix, pair_suffix, scan_mib << 20)
        stems = sorted(set(scan.mine) & set(scan.partner))
        self._check_pairs(scan, stems, suffix, pair_suffix, scan_mib, pairs)
        self._members = [scan.mine[s] for s in stems]
        self.members = [m.name for m in self._members]              # the member of each z plane, for a reader
        self.unpaired = {suffix: len(scan.mine) - len(stems), pair_suffix: len(scan.partner) - len(stems)}
        self._header = self._one_header(scan, stems, suffix, pair_suffix)
        names = self._header.samples
        self._channels = _checked_channels(channels, names, suffix, str(self._header))
        self._alpha_out = names[-1] == "alpha" and self._channels is not None and len(names) - 1 not in self._channels
        grey = len(names) == 1
        c = len(names) if self._channels is None else len(self._channels)
        self._plane_shape = (self._header.height, self._header.width) if grey \
            else (c, self._header.height, self._header.width)
        self.axes = "zyx" if grey else "zcyx"
        self.shape = (len(stems),) + self._plane_shape
        self.dtype = np.dtype(np.uint8 if self._header.depth == 8 else np.uint16)
        self.access = "plane"           # one member per z plane: any region of it costs the whole member
        self.voxel_size_nm = None       # a PNG's pHYs chunk describes print size
        self._last: tuple[int, np.ndarray] | None = None    # the last member decoded: c planes are read one by one

    def _archive(self, work: Callable[[BinaryIO], T]) -> T:
        """`work` on the archive opened by range; on the whole file, staged once, when the server has no Range
        or Content-Length (NeedsFetch, which a server that ignores Range raises at the first read)."""
        try:
            with self._io.open(self._url) as raw:
                return work(raw)
        except NeedsFetch:
            with open(self._io.fetch(self._url), "rb") as raw:
                return work(raw)

    def _scan(self, suffix: str, pair_suffix: str, limit: int) -> _Scan:
        """The regular members of the archive's first `limit` compressed bytes, by suffix and stem. A member is in
        the prefix when all of its bytes are: the one the prefix cuts is not."""
        def scan(raw: BinaryIO) -> _Scan:
            length = raw.seek(0, 2)
            gz = _Gunzip(raw, most=SCAN_READ, limit=limit)
            found: dict[str, dict[str, _Member]] = {suffix: {}, pair_suffix: {}}
            others = 0
            try:
                with tarfile.open(fileobj=gz, mode="r|", bufsize=STEP) as tar:
                    for info in tar:
                        if not info.isreg():
                            continue
                        mine = next((s for s in (suffix, pair_suffix) if info.name.endswith(s)), None)
                        if mine is None:
                            others += 1
                            continue
                        point = gz.point            # before the header bytes are read, which may inflate a step
                        if point.out > info.offset_data:
                            raise RuntimeError(f"{info.name}: the stream was inflated past the member's start")
                        data = tar.extractfile(info)
                        head = data.read(IHDR) if data is not None else b""
                        stem = info.name[:len(info.name) - len(mine)]
                        if stem in found[mine]:
                            raise ValueError(f"{self._url} holds the member {info.name!r} twice; which of the two "
                                             "is the tile is not said")
                        found[mine][stem] = _Member(info.name, info.offset_data, info.size, point, head)
            except tarfile.ReadError:
                if gz.at < min(limit, length):      # not the cut of the prefix: the archive itself is damaged
                    raise
            whole = {s: {stem: m for stem, m in found[s].items() if m.offset + m.size <= gz.out} for s in found}
            return _Scan(whole[suffix], whole[pair_suffix], others, gz.at, length)

        return self._archive(scan)

    def _check_pairs(self, scan: _Scan, stems: list[str], suffix: str, pair_suffix: str, scan_mib: int,
                     pairs: int | None) -> None:
        """`pairs` is the number of tiles the prefix holds; any other answer raises with what it holds."""
        if pairs == len(stems) and stems:
            return
        part = (f"the whole archive ({scan.length:,} bytes)" if scan.scanned >= scan.length else
                f"the first {scan_mib} MiB of the archive's {scan.length:,} bytes")
        lone = len(scan.mine) - len(stems), len(scan.partner) - len(stems)
        said = "is not set" if pairs is None else f"says {pairs}"
        text = (f"params.pairs {said}: {part} ({self._url}) holds {len(scan.mine)} whole members that end in "
                f"{suffix!r}, {len(scan.partner)} that end in {pair_suffix!r} and {scan.others} others; "
                f"{len(stems)} tiles have both, {lone[0]} {suffix!r} members and {lone[1]} {pair_suffix!r} members "
                "have their partner behind the prefix or not at all and are left out. ")
        if not stems:
            more = "" if scan.scanned >= scan.length else "a larger params.scan_mib, or "
            names = sorted(m.name for m in list(scan.mine.values())[:3] + list(scan.partner.values())[:3])
            raise ValueError(text + f"No tile can be read: {more}other suffixes are needed (a stem is the member "
                             f"name without its suffix, and the two names of a tile have one stem). Members seen: "
                             f"{', '.join(names) or 'none with either suffix'}")
        raise ValueError(text + f"Set params.pairs: {len(stems)} on this array and on the one bound with the two "
                         f"suffixes exchanged, or change params.scan_mib (the same on both). The tiles, by stem, "
                         f"in z order: {_some(stems)}")

    def _one_header(self, scan: _Scan, stems: list[str], suffix: str, pair_suffix: str) -> _Header:
        """The header every member of the array has. An array has one shape, and a tile's two members one height
        and width; members that differ raise with what there is."""
        mine = {s: _header(scan.mine[s]) for s in stems}
        kinds: dict[_Header, list[str]] = {}
        for s in stems:
            kinds.setdefault(mine[s], []).append(s)
        if len(kinds) > 1:
            said = "; ".join(f"{len(v)} are {k} (e.g. {v[0]}{suffix})" for k, v in kinds.items())
            raise ValueError(f"the {len(stems)} members that end in {suffix!r} are not of one size and kind, so "
                             f"they are not one array: {said}")
        for s in stems:
            other = _header(scan.partner[s])
            if (other.height, other.width) != (mine[s].height, mine[s].width):
                raise ValueError(f"{scan.mine[s].name} is {mine[s]} and {scan.partner[s].name} is {other}: the two "
                                 "members of a tile are not on one grid")
        return mine[stems[0]]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in self.axes[1:])
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._members))[sel])[idx]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._members))[sel]]
        if not planes:
            return np.empty((0,) + np.empty(self._plane_shape, self.dtype)[idx].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Member k as (Y, X) or (C, Y, X): the stored samples, those `channels` names."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        m = self._members[k]
        data = self._archive(lambda raw: _Gunzip(raw, m.point).take(m.offset - m.point.out, m.size))
        a = np.asarray(imagecodecs.png_decode(data))
        samples = len(self._header.samples)
        stored = (self._header.height, self._header.width) + ((samples,) if samples > 1 else ())
        if a.shape != stored or a.dtype != self.dtype:
            raise ValueError(f"{m.name}: decoded to {a.dtype} {a.shape}, its header says {self._header}; a "
                             "transparency chunk (tRNS) that the decoder turns into a sample is not read")
        if a.ndim == 3:
            if self._alpha_out and int(a[..., -1].min()) != np.iinfo(a.dtype).max:
                raise ValueError(f"{m.name}: its alpha sample is not opaque everywhere (lowest value "
                                 f"{int(a[..., -1].min())}), and params.channels leaves alpha out: the colours "
                                 "of a transparent pixel are not image data. Bind alpha as a channel or not this "
                                 "tile")
            a = np.moveaxis(a if self._channels is None else a[..., self._channels], 2, 0)
        a = np.ascontiguousarray(a)
        self._last = (k, a)
        return a


def _checked_channels(channels: list[int] | None, names: tuple[str, ...], suffix: str, kind: str) -> list[int] | None:
    """`channels` as indices into the stored samples, or None for all of them."""
    if channels is None:
        return None
    offer = ", ".join(f"{i} {n}" for i, n in enumerate(names))
    if len(names) == 1:
        raise ValueError(f"params.channels is {channels!r}, but the members that end in {suffix!r} are {kind}: "
                         "one sample a pixel, read without a c axis. Leave channels out")
    ok = (isinstance(channels, list) and len(channels) > 0
          and all(isinstance(c, int) and not isinstance(c, bool) and 0 <= c < len(names) for c in channels)
          and len(set(channels)) == len(channels))
    if not ok:
        raise ValueError(f"params.channels must list, each once, some of the samples the members that end in "
                         f"{suffix!r} store ({kind}): {offer}; got {channels!r}")
    return list(channels)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"this snippet reads the members of one tar.gz archive, got {len(src.urls)} urls")
    p = src.params
    suffix, pair_suffix, scan_mib, pairs = p.get("suffix"), p.get("pair_suffix"), p.get("scan_mib"), p.get("pairs")
    for key, value in (("suffix", suffix), ("pair_suffix", pair_suffix)):
        if not isinstance(value, str) or not value:
            raise ValueError(f"params.{key} must be the ending of a member name, e.g. '_HE.png', got {value!r}")
    if suffix.endswith(pair_suffix) or pair_suffix.endswith(suffix):
        raise ValueError(f"params.suffix {suffix!r} and params.pair_suffix {pair_suffix!r}: one is the ending of "
                         "the other, so a member name would have both; give endings that tell the two apart")
    for key, value, least in (("scan_mib", scan_mib, 1), ("pairs", pairs, 1)):
        if key == "pairs" and value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or value < least:
            raise ValueError(f"params.{key} must be a whole number of {least} or more, got {value!r}")
    return _Tiles(io, src.urls[0], suffix, pair_suffix, scan_mib, pairs, p.get("channels"))
