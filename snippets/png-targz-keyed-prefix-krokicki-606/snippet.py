"""Grey PNG members of a gzip-compressed tar archive that stores the files of one patch apart and in no order:
the files are grouped by a key taken from their names (`key`), and an array presents one file of each patch
(`zyx`) or several as channels (`zcyx`), one patch per z plane in key order. Only the patches that have every
file the binding asks for (`files` and `require`) within the first `prefix_bytes` compressed bytes of the
archive are presented, so every array bound with the same `key`, `prefix_bytes` and file set holds the same
patches in the same order: plane k of a label is the mask of plane k of its raw.

A tar.gz has no index and cannot be read by range, so the prefix is inflated from the archive's first byte
once per job, at open, through `io.open` (range requests, cached in blocks, counted against the job's cap).
That pass keeps no pixels: it keeps each matched member's place, what its PNG header says, and a copy of the
inflater's state at the 1 MiB step of the archive the member starts in. `read` re-enters the stream there, so
a plane costs its own member and at most 1 MiB of compressed bytes before it, from the block cache."""
import re
import struct
import tarfile
import zlib
from collections import OrderedDict
from typing import Any, BinaryIO, Callable, NamedTuple, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

STEP = 1 << 20          # compressed bytes inflated at a time; the stream can be re-entered at each: io's cache block
SCAN_READ = 32 << 20    # the most compressed bytes asked of io at a time during the scan: four 8 MiB range requests
                        # side by side. The scan asks for 1 MiB first and doubles, so a short prefix stays cheap
PNG = b"\x89PNG\r\n\x1a\n"
COLOUR = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGBA"}
HELD = 256              # decoded members kept: the channels of a patch are read one after another
LISTED = 40             # kinds or names an error lists at most
T = TypeVar("T")


class _Point(NamedTuple):
    """Where the gzip stream can be re-entered: `state` is the inflater before compressed byte `at`, with `out`
    bytes of the tar produced so far."""
    at: int
    out: int
    state: Any          # a zlib decompressobj; never fed, only copied


class _File(NamedTuple):
    name: str
    offset: int         # of the member's data in the tar (the inflated stream)
    size: int
    point: _Point       # the last re-entry point at or before `offset`
    head: tuple[int, int, int, int] | None      # width, height, bit depth, colour type; None: not a PNG file


class _Index(NamedTuple):
    """What one pass over the prefix found."""
    patches: dict[tuple[str, ...], dict[str, _File]]    # key -> kind -> file
    kinds: dict[str, int]                               # kind -> its number of files
    twice: dict[tuple[tuple[str, ...], str], str]       # (key, kind) stored more than once -> the later name
    names: list[str]            # the first regular members, for an error
    members: int                # regular members that lie whole within the prefix
    read: int                   # compressed bytes inflated
    size: int                   # of the archive


class _Gunzip:
    """The inflated stream of a gzip file, read forward from its start or from a re-entry point, to compressed
    byte `limit` at most. It inflates one STEP only when everything inflated so far has been handed out, so
    `point`, the state before the last step, never lies behind a byte the reader has not been given yet."""

    def __init__(self, raw: BinaryIO, point: _Point | None = None, most: int = STEP, limit: int | None = None):
        self._raw, self._ask, self._most, self._limit = raw, STEP, most, limit
        self._d = point.state.copy() if point else zlib.decompressobj(31)
        self.at = point.at if point else 0              # compressed bytes inflated
        self.out = point.out if point else 0            # tar bytes produced
        self._block, self._used = b"", 0                # compressed bytes read from io, and how many are inflated
        self._buf = bytearray()                         # produced, not handed out yet
        self.point = point or _Point(0, 0, self._d.copy())
        raw.seek(self.at)

    def _step(self) -> bool:
        """Inflate the next STEP of compressed bytes into the buffer; False at the limit or the file's end."""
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


