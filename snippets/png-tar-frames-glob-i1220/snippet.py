"""A time series kept as one PNG per frame in a plain, uncompressed tar: the members a glob over their names
matches are the frames of one array with a `t` axis, in the order of the frame number in each member's name.
Grey frames are `tyx`, frames with samples (RGB, alpha) `tcyx`.

The url is the tar's own. A tar has no index, so its headers are walked once by range reads, for all the arrays
of a job that name it, to learn where each member lies; a frame is then read from its own bytes inside the tar.
Shape and dtype come from the PNG headers (IHDR) of every chosen member, so opening decodes no pixels.
"""
import io as stdio
import re
import tarfile
import threading
import weakref
from fnmatch import fnmatchcase
from typing import Any, BinaryIO

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "png-tar-frames-glob-i1220"
PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 29               # the signature and IHDR up to the interlace byte: all that says a frame's shape and type
SAMPLES = {0: 1, 2: 3, 4: 2, 6: 4}     # IHDR colour type -> samples per pixel; 3 is a palette, not read
PACKED = {b"\x1f\x8b": "gzip", b"BZh": "bzip2", b"\xfd7zXZ\x00": "xz", b"\x28\xb5\x2f\xfd": "zstd",
          b"PK\x03\x04": "zip"}
BLOCK = 1 << 20         # io caches range reads in blocks of this size
AHEAD = 32 * BLOCK      # the most the header walk asks for at a time
GROUPS = 200            # folders an error lists one by one; more are listed by the folder above them
SHOWN = 12              # names or numbers quoted as examples in an error
DIGITS = re.compile(r"[0-9]+")
File = tuple[int, int, bytes]           # offset of a member's bytes in the tar, their number, their first HEAD bytes
Kind = tuple[int, int, int, int]        # width, height, bit depth, colour type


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

    def readinto(self, b: Any) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)

    def peek(self, start: int, n: int) -> bytes:
        """Bytes [start, start + n) where the window holds them all, else none: nothing is read for them."""
        if self._at <= start and start + n <= self._at + len(self._data):
            return self._data[start - self._at:start - self._at + n]
        return b""


def _files(base: BinaryIO, url: str) -> dict[str, File]:
    """The tar's regular files by name, a leading ./ dropped. The whole tar is walked, header by header; a name
    written twice is the later entry, as tar reads it. A member's first bytes are kept where the walk has them."""
    base.seek(0)
    head = base.read(8)
    for magic, what in PACKED.items():
        if head.startswith(magic):
            raise ValueError(f"{url} is a {what} file (header={head!r}), not a plain tar; {NAME} reads an "
                             "uncompressed tar only")
    walk = _Walk(base)
    files: dict[str, File] = {}
    try:
        with tarfile.open(fileobj=walk, mode="r:") as tar:
            for m in tar:
                if m.isreg() and not m.issparse():
                    files[m.name.removeprefix("./")] = (m.offset_data, m.size,
                                                        walk.peek(m.offset_data, min(HEAD, m.size)))
    except tarfile.TarError as e:
        raise ValueError(f"{url} is not read as a plain tar ({e}): header={head!r}") from None
    return files


_TABLES: "weakref.WeakKeyDictionary[Any, dict[str, dict[str, File]]]" = weakref.WeakKeyDictionary()


def _table(io: IO, url: str) -> tuple[BinaryIO, dict[str, File]]:
    """The tar, opened for one array, and its files. The headers are walked once for the arrays of a job that
    name the tar (one array per series of it); an `io` that cannot be a weak key has it walked for each array."""
    try:
        known = _TABLES.setdefault(io, {})
    except TypeError:
        known = {}
    base = None
    try:
        try:
            base = io.open(url)
            if url not in known:
                known[url] = _files(base, url)
        except NeedsFetch:      # a server without Range or Content-Length: the tar has to be staged whole
            base = open(io.fetch(url), "rb")
            if url not in known:
                known[url] = _files(base, url)
    except BaseException:
        if base is not None:
            base.close()
        raise
    return base, known[url]


def _quote(items: list, shown: int = SHOWN) -> str:
    return ", ".join(repr(i) for i in items[:shown]) + (f", ... ({len(items)} in all)" if len(items) > shown else "")


