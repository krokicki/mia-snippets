"""One image per member (PNG or JPEG, told apart by the member's first bytes) of a plain, uncompressed tar, the
members chosen by a glob over their names and stacked along z. A colour member's samples are a `c` axis (`zcyx`);
a grey member is one plane (`zyx`) of its stored values, e.g. the ids of a mask.

The url is the tar's own. A tar has no index, so `open_array` walks its headers once by range reads to learn
where each member lies; a plane is then read from its own bytes inside the tar. The planes are ordered by member
name, or by a `key` taken from the name so that two arrays of one tar pair (`<id>_ccrop.jpg` with
`<id>_ccrop_mask.png`); `pair_members`/`pair_key` have a label check at open that its keys are those of its raw.
"""
import io as stdio
import re
import tarfile
from fnmatch import fnmatchcase
from typing import BinaryIO

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "image-tar-glob-krokicki-135"
PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
PACKED = {b"\x1f\x8b": "gzip", b"BZh": "bzip2", b"\xfd7zXZ\x00": "xz", b"\x28\xb5\x2f\xfd": "zstd",
          b"PK\x03\x04": "zip"}
PALETTE = 3             # IHDR colour type of an indexed-colour PNG
BLOCK = 1 << 20         # io caches range reads in blocks of this size
AHEAD = 32 * BLOCK      # the most the header walk asks for at a time
SHOWN = 40              # groups or names quoted in an error that lists what the tar offers
Key = tuple[str, ...]