def _archive(io: IO, url: str, work: Callable[[BinaryIO], T]) -> T:
    """`work` on the archive opened by range; on the whole file, staged once, when the server has no Range or
    Content-Length (NeedsFetch, which a server that ignores Range raises at the first read)."""
    try:
        with io.open(url) as raw:
            return work(raw)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as raw:
            return work(raw)


def _split(name: str, key: re.Pattern) -> tuple[tuple[str, ...], str] | None:
    """A member name as (its patch key, its kind), or None where `key` does not match it. The key is what the
    groups of `key` matched (the whole match when it has no group); the kind is the name with each of those
    parts replaced by `*`, which is what tells the files of one patch apart."""
    found = key.search(name)
    if found is None:
        return None
    spans = [found.span(g) for g in range(1, (key.groups or 0) + 1) if found.group(g) is not None] or [found.span()]
    spans.sort()
    kind, at = [], 0
    for start, end in spans:
        if start < at:
            raise ValueError(f"params.key {key.pattern!r}: its groups overlap in {name!r}; a group may not lie "
                             "inside another")
        kind.append(name[at:start] + "*")
        at = end
    return tuple(name[s:e] for s, e in spans), "".join(kind) + name[at:]


def _scan(io: IO, url: str, key: re.Pattern | None, prefix: int | None) -> _Index:
    """One pass over the archive's first `prefix` compressed bytes (the whole archive when None): every regular
    member whose data ends within what those bytes inflate to, grouped by `key`."""
    def scan(raw: BinaryIO) -> _Index:
        size = raw.seek(0, 2)
        limit = size if prefix is None else min(prefix, size)
        gz = _Gunzip(raw, most=SCAN_READ, limit=limit)
        seen: list[tuple[tuple[str, ...], str, _File]] = []
        names: list[str] = []
        members, last_end = 0, 0        # the regular members met, and where the last one's data ends in the tar
        try:
            with tarfile.open(fileobj=gz, mode="r|", bufsize=STEP) as tar:
                while (info := tar.next()) is not None:
                    tar.members.clear()         # tarfile keeps every header it has read; this pass needs none
                    if not info.isreg():
                        continue
                    point = gz.point            # before the member's first bytes are asked for below
                    if point.out > info.offset_data:
                        raise RuntimeError(f"{info.name}: the stream was inflated past the member's start")
                    members, last_end = members + 1, info.offset_data + info.size
                    if len(names) < LISTED:
                        names.append(info.name)
                    parts = _split(info.name, key) if key is not None else None
                    if parts is None:
                        continue
                    first = tar.extractfile(info).read(26) if info.size >= 26 else b""
                    head = struct.unpack(">IIBB", first[16:26]) if first[:8] == PNG and len(first) == 26 else None
                    seen.append((parts[0], parts[1], _File(info.name, info.offset_data, info.size, point, head)))
        except tarfile.ReadError:
            if limit == size:       # the archive itself is cut short or is no tar
                raise
        # a member the prefix ends inside is not there: tarfile hands on its header all the same
        if last_end > gz.out:
            members -= 1
            if seen and seen[-1][2].offset + seen[-1][2].size > gz.out:
                seen.pop()
        patches: dict[tuple[str, ...], dict[str, _File]] = {}
        kinds: dict[str, int] = {}
        twice: dict[tuple[tuple[str, ...], str], str] = {}
        for k, kind, f in seen:
            kinds.setdefault(kind, 0)
            held = patches.setdefault(k, {})
            if kind in held:
                twice[(k, kind)] = f.name
                continue
            held[kind] = f
            kinds[kind] += 1
        return _Index(patches, kinds, twice, names, members, gz.at, size)

    return _archive(io, url, scan)


_SCANS: dict[tuple[str, str, int | None], tuple[IO, _Index]] = {}     # the job's passes: one per archive and key