def _offers(names: list[str]) -> str:
    """What these files of the tar are, short enough for an error: grouped by folder and extension, each group as
    the glob that selects it, with its number of files. More than GROUPS folders are listed by the folder above
    them, with one of their globs."""
    groups: dict[str, int] = {}
    for name in names:
        folder, _, last = name.rpartition("/")
        dot = last.rfind(".")
        glob = (folder + "/" if folder else "") + ("*" + last[dot:] if dot > 0 else "*")
        groups[glob] = groups.get(glob, 0) + 1
    if not groups:
        return "no regular file"
    if len(groups) <= GROUPS:
        return (f"{len(names)} files, by folder and extension: "
                + ", ".join(f"{g!r} ({groups[g]})" for g in sorted(groups)))
    above: dict[str, list[str]] = {}
    for glob in groups:
        folder, _, last = glob.rpartition("/")
        parent = folder.rpartition("/")[0]
        above.setdefault((parent + "/" if parent else "") + ("*/" if folder else "") + last, []).append(glob)
    shown = sorted(above)[:GROUPS]
    more = f", ... ({len(above)} in all)" if len(above) > GROUPS else ""
    return (f"{len(names)} files in {len(groups)} folders, by the folder above: "
            + ", ".join(f"{a!r} ({len(above[a])} folders, {sum(groups[g] for g in above[a])} files, e.g. "
                        f"{min(above[a])!r})" for a in shown) + more
            + "; a params.members that takes all of one of these lists its folders one by one")


def _select(files: dict[str, File], pattern: object, url: str) -> list[str]:
    """The names of `files` that the glob params.members matches."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"params.members must be a glob over the member names of {url} that takes the frames of "
                         f"one series, got {pattern!r}; the tar holds {_offers(list(files))}")
    glob = pattern.removeprefix("./")
    names = [n for n in files if fnmatchcase(n, glob)]
    if not names:
        raise ValueError(f"params.members {pattern!r} matches no file of {url}; the tar holds {_offers(list(files))}")
    return names


def _ordered(names: list[str], frame: object, allow_gaps: object, pattern: str) -> list[tuple[int, str]]:
    """(frame number, name) of the chosen members in the order of the number: the first group of the regular
    expression params.frame searched in the name (its whole match when it has no group), or without it the last
    run of digits of the file name before its extension. Numbers are compared as numbers, so t2 precedes t10."""
    rx = None
    if frame is not None:
        if not isinstance(frame, str) or not frame:
            raise ValueError(f"params.frame must be a regular expression that finds the frame number in a member "
                             f"name, got {frame!r}")
        try:
            rx = re.compile(frame)
        except re.error as e:
            raise ValueError(f"params.frame {frame!r} is not a regular expression: {e}") from None
    rule = f"params.frame {frame!r}" if rx else "the last run of digits of the file name (no params.frame)"
    numbered: dict[int, list[str]] = {}
    without = []
    for n in names:
        if rx is None:
            last = n.rpartition("/")[2]
            runs = DIGITS.findall(last[:last.rfind(".")] if last.rfind(".") > 0 else last)
            text = runs[-1] if runs else None
        else:
            m = rx.search(n)
            text = None if m is None else m.group(1) if rx.groups else m.group(0)
        if text is None or not DIGITS.fullmatch(text):
            without.append(n)
        else:
            numbered.setdefault(int(text), []).append(n)
    if without:
        raise ValueError(f"{rule} gives no frame number for {len(without)} of the {len(names)} members "
                         f"params.members {pattern!r} takes: {_quote(sorted(without), 3)}; set params.frame to a "
                         "regular expression whose first group is the number, or narrow params.members")
    twice = sorted(k for k, v in numbered.items() if len(v) > 1)
    if twice:
        raise ValueError(f"{rule} gives several members the same frame number ({len(twice)} of {len(numbered)} "
                         f"numbers), e.g. {twice[0]} to {_quote(sorted(numbered[twice[0]]), 3)}: params.members "
                         f"{pattern!r} takes more than one series, or the number found is not the frame's. One "
                         f"array is one series; it takes {_offers(names)}")
    numbers = sorted(numbered)
    missing = sorted(set(range(numbers[0], numbers[-1] + 1)) - set(numbers))
    if missing and allow_gaps is not True:
        raise ValueError(f"the {len(numbers)} members params.members {pattern!r} takes have the frame numbers "
                         f"{numbers[0]}..{numbers[-1]} by {rule}, without {len(missing)}: {_quote(missing)}. Frame "
                         "i of the array would not be time point i; params.allow_gaps true presents the frames "
                         "there are, in order, when the record says the series has those gaps")
    return [(k, numbered[k][0]) for k in numbers]


def _kind(head: bytes, where: str) -> Kind:
    """Width, height, bit depth and colour type from a PNG's first bytes, refusing what cannot be a frame here."""
    if head[:8] != PNG or len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{where}: not a PNG file: header={head[:16]!r}; {NAME} reads PNG frames only")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    depth, colour = head[24], head[25]
    if colour == 3:
        raise ValueError(f"{where}: a palette PNG; the decoder would replace the stored indices by the palette's "
                         f"colours, so {NAME} does not read it")
    if colour not in SAMPLES or depth not in (8, 16):
        raise ValueError(f"{where}: a PNG of bit depth {depth} and colour type {colour}; {NAME} reads 8 and 16 bit "
                         "grey, grey+alpha, RGB and RGBA (the decoder would rescale a lower bit depth to 0..255)")
    return width, height, depth, colour


