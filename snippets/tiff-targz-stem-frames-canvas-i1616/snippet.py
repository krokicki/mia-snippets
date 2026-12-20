"""Time series kept as multi-page TIFF members of a gzip-compressed tar archive, each member one scene of its own
height, width and number of pages, read as one array `tzyx`: a member's pages are its frames (t, in page order),
the members are counted along z in the order of their stems, and every plane is a canvas of the largest height
and width among the members, a member's pixels unchanged in its centre and 0 around them.

`members` is a pattern with one `*`, the stem ('folder/*_im.tif'); `pair` is the pattern of the members the array
pairs with ('folder/*_mask.tif'), so that a raw and a label hold the stems that have both members, in one order,
and open checks that the two members of a stem have the same pages, height and width. The members differ in
their number of pages, and nothing is added along t: `frames` picks the members that have that many, one array
per number of frames.

A tar.gz has no index: a member is reached by inflating the archive from its first byte. The compressed bytes come
through `io.open` (range requests, cached in blocks, counted against the job's cap). The inflated stream is never
held: it is produced a few MiB at a time, and the inflate state is saved at the members' starts (those at least
MARK apart) and every SPAN of inflated bytes, so a plane is read again from the saved state before it and not
from the archive's start. The arrays of one job share the archive: it is inflated once, by the first."""
import bisect
import io as stdio
import re
import tarfile
import zlib
from collections import Counter, OrderedDict
from typing import Any, Callable, Iterator, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-targz-stem-frames-canvas-i1616"
READ = 8 << 20      # compressed bytes asked of the file below at a time: one range request of io
FEED = 1 << 14      # compressed bytes handed to zlib at a time: a saved state keeps what is left of them
PIECE = 4 << 20     # inflated bytes produced at a time, at most: what bounds the memory of a scan
SPAN = 32 << 20     # inflated bytes between two saved inflate states inside a long member
MARK = 2 << 20      # a member's start gets a saved state when the one before it is this far back, or further
BLOCK = 1 << 20     # bytes of a member a TIFF is read in, the last KEEP blocks of which are kept
KEEP = 8
SHOWN = 12          # groups, folders, name endings and members an error lists
TIFF = (".tif", ".tiff")
FRAMES = ("QYX", "IYX", "TYX")      # what tifffile calls a file's pages where they are frames, or nothing is said:
                                    # Q a shape without names (tifffile's own files), I a plain run of pages, T time
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6, "cm": 1e7}                               # ImageJ's escaped form


class _File(NamedTuple):
    """A regular file of the archive."""
    name: str
    start: int          # offset of its data in the tar (the inflated stream)
    size: int


class _Layout(NamedTuple):
    """What a TIFF member says about itself; no pixel is read for it."""
    frames: int                         # its pages
    shape: tuple[int, int]              # height and width of every page
    stored: str                         # the dtype as the file stores it, byte order included (numpy's dtype.str)
    offsets: tuple[int, ...] | None     # where each page's pixels start in the member, when all are stored as they
                                        # are (uncompressed, in one run, row after row); None: pages are decoded
    voxel: dict[str, float] | None      # y and x in nm, when the file states a pixel size


class _Gunzip:
    """The inflated bytes of a gzip file (one stream or several, one after the other) as a seekable read-only
    file, over a seekable file `raw` of the compressed bytes. Nothing inflated is kept: a read behind the position
    starts again from the nearest inflate state saved before it (`zlib`'s `copy`), one per SPAN of inflated bytes
    and one where `mark` asked. Its length is known only once the stream was inflated to its end. A `raw` that
    turns out not to be readable by range (NeedsFetch at a read) is replaced by `staged()`, the same bytes."""

    def __init__(self, raw: Any, staged: Callable[[], Any], what: str):
        self._raw, self._staged, self._what = raw, staged, what
        self._z: Any = zlib.decompressobj(31)
        self._chunk, self._base, self._i = memoryview(b""), 0, 0   # compressed bytes held, their offset, the next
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

    def mark(self, pos: int) -> None:
        """Save the inflate state at `pos`, so that a later read from there inflates nothing before it; not when
        a state saved less than MARK before `pos` serves nearly as well (a state is some 50 kB)."""
        k = bisect.bisect_right(self._offsets, pos)
        if pos - self._offsets[k - 1] < MARK:
            return
        self._goto(pos)
        if self._out == pos:
            self._offsets.insert(k, pos)
            self._states.insert(k, (self._base + self._i, self._z.copy()))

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