def _index(io: IO, url: str, key: re.Pattern, prefix: int | None) -> _Index:
    """The pass over (url, key, prefix), made once per job: the arrays of a binding share it."""
    at = (url, key.pattern, prefix)
    held = _SCANS.get(at)
    if held is None or held[0] is not io:
        if len(_SCANS) >= 4:
            _SCANS.clear()
        held = _SCANS[at] = (io, _scan(io, url, key, prefix))
    return held[1]


def _natural(key: tuple[str, ...]) -> tuple:
    """Sorts keys with their digit runs compared as numbers (x=9984 before x=10240); the key itself breaks ties."""
    return (tuple(tuple((0, int(p), "") if p[0] in "0123456789" else (1, 0, p)
                        for p in re.split(r"([0-9]+)", part) if p) for part in key), key)


def _listed(items: list[str]) -> str:
    return ", ".join(items[:LISTED]) + (f", ... ({len(items) - LISTED} more)" if len(items) > LISTED else "")


def _where(index: _Index, url: str) -> str:
    if index.read >= index.size:
        return f"{url} ({index.members} files)"
    return (f"the first {index.read} of the {index.size} compressed bytes of {url} ({index.members} files lie "
            "whole within them)")


def _kinds(index: _Index) -> str:
    return _listed([f"{kind!r} ({n} files)" for kind, n in sorted(index.kinds.items())])


class _Patches:
    def __init__(self, io: IO, url: str, index: _Index, key: re.Pattern, files: list[str], require: list[str]):
        self._io, self._url = io, url
        need = list(dict.fromkeys(files + require))
        if not index.patches:
            raise ValueError(f"params.key {key.pattern!r} matches no file in {_where(index, url)}; its first "
                             f"files are: {_listed([repr(n) for n in index.names])}")
        offered = (f"params.key {key.pattern!r} finds {len(index.patches)} patches in {_where(index, url)}, "
                   f"with these kinds of file (the name with the key replaced by *): {_kinds(index)}")
        if not files:
            raise ValueError("params.files is needed: the kind of file this array presents, or a list of kinds "
                             f"to present as channels. {offered}")
        more = ("" if index.read >= index.size else ". Files further in are not seen: where the archive stores the "
                "files of a patch apart, the number of whole patches grows with params.prefix_bytes, and falls "
                "with every kind asked for")
        missing = [k for k in need if k not in index.kinds]
        if missing:
            raise ValueError(f"params.files and params.require name {_listed([repr(k) for k in missing])}, which "
                             f"no file there is. {offered}{more}")
        keys = sorted((k for k, held in index.patches.items() if all(n in held for n in need)), key=_natural)
        if not keys:
            raise ValueError(f"no patch has all of {_listed([repr(k) for k in need])} there. {offered}{more}")
        both = [(k, kind) for k in keys for kind in need if (k, kind) in index.twice]
        if both:
            k, kind = both[0]
            raise ValueError(f"{index.patches[k][kind].name!r} and {index.twice[(k, kind)]!r} are the same file of "
                             f"one patch ({len(both)} such); which of them a plane would hold is arbitrary")
        self._planes = [[index.patches[k][kind] for kind in files] for k in keys]
        heads: dict[tuple[int, int, int, int] | None, list[str]] = {}
        for row in self._planes:
            for f in row:
                heads.setdefault(f.head, []).append(f.name)
        if len(heads) > 1 or next(iter(heads)) is None or next(iter(heads))[2:] not in ((8, 0), (16, 0)):
            said = [(f"{h[1]}x{h[0]} (height x width) {h[2]}-bit {COLOUR.get(h[3], h[3])}" if h else "not a PNG file")
                    + f": {len(names)} files, e.g. {names[0]!r}" for h, names in heads.items()]
            raise ValueError("this snippet reads grey PNG files of 8 or 16 bits that all have one height and width, "
                             "as stored; a `key` that matches only the files of one size leaves the others out. "
                             f"The files of {files} are: {'; '.join(said)}")
        width, height, depth, _ = next(iter(heads))
        self.keys = [" ".join(k) for k in keys]        # plane k's patch key: equal lists mean the same patches
        self.files = list(files)
        self.dtype = np.dtype(np.uint8 if depth == 8 else np.uint16)
        self.axes = "zyx" if len(files) == 1 else "zcyx"
        self.shape = (len(keys),) + ((len(files),) if len(files) > 1 else ()) + (height, width)
        self.access = "plane"           # one member per plane (and channel): any region of it costs the member
        self.voxel_size_nm = None       # a PNG's resolution field describes print size
        self._held: OrderedDict[tuple[int, int], np.ndarray] = OrderedDict()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        def chosen(axis: str, n: int) -> tuple[list[int], bool]:
            sel = region.get(axis, slice(None))
            if isinstance(sel, slice):
                return list(range(n)[sel]), True
            return [range(n)[sel]], False       # IndexError when out of range, like numpy

        zs, keep_z = chosen("z", len(self._planes))
        cs, keep_c = chosen("c", len(self.files)) if "c" in self.axes else ([0], False)
        box = tuple(region.get(a, slice(None)) for a in "yx")
        out = np.empty((len(zs), len(cs)) + np.empty(self.shape[-2:], np.bool_)[box].shape, self.dtype)
        for i, z in enumerate(zs):
            for j, c in enumerate(cs):
                out[i, j] = self._plane(z, c)[box]
        if not keep_c:
            out = out[:, 0]
        return out if keep_z else out[0]

    def _plane(self, z: int, c: int) -> np.ndarray:
        """File c of patch z, decoded, as (Y, X); checked against what its header said at open."""
        if (z, c) in self._held:
            self._held.move_to_end((z, c))
            return self._held[(z, c)]
        f = self._planes[z][c]
        data = _archive(self._io, self._url, lambda raw: _Gunzip(raw, f.point).take(f.offset - f.point.out, f.size))
        a = np.asarray(imagecodecs.png_decode(data))
        if a.shape != self.shape[-2:] or a.dtype != self.dtype:
            raise ValueError(f"{f.name}: decoded to {a.dtype} {a.shape}, its header said {self.dtype} "
                             f"{self.shape[-2:]}")
        self._held[(z, c)] = a
        if len(self._held) > HELD:
            self._held.popitem(last=False)
        return a


