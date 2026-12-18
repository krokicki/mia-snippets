"""The MRC members of a gzip-compressed tar archive that a glob over their names matches, as one array: the
volumes one after the other along z in the order of their names (numbers in a name ordered as numbers). With
`classes` the array is the label of that stack instead: every voxel of a volume holds the id of the class its
member's file name states.

It is for an archive of many small volumes, one per file, such as the subvolumes cut around the particles of a
tomogram with the particle's class in the file name (round01_t08_6x9q_000.mrc = class 6x9q).

A tar.gz has no index: the members are found, and a member is reached, by inflating the archive from its first
byte. The compressed bytes come through `io.open` (range requests, cached in blocks, counted against the job's
cap). The inflated stream is never held: it is produced a few MiB at a time and dropped, and the inflate state is
saved every SPAN of inflated bytes, so a volume is read again from the saved state before it and not from the
archive's start. The arrays of one job share the archive: it is inflated once, by the first."""
import bisect
import re
import struct
import tarfile
import zlib
from collections import OrderedDict
from fnmatch import fnmatchcase
from typing import Any, Callable, Iterator, NamedTuple

import numpy as np

from mia_harness.api import IO, Array, BudgetExceeded, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "mrc-targz-glob-i862"
BLOCK = 1 << 20     # io's cache block: a read behind what was already read asks for one of them
READ = 32 << 20     # compressed bytes asked of io at a time once a scan is under way: four of its requests at once
FEED = 1 << 16      # compressed bytes handed to zlib at a time
PIECE = 4 << 20     # inflated bytes produced at a time, at most: what bounds the memory of a scan
SPAN = 8 << 20      # inflated bytes between two saved inflate states (a state is some 50 kB)
WHOLE = 16 << 20    # a member whose voxels take no more is decoded whole and kept; a longer one is read by planes
KEPT = 64 << 20     # bytes of decoded members kept, the last used first
HEADER = 1024       # bytes of an MRC header
SHOWN = 12          # folders of an archive, and kinds of member, an error lists
NAMES = 300         # class names an error lists
CUT = 60            # characters of a name the archive states that an error quotes
GLOB_CHARS = "*?["
SUFFIXES = (".mrc", ".rec", ".map")
MODES = {0: "i1", 1: "i2", 2: "f4", 6: "u2", 12: "f2"}     # MRC mode -> numpy type code
KNOWN_MODES = {0, 1, 2, 3, 4, 6, 12, 16, 101}
CLASS_REGEX = r"_([^_]+)_[0-9]+\.[^.]+$"    # <anything>_<class>_<number>.<suffix>


class _Mrc(NamedTuple):
    """What a member's MRC header says; no voxel is read for it."""
    shape: tuple[int, int, int]             # sections, rows, columns: z, y, x
    stored: str                             # the dtype as stored, byte order included (numpy's dtype.str)
    offset: int                             # where the voxels start in the member
    voxel: tuple[float, float, float] | None    # nm along z, y, x; None when the header's cell is unset
    why: str                                # why the member is not read; "" for one that is

    def kind(self) -> str:
        if self.why:
            return f"not read: {self.why}"
        voxel = "no voxel size" if self.voxel is None else "voxel size z, y, x %g, %g, %g nm" % self.voxel
        return f"zyx {list(self.shape)} {np.dtype(self.stored).name}, {voxel}"


class _File(NamedTuple):
    """A regular file of the archive."""
    name: str           # without a leading ./
    start: int          # offset of its data in the tar (the inflated stream)
    size: int
    mrc: _Mrc | None    # None for a file that is no MRC