class _Blocks(stdio.RawIOBase):
    """Bytes [start, start + size) of the inflated stream, one member of the tar, as a TIFF reader gets it: read
    in blocks of BLOCK bytes, the last KEEP of which are kept. The reader goes back and forth between a file's
    header, its directories and its pixels, and each step back in an inflated stream is an inflation from the
    saved state before it."""

    def __init__(self, whole: _Gunzip, start: int, size: int):
        super().__init__()
        self._whole, self._start, self._length, self._pos = whole, start, size, 0
        self._kept: OrderedDict[int, bytes] = OrderedDict()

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
        parts: list[bytes] = []
        left = n if n is not None and n >= 0 else -1
        while left:
            k, at = divmod(self._pos, BLOCK)
            if k in self._kept:
                self._kept.move_to_end(k)
            else:
                first = min(k * BLOCK, self._length)
                self._whole.seek(self._start + first)
                self._kept[k] = self._whole.read(min(BLOCK, self._length - first))
                if len(self._kept) > KEEP:
                    self._kept.popitem(last=False)
            piece = self._kept[k][at:] if left < 0 else self._kept[k][at:at + left]
            if not piece:
                break
            parts.append(piece)
            self._pos += len(piece)
            left -= len(piece) if left > 0 else 0
        return b"".join(parts)

    def readall(self) -> bytes:
        return self.read()

    def readinto(self, b: Any) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)


def _natural(name: str) -> tuple[list[Any], str]:
    """The key names are ordered by: runs of digits compare as numbers, so image_9 lies before image_10. Text and
    numbers alternate in the list, so a text is only ever compared with a text."""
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