class _Walk(stdio.RawIOBase):
    """The tar as the header walk reads it: 512 bytes at each member's start. One 512-byte read through `io`
    would load a whole cached block, so the walk keeps a window of its own. A header that lies less than a block
    behind the window means small members (the tar is mostly headers and the bytes between them), and the window
    doubles up to AHEAD, which `io` asks for in several requests at once; a header further on means a long member,
    which is stepped over with one block read at the header."""

    def __init__(self, base: BinaryIO):
        self._base, self._length, self._pos = base, base.seek(0, 2), 0
        self._at, self._data, self._blocks = 0, b"", 1

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self._length)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        end = self._length if n is None or n < 0 else min(self._length, self._pos + n)
        if end <= self._pos:
            return b""
        behind = self._at + len(self._data)
        if not self._at <= self._pos or end > behind:
            near = bool(self._data) and behind <= self._pos < behind + BLOCK
            self._blocks = min(2 * self._blocks, AHEAD // BLOCK) if near else 1
            stop = min(self._length, max(end, (self._pos // BLOCK + self._blocks) * BLOCK))
            self._base.seek(self._pos)
            data = self._base.read(stop - self._pos)
            if len(data) != stop - self._pos:
                raise OSError(f"bytes {self._pos}..{stop} of the tar read back as {len(data)} bytes")
            self._at, self._data = self._pos, data
        data = self._data[self._pos - self._at:end - self._at]
        self._pos = end
        return data

    def readall(self) -> bytes:
        return self.read()

    def readinto(self, b) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)


def _files(base: BinaryIO, url: str) -> dict[str, tuple[int, int]]:
    """The tar's regular files by name, a leading ./ dropped: (offset of the member's bytes, their number). The
    whole tar is walked, header by header; a name written twice is the later entry, as tar reads it."""
    base.seek(0)
    head = base.read(8)
    for magic, what in PACKED.items():
        if head.startswith(magic):
            raise ValueError(f"{url} is a {what} file (header={head!r}), not a plain tar; {NAME} reads an "
                             "uncompressed tar only")
    try:
        with tarfile.open(fileobj=_Walk(base), mode="r:") as tar:
            return {m.name.removeprefix("./"): (m.offset_data, m.size)
                    for m in tar if m.isreg() and not m.issparse()}
    except tarfile.TarError as e:
        raise ValueError(f"{url} is not read as a plain tar ({e}): header={head!r}") from None


def _quote(names: list[str]) -> str:
    return ", ".join(repr(n) for n in names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


def _offers(files: dict[str, tuple[int, int]]) -> str:
    """What the tar holds, short enough for an error: its files grouped by folder and extension, each group as the
    glob that selects it, with its number of files and one of their names."""
    groups: dict[str, list[str]] = {}
    for name in files:
        folder, _, last = name.rpartition("/")
        dot = last.rfind(".")
        glob = (folder + "/" if folder else "") + ("*" + last[dot:] if dot > 0 else "*")
        groups.setdefault(glob, []).append(name)
    if not groups:
        return "the tar holds no regular file"
    shown = sorted(groups, key=lambda g: (-len(groups[g]), g))[:SHOWN]
    more = f", ... ({len(groups)} groups in all)" if len(groups) > SHOWN else ""
    return (f"the tar's {len(files)} files, by folder and extension: "
            + ", ".join(f"{g!r} ({len(groups[g])}, e.g. {min(groups[g])!r})" for g in shown) + more)


def _select(files: dict[str, tuple[int, int]], pattern: object, what: str, url: str) -> list[str]:
    """The names of `files` that the glob `pattern` (params.<what>) matches."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"params.{what} must be a glob over the member names of {url}, got {pattern!r}; "
                         f"{_offers(files)}")
    glob = pattern.removeprefix("./")
    names = [n for n in files if fnmatchcase(n, glob)]
    if not names:
        raise ValueError(f"params.{what} {pattern!r} matches no file of {url}; {_offers(files)}")
    return names


def _keyed(names: list[str], key: object, what: str, glob_param: str) -> dict[Key, str]:
    """The names by the key that orders them: the groups of the regular expression `key` (params.<what>) searched
    in the name (the whole match when it has no group), or the name itself without one."""
    if key is None:
        return {(n,): n for n in names}
    if not isinstance(key, str) or not key:
        raise ValueError(f"params.{what} must be a regular expression searched in each member name, got {key!r}")
    try:
        rx = re.compile(key)
    except re.error as e:
        raise ValueError(f"params.{what} {key!r} is not a regular expression: {e}") from None
    out: dict[Key, str] = {}
    unmatched = []
    for n in names:
        m = rx.search(n)
        if m is None:
            unmatched.append(n)
            continue
        k = tuple(g or "" for g in m.groups()) or (m.group(0),)
        if k in out:
            raise ValueError(f"params.{what} {key!r} gives {out[k]!r} and {n!r} the same key {k}; a key must "
                             "name one member")
        out[k] = n
    if unmatched:
        raise ValueError(f"params.{what} {key!r} does not match {len(unmatched)} of the {len(names)} members "
                         f"params.{glob_param} selects: {_quote(sorted(unmatched))}")
    return out


def _decode(data: bytes, where: str) -> np.ndarray:
    """The member's one image as (Y, X) or (Y, X, S), by its first bytes (its name is not trusted)."""
    if data[:8] == PNG:
        # IHDR follows the signature: byte 24 is the bit depth, byte 25 the colour type
        if len(data) < 26:
            raise ValueError(f"{where}: a PNG of {len(data)} bytes, without a header")
        if data[25] == PALETTE:
            raise ValueError(f"{where}: a palette PNG; the decoder would replace the stored indices by the "
                             f"palette's colours, so {NAME} does not read it")
        if data[24] < 8:
            raise ValueError(f"{where}: a {data[24]}-bit grey PNG; the decoder would rescale its samples to "
                             f"0..255, so {NAME} does not read it")
        a = imagecodecs.png_decode(data)
    elif data[:3] == JPEG:
        a = imagecodecs.jpeg_decode(data)
    else:
        raise ValueError(f"{where}: not a PNG or JPEG file: header={data[:8]!r}")
    a = np.asarray(a)
    if a.ndim not in (2, 3):
        raise ValueError(f"{where}: decoded to shape {a.shape}, not (Y, X) or (Y, X, S)")
    return a


class _Stack:
    def __init__(self, base: BinaryIO, url: str, members: list[tuple[str, int, int]]):
        self._base, self._url, self._members = base, url, members
        self._last: tuple[int, np.ndarray] | None = None    # the last member decoded: c planes are read one by one
        first = self._load(0)                               # (Y, X) or (C, Y, X); every member must match
        self._plane_shape, self.dtype = first.shape, np.dtype(first.dtype)
        self.axes = ("z" if len(members) > 1 else "") + ("cyx" if first.ndim == 3 else "yx")
        self.shape = ((len(members),) if len(members) > 1 else ()) + first.shape
        self.access = "plane"           # one member per z plane: any region of it costs the whole member
        self.voxel_size_nm = None       # PNG and JPEG resolution fields describe print size
        self._last = (0, first)

    def __del__(self):          # the harness never closes arrays
        self._base.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in self.axes if k != "z")
        if "z" not in self.axes:
            return self._plane(0)[idx]
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._members))[sel])[idx]    # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._members))[sel]]
        if not planes:
            return np.empty((0,) + np.empty(self._plane_shape, self.dtype)[idx].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Member k as (Y, X) or (C, Y, X), checked against member 0."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        a = self._load(k)
        if a.shape != self._plane_shape or a.dtype != self.dtype:
            raise ValueError(f"{self._url}: member {self._members[k][0]!r} is {a.dtype} {a.shape}, the first "
                             f"member {self._members[0][0]!r} is {self.dtype} {self._plane_shape}; all members of "
                             "one array must agree")
        self._last = (k, a)
        return a

    def _load(self, k: int) -> np.ndarray:
        name, offset, size = self._members[k]
        self._base.seek(offset)
        data = self._base.read(size)
        if len(data) != size:
            raise OSError(f"{self._url}: member {name!r}, {size} bytes at {offset}, read back as {len(data)} bytes")
        a = _decode(data, f"{self._url}: member {name!r}")
        return a if a.ndim == 2 else np.ascontiguousarray(np.moveaxis(a, 2, 0))


def _members(base: BinaryIO, url: str, params: dict) -> list[tuple[str, int, int]]:
    """(name, offset, size) of the members that params.members selects, in the array's z order."""
    files = _files(base, url)
    mine = _keyed(_select(files, params.get("members"), "members", url), params.get("key"), "key", "members")
    if params.get("pair_members") is None:
        if params.get("pair_key") is not None:
            raise ValueError("params.pair_key is set without params.pair_members, the glob it is searched in")
    else:
        other = _keyed(_select(files, params["pair_members"], "pair_members", url), params.get("pair_key"),
                       "pair_key", "pair_members")
        only_mine, only_other = sorted(set(mine) - set(other)), sorted(set(other) - set(mine))
        if only_mine or only_other:
            raise ValueError(
                f"{url}: params.members {params['members']!r} with key {params.get('key')!r} and "
                f"params.pair_members {params['pair_members']!r} with pair_key {params.get('pair_key')!r} do not "
                f"give the same keys, so the two arrays do not pair plane by plane: {len(mine)} and {len(other)} "
                f"members; keys only under members: {_quote([mine[k] for k in only_mine]) or 'none'}; only under "
                f"pair_members: {_quote([other[k] for k in only_other]) or 'none'}")
    return [(mine[k], *files[mine[k]]) for k in sorted(mine)]


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the members of one tar, got {len(src.urls)} urls")
    url = src.urls[0]
    try:
        base = io.open(url)
        members = _members(base, url, src.params)
    except NeedsFetch:      # a server without Range or Content-Length: the tar has to be staged whole
        base = open(io.fetch(url), "rb")
        members = _members(base, url, src.params)
    return _Stack(base, url, members)