def _strings(value: object, name: str) -> list[str]:
    """A param that is one kind or a list of kinds, as a list without repeats."""
    if value is None:
        return []
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, list) or not all(isinstance(v, str) and v for v in items):
        raise ValueError(f"params.{name} must be a kind of file or a list of kinds (strings), got {value!r}")
    if len(set(items)) != len(items):
        raise ValueError(f"params.{name} names a kind twice: {value!r}")
    return list(items)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"png-targz-keyed-prefix-krokicki-606 reads one archive, got {len(src.urls)} urls")
    url = src.urls[0]
    prefix, pattern = src.params.get("prefix_bytes"), src.params.get("key")
    if prefix is not None and (isinstance(prefix, bool) or not isinstance(prefix, int) or prefix < 1):
        raise ValueError(f"params.prefix_bytes must be a positive number of compressed bytes, got {prefix!r}")
    files, require = _strings(src.params.get("files"), "files"), _strings(src.params.get("require"), "require")
    if not isinstance(pattern, str) or not pattern:
        first = _scan(io, url, None, STEP)      # the names in the archive's first 1 MiB, to write a key from
        raise ValueError("params.key is needed: a regular expression, searched in each file's full name, whose "
                         "group (or groups) match what the files of one patch share, e.g. '^(.*), mode=' for "
                         "'<folder>/<slide> [x=1, y=2, w=256, h=256, mode=raw, channel=Cy3].png'. The first files "
                         f"of {url} are: {_listed([repr(n) for n in first.names])}")
    try:
        key = re.compile(pattern)
    except re.error as e:
        raise ValueError(f"params.key {pattern!r} is not a regular expression: {e}") from None
    return _Patches(io, url, _index(io, url, key, prefix), key, files, require)