def _mrc(head: bytes, size: int) -> _Mrc | None:
    """The MRC header in the first bytes of a file of `size` bytes, or None when they are not one."""
    if len(head) < HEADER:
        return None
    stamped = head[208:212] == b"MAP "
    for order in ("><" if head[212:213] == b"\x11" else "<>"):
        nx, ny, nz, mode = struct.unpack(order + "4i", head[:16])
        if min(nx, ny, nz) > 0 and max(nx, ny, nz) <= 1 << 24 and mode in KNOWN_MODES:
            break
    else:
        return None
    ext = struct.unpack(order + "i", head[92:96])[0]
    shape = (nz, ny, nx)
    if mode not in MODES:
        return _Mrc(shape, "", 0, None, f"MRC mode {mode}; modes {sorted(MODES)} are read") if stamped else None
    stored = np.dtype(MODES[mode]).newbyteorder(order)
    if mode == 0 and head[152:156] == b"IMOD" and not struct.unpack(order + "i", head[156:160])[0] & 1:
        stored = np.dtype("u1")         # IMOD's stamp without its flag for signed bytes: mode 0 is 0..255
    need = HEADER + ext + nx * ny * nz * stored.itemsize
    if not stamped and need != size:    # without the MAP stamp only a file exactly as long as its header says
        return None
    if ext < 0 or need > size:
        return _Mrc(shape, "", 0, None, f"its {size} bytes are fewer than the header's {list(shape)} voxels of "
                                        f"mode {mode} behind {ext} bytes of extended header")
    crs = struct.unpack(order + "3i", head[64:76])
    if crs != (1, 2, 3):
        return _Mrc(shape, "", 0, None, f"axis order mapc, mapr, maps = {crs}; only 1, 2, 3 (columns x, rows y, "
                                        "sections z) is read")
    grid, cell = struct.unpack(order + "3i", head[28:40]), struct.unpack(order + "3f", head[40:52])
    steps = [c / (m if m > 0 else n) / 10 for c, m, n in zip(cell, grid, (nx, ny, nz))]     # x, y, z; A -> nm
    voxel = (steps[2], steps[1], steps[0]) if all(np.isfinite(s) and s > 0 for s in steps) else None
    return _Mrc(shape, stored.str, HEADER + ext, voxel, "")


class _Gunzip:
    """The inflated bytes of a gzip file (one stream or several, one after the other) as a seekable read-only
    file, over a seekable file `raw` of the compressed bytes. Nothing inflated is kept: a read behind the position
    starts again from the nearest inflate state saved before it (`zlib`'s `copy`), one per SPAN of inflated bytes.
    Its length is known only once the stream was inflated to its end. A `raw` that turns out not to be readable by
    range (NeedsFetch at a read) is replaced by `staged()`, the same bytes."""

    def __init__(self, raw: Any, staged: Callable[[], Any], what: str):
        self._raw, self._staged, self._what = raw, staged, what
        self._z: Any = zlib.decompressobj(31)
        self._chunk, self._base, self._i = memoryview(b""), 0, 0   # compressed bytes held, their offset, the next
        self._far, self._step = 0, BLOCK    # how far the compressed file was read; the next read beyond it
        self._out = 0                       # inflated offset the decompressor stands at
        self._pos = 0                       # the file position
        self._size: int | None = None
        self._offsets = [0]                 # inflated offsets of the saved states, sorted
        self._states: list[tuple[int, Any]] = [(0, zlib.decompressobj(31))]   # compressed offset, decompressor

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self._end() if whence == 2 else 0)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        self._goto(self._pos)
        parts: list[bytes] = []
        left = n if n is not None and n >= 0 else -1
        while left:
            piece = self._inflate(PIECE if left < 0 else min(left, PIECE))
            if not piece:
                break
            parts.append(piece)
            left -= len(piece) if left > 0 else 0
        data = b"".join(parts)
        self._pos += len(data)
        return data

    def fetched(self) -> int:
        """How far the compressed file was read."""
        return self._far

    def _end(self) -> int:
        while self._size is None:
            self._goto(self._out + (1 << 40))
        return self._size

    def _goto(self, pos: int) -> None:
        """Bring the decompressor to the inflated offset `pos`, or to the stream's end when that is before it:
        from where it stands when a saved state is not nearer, inflating and dropping what lies between."""
        k = bisect.bisect_right(self._offsets, pos) - 1
        if not self._offsets[k] <= self._out <= pos:
            cut, z = self._states[k]
            self._z, self._out = z.copy(), self._offsets[k]
            self._chunk, self._base, self._i = memoryview(b""), cut, 0
        while self._out < pos and self._inflate(min(pos - self._out, PIECE)):
            pass

    def _inflate(self, n: int) -> bytes:
        """The next inflated bytes, `n` at most; none at the stream's end."""
        while self._size is None or self._out < self._size:
            try:
                if self._z.eof and not self._another():
                    self._size = self._out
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
                self._out += len(out)
                if self._out - self._offsets[-1] >= SPAN:
                    self._offsets.append(self._out)
                    self._states.append((self._base + self._i, self._z.copy()))
                return out
            if not piece:
                raise ValueError(f"{self._what} ends at its byte {self._base + self._i}, inside its gzip stream: "
                                 "the file is cut short")
        return b""

    def _load(self) -> None:
        """The next compressed bytes. Beyond what was read before, a read grows from one block to READ, so that
        an array at the archive's start costs a block and a long scan is several requests at once; behind it,
        one block of io's cache. Reads end on io's block boundaries."""
        self._base += len(self._chunk)
        n = BLOCK
        if self._base >= self._far:
            n, self._step = self._step, min(2 * self._step, READ)
        n -= self._base % BLOCK
        try:
            self._raw.seek(self._base)
            data = self._raw.read(n)
        except NeedsFetch:      # a server that ignores Range says so at the first read, not when the file is opened
            self._raw = self._staged()
            self._raw.seek(self._base)
            data = self._raw.read(n)
        self._chunk, self._i = memoryview(data or b""), 0
        self._far = max(self._far, self._base + len(self._chunk))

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