def _tags_voxel(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """y and x from X/YResolution, in ImageJ's unit, or in centimetres where a file that is not ImageJ's says so
    (ResolutionUnit 3; inches, the tag's default, are a print resolution). None when the file says none of it."""
    out: dict[str, float] = {}
    page, imagej = tif.pages[0], tif.imagej_metadata if tif.is_imagej else None
    unit = page.tags["ResolutionUnit"].value if "ResolutionUnit" in page.tags else None
    scale = NM.get(str(imagej.get("unit"))) if imagej else 1e7 if unit == 3 else None
    if scale:
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = page.tags[tag].value if tag in page.tags else (0, 0)
            if num and den:
                out[a] = den / num * scale
    return out or None


def _endings(names: list[str]) -> str:
    """How the file names end, with the number of names of each ending, the SHOWN most frequent: from the last
    `_` of the file name, or from its first `.` where it has none. A stem pattern is written from them."""
    count: Counter[str] = Counter()
    for name in names:
        base = name.rpartition("/")[2]
        count[base[base.rfind("_"):] if "_" in base else base[base.find("."):] if "." in base else base] += 1
    parts = [f"{ending!r} ({n})" for ending, n in sorted(count.items(), key=lambda e: (-e[1], e[0]))[:SHOWN]]
    return ", ".join(parts) + (f", and {len(count) - SHOWN} more endings" if len(count) > SHOWN else "")


def _layout(tif: tifffile.TiffFile, file: _File, where: str) -> _Layout:
    """The pages of the member `file`, from their directories: frames of one height, width and dtype, or an error
    that says what the file holds instead."""
    pages = list(tif.pages)
    series = tif.series
    said = series[0].axes if series else ""
    if len(pages) > 1 and (len(series) != 1 or said not in FRAMES):
        kinds = "; ".join(f"{s.axes} {tuple(s.shape)}" for s in series[:SHOWN])
        raise ValueError(f"{where} has {len(pages)} pages that the file does not give as the frames of one series "
                         f"(tifffile reads its series as: {kinds}; frames are {', '.join(FRAMES)}): {NAME} reads "
                         "a member's pages as frames along t, never z planes, channels or images of several sizes")
    first = pages[0]
    kinds = Counter(f"{p.axes} {tuple(p.shape)} {p.dtype}" for p in pages)
    if len(kinds) > 1 or first.axes != "YX" or first.dtype is None or np.dtype(first.dtype).kind not in "biuf":
        raise ValueError(f"{where}: {NAME} reads grey pages of one height, width and dtype, and its {len(pages)} "
                         "pages are " + "; ".join(f"{n} of {kind}" for kind, n in list(kinds.items())[:SHOWN]))
    stored = np.dtype(first.dtype).newbyteorder(tif.byteorder)
    nbytes = int(np.prod(first.shape)) * stored.itemsize
    plain = all(p.is_final and not p.is_stk and not p.is_lsm and p.imagedepth == 1 and p.dataoffsets
                and p.dataoffsets[0] + nbytes <= file.size for p in pages)
    return _Layout(len(pages), (int(first.shape[0]), int(first.shape[1])), stored.str,
                   tuple(int(p.dataoffsets[0]) for p in pages) if plain else None, _tags_voxel(tif))


class _Archive:
    """The regular files of one tar.gz, in archive order, known as far as the archive was inflated: `walk` gives
    those already seen and inflates on only when it is asked for more. The arrays of one job share it."""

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
        self._complete = False
        self._layouts: dict[int, _Layout] = {}      # by the member's start

    def walk(self) -> Iterator[_File]:
        k = 0
        while True:
            while k < len(self._files):
                yield self._files[k]
                k += 1
            if self._complete:
                return
            try:
                if self._tar is None:
                    self._tar = tarfile.TarFile(fileobj=self.gz, mode="r")
                info = self._tar.next()
            except tarfile.TarError as e:
                raise ValueError(f"{self.url} is not a tar archive under its gzip coding: {e}") from None
            if info is None:
                self._complete = True
            elif info.isfile():
                self.gz.mark(info.offset_data)
                self._files.append(_File(info.name, info.offset_data, info.size))

    def offers(self) -> str:
        """What the archive holds, for an error: its files by folder, with the first and last name of each, and
        how the names end. It reads the archive to its end."""
        names = [f.name for f in self.walk()]
        tiffs = [n for n in names if n.lower().endswith(TIFF)]
        other = [n for n in names if not n.lower().endswith(TIFF)]
        return (f"the archive holds {len(names)} files, {len(tiffs)} of them named .tif or .tiff: "
                + (f"{_folders(tiffs)}, their names ending in {_endings(tiffs)}" if tiffs else "none")
                + (f"; the others: {_folders(other)}" if other else ""))

    def tiff(self, file: _File) -> tifffile.TiffFile:
        try:
            return tifffile.TiffFile(_Blocks(self.gz, file.start, file.size))
        except tifffile.TiffFileError as e:
            raise ValueError(f"{self.url} member {file.name!r} is not a TIFF file ({e}); write params.members and "
                             "params.pair so that they match TIFF members only") from None

    def layout(self, file: _File) -> _Layout:
        """What the member's directories say, read once: a second array of the same archive reads none again."""
        if file.start not in self._layouts:
            with self.tiff(file) as tif:
                self._layouts[file.start] = _layout(tif, file, f"{self.url} member {file.name!r}")
        return self._layouts[file.start]


_ARCHIVES: dict[tuple[int, str], tuple[IO, _Archive]] = {}   # by io and url; the io is held so its id stays its own


def _archive(io: IO, url: str) -> _Archive:
    if (id(io), url) not in _ARCHIVES:
        _ARCHIVES[id(io), url] = io, _Archive(io, url)
    return _ARCHIVES[id(io), url][1]


class _Series:
    """The members `files`, each a series of the same number of frames: t a member's pages in page order, z the
    members in the order given, y and x a canvas with each member's pixels in its centre and 0 around them: a
    member of height h and width w lies at row (H - h) // 2 and column (W - w) // 2 of the canvas H x W."""

    def __init__(self, archive: _Archive, files: list[_File], layouts: list[_Layout]):
        self._archive, self._files, self._layouts = archive, files, layouts
        self.axes = "tzyx"
        self.shape = (layouts[0].frames, len(files),
                      max(lay.shape[0] for lay in layouts), max(lay.shape[1] for lay in layouts))
        self.dtype = np.dtype(layouts[0].stored).newbyteorder("=")
        voxels = [lay.voxel for lay in layouts]
        self.voxel_size_nm = voxels[0] if all(v == voxels[0] for v in voxels) else None
        self.access = "plane"       # a page of a member, read from the saved inflate state before it
        self._last: tuple[tuple[int, int], np.ndarray] | None = None    # the last page that had to be decoded

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        picks, single = [], []
        for a, n in zip(self.axes, self.shape):
            sel = region.get(a, slice(None))
            single.append(not isinstance(sel, slice))
            # an index out of range is an IndexError, like numpy's
            picks.append(np.arange(n)[sel] if isinstance(sel, slice) else np.array([range(n)[sel]]))
        ts, zs, ys, xs = picks
        out = np.zeros((len(ts), len(zs), len(ys), len(xs)), self.dtype)
        for j, z in enumerate(zs.tolist()):
            h, w = self._layouts[z].shape
            top, left = (self.shape[2] - h) // 2, (self.shape[3] - w) // 2
            rows, cols = (ys >= top) & (ys < top + h), (xs >= left) & (xs < left + w)
            if not rows.any() or not cols.any():    # the box lies beside the member: 0, and nothing is read
                continue
            mine, across = ys[rows] - top, xs[cols] - left      # the member's own rows and columns under the box
            lo, hi = int(mine.min()), int(mine.max()) + 1
            for i, t in enumerate(ts.tolist()):
                slab = self._rows(z, t, lo, hi)
                out[i, j][np.ix_(rows, cols)] = slab[mine - lo][:, across]
        return out[tuple(0 if s else slice(None) for s in single)]

    def _rows(self, z: int, t: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of frame t of member z, as stored."""
        lay, file = self._layouts[z], self._files[z]
        if lay.offsets is None:
            return self._decoded(z, t)[lo:hi]
        stored = np.dtype(lay.stored)
        one = lay.shape[1] * stored.itemsize
        self._archive.gz.seek(file.start + lay.offsets[t] + lo * one)
        data = self._archive.gz.read((hi - lo) * one)
        if len(data) != (hi - lo) * one:
            raise ValueError(f"{self._archive.url} ends inside member {file.name!r}: the archive is cut short")
        return np.frombuffer(data, stored).reshape(hi - lo, lay.shape[1])

    def _decoded(self, z: int, t: int) -> np.ndarray:
        """Frame t of member z decoded whole (a compressed page has no place for a row); the last one is kept."""
        if self._last is None or self._last[0] != (z, t):
            with self._archive.tiff(self._files[z]) as tif:
                a = tif.pages[t].asarray(maxworkers=1)      # rows in stored order: no Orientation applied
            self._last = ((z, t), a.reshape(self._layouts[z].shape))
        return self._last[1]


def _stem(pattern: str, name: str) -> str | None:
    """What the pattern's `*` stands for in `name`, at least one character; None where the name does not match."""
    before, _, after = pattern.partition("*")
    if len(name) > len(before) + len(after) and name.startswith(before) and name.endswith(after):
        return name[len(before):len(name) - len(after)]
    return None


def _params(src: Source) -> tuple[str | None, str | None, int | None, int | None]:
    members, pair = src.params.get("members"), src.params.get("pair")
    frames, count = src.params.get("frames"), src.params.get("count")
    for key, pattern in (("members", members), ("pair", pair)):
        if pattern is not None and not (isinstance(pattern, str) and pattern.count("*") == 1):
            raise ValueError(f"params.{key} must be a pattern over the full member names with exactly one '*', "
                             f"which stands for the stem (e.g. 'folder/*_im.tif'), got {pattern!r}")
    if pair is not None and (members is None or pair == members):
        raise ValueError(f"params.pair {pair!r} is the pattern of the OTHER array's members and goes with "
                         f"params.members, this array's; got params.members {members!r}")
    for key, number in (("frames", frames), ("count", count)):
        if number is not None and (isinstance(number, bool) or not isinstance(number, int) or number < 1):
            raise ValueError(f"params.{key} must be a positive integer, got {number!r}")
    return members, pair, frames, count


def _group(frames: int, names: list[str], layouts: list[_Layout]) -> str:
    """One number of frames, for an error: how many members have it, the canvas that holds them, their names."""
    canvas = [max(lay.shape[0] for lay in layouts), max(lay.shape[1] for lay in layouts)]
    return (f"frames {frames}: {len(names)} member{'s' if len(names) != 1 else ''}, canvas {canvas}, "
            f"{_folders(names)}")


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the members of one archive, got {len(src.urls)} urls")
    members, pair, frames, count = _params(src)
    archive = _archive(io, src.urls[0])
    if members is None:
        raise ValueError("params.members is missing: a pattern over the full member names with one '*' for the "
                         f"stem, e.g. 'folder/*_im.tif'. In {archive.url} {archive.offers()}")
    mine: dict[str, _File] = {}         # by stem
    theirs: dict[str, _File] = {}
    for file in archive.walk():
        stems = [None if pattern is None else _stem(pattern, file.name) for pattern in (members, pair)]
        if stems[0] is not None and stems[1] is not None:
            raise ValueError(f"{archive.url} member {file.name!r} matches both params.members {members!r} and "
                             f"params.pair {pair!r}: write them so that a member is of one array only")
        for stem, found in zip(stems, (mine, theirs)):
            if stem is None:
                continue
            if stem in found:
                raise ValueError(f"{archive.url} holds the member {file.name!r} twice; which one is read is not "
                                 "said")
            found[stem] = file
            archive.layout(file)        # now, while the stream stands at the member
    if not mine:
        raise ValueError(f"no member of {archive.url} matches params.members {members!r}; {archive.offers()}")
    stems = sorted((s for s in mine if pair is None or s in theirs), key=_natural)
    if not stems:
        raise ValueError(f"no stem has both a member of params.members {members!r} ({len(mine)} members, e.g. "
                         f"{next(iter(mine.values())).name!r}) and one of params.pair {pair!r} ({len(theirs)} "
                         f"members); {archive.offers()}")
    if pair is not None:
        differ = [f"{mine[s].name!r} has {a.frames} pages of {a.shape} and {theirs[s].name!r} {b.frames} of "
                  f"{b.shape}" for s in stems
                  for a, b in [(archive.layout(mine[s]), archive.layout(theirs[s]))]
                  if (a.frames, a.shape) != (b.frames, b.shape)]
        if differ:
            raise ValueError(f"{archive.url}: {len(differ)} of the {len(stems)} stems have two members that are "
                             "not on one grid: " + "; ".join(differ[:SHOWN])
                             + (f"; and {len(differ) - SHOWN} more" if len(differ) > SHOWN else ""))
    groups: dict[int, list[_File]] = {}
    for s in stems:
        groups.setdefault(archive.layout(mine[s]).frames, []).append(mine[s])
    offered = "; ".join(_group(n, [f.name for f in groups[n]], [archive.layout(f) for f in groups[n]])
                        for n in sorted(groups)[:SHOWN])
    offered += f"; and {len(groups) - SHOWN} more numbers of frames" if len(groups) > SHOWN else ""
    paired = f" that have a member of params.pair {pair!r} too" if pair is not None else ""
    if frames is None and len(groups) > 1:
        raise ValueError(f"params.frames is missing: the {len(stems)} members of {archive.url} that match "
                         f"params.members {members!r}{paired} differ in their number of pages, and an array "
                         f"holds the members of one number of frames, nothing added along t. {offered}")
    if frames is not None and frames not in groups:
        raise ValueError(f"params.frames {frames}: no member of {archive.url} that matches params.members "
                         f"{members!r}{paired} has {frames} pages. {offered}")
    files = groups[frames if frames is not None else next(iter(groups))]
    layouts = [archive.layout(f) for f in files]
    if count is not None and count != len(files):
        raise ValueError(f"params.count says {count} members and {len(files)} of {archive.url} match "
                         f"params.members {members!r}{paired} with {layouts[0].frames} frames. {offered}")
    dtypes: dict[str, list[str]] = {}
    for f, lay in zip(files, layouts):
        dtypes.setdefault(np.dtype(lay.stored).name, []).append(f.name)
    if len(dtypes) > 1:
        raise ValueError(f"the {len(files)} members of {layouts[0].frames} frames that params.members {members!r} "
                         f"matches in {archive.url} are not of one dtype: "
                         + "; ".join(f"{d}: {_folders(names)}" for d, names in dtypes.items())
                         + ". Write params.members so that it matches members of one dtype")
    return _Series(archive, files, layouts)