def _say(kind: Kind) -> str:
    width, height, depth, colour = kind
    return f"{height}x{width} (y by x), {depth} bit, {SAMPLES[colour]} sample(s)"


class _Series:
    def __init__(self, base: BinaryIO, url: str, frames: list[tuple[int, str]], files: dict[str, File]):
        self._base, self._url, self._lock = base, url, threading.Lock()
        self._members = [(name, *files[name][:2]) for _, name in frames]
        kinds: dict[Kind, list[str]] = {}
        for name, offset, size in self._members:
            head = files[name][2] or self._bytes(name, offset, min(HEAD, size))
            kinds.setdefault(_kind(head, f"{url}: member {name!r}"), []).append(name)
        if len(kinds) > 1:
            raise ValueError(f"{url}: the {len(frames)} frames differ in size or type, so they are not one array: "
                             + "; ".join(f"{len(v)} of {_say(k)}, e.g. {v[0]!r}" for k, v in kinds.items()))
        (width, height, depth, colour), = kinds
        samples = SAMPLES[colour]
        self._frame_shape = (height, width) if samples == 1 else (samples, height, width)
        self.axes = "tyx" if samples == 1 else "tcyx"   # always a series, also of one frame
        self.shape = (len(frames),) + self._frame_shape
        self.dtype = np.dtype(np.uint8 if depth == 8 else np.uint16)
        self.access = "plane"           # one member per frame, and a PNG cannot be decoded in part
        self.voxel_size_nm = None       # a PNG's pHYs is a print size
        self._last: tuple[int, np.ndarray] | None = None    # the last frame decoded: its c planes are read in turn

    def __del__(self) -> None:          # the harness never closes arrays
        base = getattr(self, "_base", None)
        if base is not None:
            base.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in self.axes[1:])
        t = region.get("t", slice(None))
        if not isinstance(t, slice):    # what the harness asks for: one frame a read
            return np.array(self._frame(range(len(self._members))[t])[idx])    # IndexError outside, like numpy
        frames = [self._frame(k)[idx] for k in range(len(self._members))[t]]
        if not frames:
            return np.empty((0,) + np.empty(self._frame_shape, self.dtype)[idx].shape, self.dtype)
        return np.stack(frames)

    def _bytes(self, name: str, offset: int, size: int) -> bytes:
        with self._lock:
            self._base.seek(offset)
            data = self._base.read(size)
        if len(data) != size:
            raise OSError(f"{self._url}: member {name!r}, {size} bytes at {offset}, read back as {len(data)} bytes")
        return data

    def _frame(self, k: int) -> np.ndarray:
        """Frame k as (Y, X) or (C, Y, X), decoded whole and checked against what its header said."""
        last = self._last
        if last is not None and last[0] == k:
            return last[1]
        name, offset, size = self._members[k]
        a = np.asarray(imagecodecs.png_decode(self._bytes(name, offset, size)))
        if a.ndim == 3:
            a = np.ascontiguousarray(np.moveaxis(a, 2, 0))
        if a.shape != self._frame_shape or a.dtype != self.dtype:
            raise ValueError(f"{self._url}: member {name!r} decoded to {a.dtype} {a.shape}, its header said "
                             f"{self.dtype} {self._frame_shape}")
        self._last = (k, a)
        return a


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the frames of one series from one tar, got {len(src.urls)} urls")
    url = src.urls[0]
    if "::" in url:
        raise ValueError(f"{url}: give the tar's plain url; its members are chosen by params.members, not by ::")
    params = src.params
    base, files = _table(io, url)
    try:
        names = _select(files, params.get("members"), url)
        frames = _ordered(names, params.get("frame"), params.get("allow_gaps"), params["members"])
        return _Series(base, url, frames, files)
    except BaseException:
        base.close()
        raise