class _Archive:
    """The regular files of one tar.gz, in archive order, known as far as the archive was inflated: `walk` gives
    those already seen and inflates on only when it is asked for more. The MRC header of each is read as the scan
    passes it. The arrays of one job share it."""

    def __init__(self, io: IO, url: str):
        def staged() -> Any:    # a server without Range or Content-Length: the archive has to be staged whole
            return open(io.fetch(url), "rb")

        try:
            raw = io.open(url)
        except NeedsFetch:
            raw = staged()
        self.url = url
        self.gz = _Gunzip(raw, staged, url)
        self._tar: tarfile.TarFile | None = None
        self._files: list[_File] = []
        self._mrcs: dict[_Mrc, _Mrc] = {}       # one object per distinct header
        self.complete = False
        self._kept: OrderedDict[int, np.ndarray] = OrderedDict()    # decoded members by their start
        self._plane: tuple[int, int, np.ndarray] | None = None      # the last plane of a member read by planes

    def walk(self) -> Iterator[_File]:
        k = 0
        while True:
            while k < len(self._files):
                yield self._files[k]
                k += 1
            if self.complete:
                return
            try:
                if self._tar is None:
                    self._tar = tarfile.TarFile(fileobj=self.gz, mode="r")
                info = self._tar.next()
                self._tar.members = []      # tarfile keeps every header it read; the scan needs none of them
            except tarfile.TarError as e:
                raise ValueError(f"{self.url} is not a tar archive under its gzip coding: {e}") from None
            if info is None:
                self.complete = True
            elif info.isfile() and not info.issparse():
                self.gz.seek(info.offset_data)
                mrc = _mrc(self.gz.read(min(HEADER, info.size)), info.size)
                name = info.name[2:] if info.name.startswith("./") else info.name
                self._files.append(_File(name, info.offset_data, info.size,
                                         None if mrc is None else self._mrcs.setdefault(mrc, mrc)))

    def seen(self) -> str:
        """What the archive holds as far as it was read, for an error: its files by folder, with the first and
        last name of each."""
        names = [f.name for f in self._files]
        mrcs = [n for n in names if n.lower().endswith(SUFFIXES)]
        other = [n for n in names if not n.lower().endswith(SUFFIXES)]
        where = "the archive holds" if self.complete else (
            f"the first {self.gz.fetched()} bytes of the archive, as far as it was read, hold")
        return (f"{where} {len(names)} files, {len(mrcs)} of them named {', '.join(SUFFIXES)}: "
                f"{_folders(mrcs) if mrcs else 'none'}" + (f"; the others: {_folders(other)}" if other else ""))

    def volume(self, file: _File) -> np.ndarray:
        """A member of no more than WHOLE bytes of voxels, decoded whole in the stored byte order; the last ones
        used are kept, KEPT bytes of them."""
        if file.start in self._kept:
            self._kept.move_to_end(file.start)
            return self._kept[file.start]
        mrc = file.mrc
        assert mrc is not None
        stored = np.dtype(mrc.stored)
        a = np.frombuffer(self._bytes(file, mrc.offset, int(np.prod(mrc.shape)) * stored.itemsize), stored)
        a = a.reshape(mrc.shape)
        self._kept[file.start] = a
        while len(self._kept) > 1 and sum(v.nbytes for v in self._kept.values()) > KEPT:
            self._kept.popitem(last=False)
        return a

    def plane(self, file: _File, z: int) -> np.ndarray:
        """Section z of a member: of the member decoded whole when it is small, else that section's bytes alone,
        the last one kept."""
        mrc = file.mrc
        assert mrc is not None
        stored = np.dtype(mrc.stored)
        one = mrc.shape[1] * mrc.shape[2] * stored.itemsize
        if one * mrc.shape[0] <= WHOLE:
            return self.volume(file)[z]
        if self._plane is None or self._plane[:2] != (file.start, z):
            a = np.frombuffer(self._bytes(file, mrc.offset + z * one, one), stored).reshape(mrc.shape[1:])
            self._plane = (file.start, z, a)
        return self._plane[2]

    def _bytes(self, file: _File, offset: int, n: int) -> bytes:
        self.gz.seek(file.start + offset)
        data = self.gz.read(n)
        if len(data) != n:
            raise ValueError(f"{self.url} ends inside member {_quote(file.name)}: the archive is cut short")
        return data


_ARCHIVES: dict[tuple[int, str], tuple[IO, _Archive]] = {}   # by io and url; the io is held so its id stays its own


def _archive(io: IO, url: str) -> _Archive:
    if (id(io), url) not in _ARCHIVES:
        _ARCHIVES[id(io), url] = io, _Archive(io, url)
    return _ARCHIVES[id(io), url][1]


def _natural(name: str) -> tuple[list[Any], str]:
    """The key names are ordered by: runs of digits compare as numbers, so x_9 lies before x_10. Text and numbers
    alternate in the list, so a text is only ever compared with a text."""
    parts = re.split(r"([0-9]{1,18})", name)
    return [int(p) if i % 2 else p for i, p in enumerate(parts)], name


def _quote(text: Any) -> str:
    """A string the archive states, for an error: cut, and with what does not print escaped."""
    text = str(text)
    return repr(text[:CUT] + ("..." if len(text) > CUT else ""))


def _folders(names: list[str]) -> str:
    """The names by folder: each folder with its number of names and its first and last, the first SHOWN."""
    by: dict[str, list[str]] = {}
    for n in sorted(names, key=_natural):
        by.setdefault(n.rpartition("/")[0], []).append(n.rpartition("/")[2])
    parts = [f"{_quote(folder + '/') + ' ' if folder else ''}{{{_quote(files[0])}"
             f"{' ... ' + _quote(files[-1]) if len(files) > 1 else ''}}} ({len(files)})"
             for folder, files in list(by.items())[:SHOWN]]
    return "; ".join(parts) + (f"; and {len(by) - SHOWN} more folders" if len(by) > SHOWN else "")


class _Stack:
    """The volumes of `files`, one after the other along z in the order given: plane z is section z % nz of member
    z // nz. With `ids`, one per member, the label of that stack: every voxel of a member holds its id."""

    def __init__(self, archive: _Archive, files: list[_File], ids: np.ndarray | None):
        first = files[0].mrc
        assert first is not None
        self._archive, self._files, self._ids = archive, files, ids
        self._nz, self._plane_shape = first.shape[0], first.shape[1:]
        self.axes = "zyx"
        self.shape = (len(files) * self._nz,) + self._plane_shape
        self.dtype = ids.dtype if ids is not None else np.dtype(first.stored).newbyteorder("=")
        self.voxel_size_nm = dict(zip("zyx", first.voxel)) if first.voxel is not None else None
        self.access = "plane"       # a box costs the inflation up to its member, and its plane at least

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        if self._ids is not None:
            return self._classes(z, y, x)
        planes = range(self.shape[0])[z]            # IndexError when out of range, like numpy
        if not isinstance(z, slice):
            return np.array(self._plane(planes)[y, x], dtype=self.dtype)
        if not planes:
            return np.empty((0,) + self._inner(y, x), self.dtype)
        return np.stack([self._plane(k)[y, x] for k in planes]).astype(self.dtype, copy=False)

    def _plane(self, z: int) -> np.ndarray:
        return self._archive.plane(self._files[z // self._nz], z % self._nz)

    def _inner(self, y: int | slice, x: int | slice) -> tuple[int, ...]:
        """The shape region (y, x) of a plane has; IndexError when it is out of range. No plane is made for it."""
        return np.broadcast_to(np.zeros((), self.dtype), self._plane_shape)[y, x].shape

    def _classes(self, z: int | slice, y: int | slice, x: int | slice) -> np.ndarray:
        assert self._ids is not None
        planes = range(self.shape[0])[z]            # IndexError when out of range, like numpy
        if isinstance(z, slice):
            ids = self._ids[np.arange(planes.start, planes.stop, planes.step) // self._nz]
        else:
            ids = self._ids[planes // self._nz]
        inner = self._inner(y, x)
        out = np.empty(np.shape(ids) + inner, self.dtype)
        out[...] = np.reshape(ids, np.shape(ids) + (1,) * len(inner))
        return out


def _params(src: Source) -> tuple[str | None, bool, list[str] | None, re.Pattern[str]]:
    members, stop = src.params.get("members"), src.params.get("stop")
    classes, regex = src.params.get("classes"), src.params.get("class_regex")
    if members is not None and not (isinstance(members, str) and members):
        raise ValueError(f"params.members must be a member name or a glob over member names, got {members!r}")
    if stop is not None and stop != "folder":
        raise ValueError(f"params.stop has one value, 'folder', got {stop!r}")
    if stop is not None and (members is None or not _folder(members)):
        raise ValueError(f"params.stop 'folder' needs params.members to name a folder before its first wildcard, "
                         f"e.g. 'data/set_1/*.mrc' for the folder 'data/set_1/'; got params.members {members!r}")
    if classes is not None and not (isinstance(classes, list) and all(isinstance(c, str) and c for c in classes)
                                    and len(set(classes)) == len(classes)):
        raise ValueError("params.classes must be a list of class names, each once and each a string (quote a name "
                         f"YAML reads as a number), got {classes!r}")
    if regex is not None and not isinstance(regex, str):
        raise ValueError(f"params.class_regex must be a regular expression, got {regex!r}")
    try:
        pattern = re.compile(regex if regex is not None else CLASS_REGEX)
    except re.error as e:
        raise ValueError(f"params.class_regex {regex!r} is not a regular expression: {e}") from None
    if not pattern.groups:
        raise ValueError(f"params.class_regex {regex!r} has no group: the class is what its group 'class', or its "
                         "first group, matches in a member's file name")
    if classes is None and regex is not None:
        classes = []        # a label is meant: the error for the missing class list names the classes
    return members, stop is not None, classes, pattern


def _folder(members: str) -> str:
    """The folder a glob names before its first wildcard, with its closing /; "" when it names none."""
    literal = re.split(r"[*?\[]", members, maxsplit=1)[0]
    return literal[:literal.rfind("/") + 1]


def _class_ids(archive: _Archive, files: list[_File], classes: list[str], pattern: re.Pattern[str],
               asked: str) -> np.ndarray:
    """The id of each member: 1 + the place in `classes` of the class its file name states."""
    said = "params.class_regex" if pattern.pattern != CLASS_REGEX else "the default class_regex"
    names: list[str] = []
    unnamed: list[str] = []
    for f in files:
        m = pattern.search(f.name.rpartition("/")[2])
        text = m.group("class" if "class" in pattern.groupindex else 1) if m else None
        if text:
            names.append(text)
        else:
            unnamed.append(f.name)
    if unnamed:
        raise ValueError(f"{said} {pattern.pattern!r} finds no class in the file name of {len(unnamed)} of the "
                         f"{len(files)} members {asked} matches in {archive.url}: {_folders(unnamed)}. Give a "
                         "regular expression whose group 'class', or first group, is the class in every name, or "
                         "narrow params.members")
    counts: dict[str, int] = {}
    for n in names:
        counts[n] = counts.get(n, 0) + 1
    extra = sorted(set(counts) - set(classes), key=_natural)
    if extra or not classes:
        held = sorted(counts, key=_natural)
        listed = ", ".join(f"{_quote(n)} (x{counts[n]})" for n in held[:NAMES])
        more = f", and {len(held) - NAMES} more" if len(held) > NAMES else ""
        problem = ("params.classes is needed for a label, the class names in the order of their ids (the first "
                   "is id 1)" if not classes else
                   f"params.classes does not name {len(extra)} of the classes the members hold: "
                   + ", ".join(_quote(n) for n in extra[:NAMES]))
        raise ValueError(f"{problem}. By {said} {pattern.pattern!r} the file names of the {len(files)} members "
                         f"{asked} matches in {archive.url} state {len(held)} classes, each with its number of "
                         f"members: {listed}{more}. Name every one of them; a name no member has may be listed "
                         "too (one class list for several archives), and its id is then on no voxel")
    if len(classes) > 65535:
        raise ValueError(f"params.classes names {len(classes)} classes; ids up to 65535 are written")
    number = {c: k + 1 for k, c in enumerate(classes)}
    return np.array([number[n] for n in names], dtype=np.uint8 if len(classes) <= 255 else np.uint16)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{NAME} reads the members of one tar.gz archive, named by its plain url (the members by "
                         f"params.members, not by '::'); got {list(src.urls)}")
    members, stop, classes, pattern = _params(src)
    archive = _archive(io, src.urls[0])
    asked = f"params.members {members!r}" if members is not None else f"the default, every {'/'.join(SUFFIXES)} member,"
    folder = _folder(members) if stop and members is not None else ""
    literal = members is not None and not any(ch in members for ch in GLOB_CHARS)
    found: dict[str, _File] = {}
    inside = False
    try:
        for file in archive.walk():
            if stop and not file.name.startswith(folder):
                if inside:
                    break       # the folder's run is over: a tar written from a directory tree has one per folder
                continue
            inside = inside or stop
            base = file.name.rpartition("/")[2]
            if file.name != members and (base.startswith("._") or (
                    not fnmatchcase(file.name, members) if members is not None
                    else not base.lower().endswith(SUFFIXES))):
                continue        # ._<name>: the AppleDouble record macOS tar adds beside a file, read by its name only
            if file.name in found:
                raise ValueError(f"{archive.url} holds the member {_quote(file.name)} twice; which one is the "
                                 "volume is not said")
            if file.mrc is None or file.mrc.why:        # said at the first such member, not at the archive's end
                raise ValueError(f"{archive.url} member {_quote(file.name)} ({file.size} bytes), which {asked} "
                                 f"matches, is " + ("no MRC file" if file.mrc is None else file.mrc.kind())
                                 + "; narrow params.members to the MRC volumes")
            found[file.name] = file
            if literal:
                break           # a plain name is one member: the scan stops at it
    except BudgetExceeded as e:     # the cap ended the scan: what was met is what the next choice is made from
        raise BudgetExceeded(f"{e}. {NAME} was reading {archive.url} for the members {asked} matches and had "
                             f"found {len(found)}; {archive.seen()}") from None
    if not found:
        raise ValueError(f"no member of {archive.url} matches {asked}; {archive.seen()}")
    files = [found[name] for name in sorted(found, key=_natural)]
    kinds: dict[str, list[str]] = {}
    for f in files:
        assert f.mrc is not None
        kinds.setdefault(f.mrc.kind(), []).append(f.name)
    if len(kinds) > 1:
        shown = "; ".join(f"{kind}: {_folders(names)}" for kind, names in list(kinds.items())[:SHOWN])
        raise ValueError(f"the {len(files)} members {asked} matches in {archive.url} are not one array, they are "
                         f"of {len(kinds)} kinds: {shown}. Narrow params.members to members of one shape, dtype "
                         "and voxel size")
    ids = None if classes is None else _class_ids(archive, files, classes, pattern, asked)
    return _Stack(archive, files, ids)
