"""One uncompressed, single-image TIFF per member of a plain, uncompressed tar archive, the members chosen by a
glob over their names and stacked along z. `read: samples` gives the stored samples: a colour member's samples are
a `c` axis (`zcyx`), a grey member is one plane (`zyx`). `read: mask` gives a binary mask (`zyx`, uint8 0/1) of a
label that is drawn as a picture, light objects on a dark ground: 1 where the mean of a pixel's colour samples is
at least `threshold`, 0 elsewhere; the samples themselves are never returned as ids.

The url is the tar's own, and neither the tar nor a member is fetched whole. A tar has no index: its members lie
one after another, each behind a 512-byte header that states its name and size. `open_array` walks those headers
by range reads, from the tar's first byte or from the header at `start`, to the `count`-th match or the tar's
end, hopping over the bodies. It then reads the first image file directory (page 0) of each matched TIFF, which
states the image's size, samples, bit depth and where its strips lie; no pixel is read there. The strips are
uncompressed, so `read` takes the rows a region covers by range, from their bytes inside the tar.

The planes are ordered by member name, or by `key`, a regular expression that takes the part of the name two
arrays share; `pair_members`, `pair_key` and `pair_start` have an array check at open that its keys are those of
the array it pairs with. Without `members`, or when the glob matches nothing, the error lists the folders the walk
saw; without a fitting `threshold`, the error counts the grey values of three planes."""
import io as stdio
import re
import struct
import tarfile
from fnmatch import fnmatchcase
from typing import BinaryIO, Callable, NamedTuple, TypeVar

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-tar-glob-threshold-krokicki-523"
RECORD = 512            # a tar is a sequence of 512-byte records: headers, and bodies padded to a multiple of it
BLOCK = 1 << 20         # what io asks a host for at least, and keeps: a read is free up to the end of its block
AHEAD = 8 * BLOCK       # what the walk asks for at a time behind a small member: the most io puts in one request
NEAR = AHEAD // 2       # a member shorter than this is small: a request of AHEAD then holds two headers or more
LISTED = 256            # files a listing walk (no params.members) reads when params.count does not say
SHOWN = 40              # folders, sizes or names quoted in an error that lists what the tar offers
COUNTED = 3             # planes whose grey values an error about params.threshold counts
GLOB_CHARS = "*?["
READS = ("samples", "mask")

# the TIFF tags this snippet reads, all of page 0
WIDTH, HEIGHT, BITS, COMPRESSION, PHOTOMETRIC, STRIP_OFFSETS, ORIENTATION = 256, 257, 258, 259, 262, 273, 274
SAMPLES, ROWS_PER_STRIP, STRIP_BYTES, PLANAR = 277, 278, 279, 284
TILE_WIDTH, TILE_OFFSETS, SAMPLE_FORMAT = 322, 324, 339
TAGS = {WIDTH: "ImageWidth", HEIGHT: "ImageLength", BITS: "BitsPerSample", COMPRESSION: "Compression",
        PHOTOMETRIC: "PhotometricInterpretation", STRIP_OFFSETS: "StripOffsets", ORIENTATION: "Orientation",
        SAMPLES: "SamplesPerPixel", ROWS_PER_STRIP: "RowsPerStrip", STRIP_BYTES: "StripByteCounts",
        PLANAR: "PlanarConfiguration", TILE_WIDTH: "TileWidth", TILE_OFFSETS: "TileOffsets",
        SAMPLE_FORMAT: "SampleFormat"}
FIELDS = {1: "B", 3: "H", 4: "I"}       # TIFF field type -> struct code: BYTE, SHORT, LONG
COLOUR = {0: 1, 1: 1, 2: 3}             # photometric -> colour samples: grey (white is 0), grey (black is 0), RGB
PACKED = {5: "LZW", 6: "old JPEG", 7: "JPEG", 8: "deflate", 32773: "PackBits", 32946: "deflate", 50000: "zstd"}
Key = tuple[str, ...]
T = TypeVar("T")


class _Member(NamedTuple):
    name: str           # as the tar spells it, a leading ./ aside
    header: int         # byte of the member's first header record (its pax or GNU long-name record, if it has one)
    offset: int         # byte of the member's data
    size: int


class _Walk(NamedTuple):
    files: list[_Member]    # every regular file the walk passed, in archive order
    found: list[_Member]    # those that matched
    start: int              # byte of the header the walk began at
    end: int                # byte the walk stopped at: the next header, or the tar's end
    whole: bool             # the walk reached the tar's end
    size: int               # of the tar


class _Page(NamedTuple):
    """Page 0 of a member, as its image file directory states it."""
    height: int
    width: int
    samples: int                # per pixel, as stored
    colour: int                 # how many of them, the first, are colour: 1 grey, 3 RGB; the others are extra
    dtype: np.dtype             # of a stored sample, in the file's byte order
    rows: int                   # rows per strip
    offsets: tuple[int, ...]    # byte of each strip in the member
    more: bool                  # the file has further pages, which are not read


class _Window(stdio.RawIOBase):
    """The tar as the walk reads it: a header here, the next one a member further on. A read behind a hop of
    NEAR bytes or more takes the rest of its block, which is what `io` fetches for it; a read behind a shorter
    hop takes AHEAD bytes from the start of its block, one request, and the headers in them cost no more."""

    def __init__(self, raw: BinaryIO):
        self._raw, self.size = raw, raw.seek(0, 2)
        self._pos, self._at, self._data = 0, 0, b""
        self._read_to: int | None = None        # where the last read ended

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self.size)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        end = self.size if n is None or n < 0 else min(self.size, self._pos + n)
        if end <= self._pos:
            return b""
        if self._pos < self._at or end > self._at + len(self._data):
            near = self._read_to is not None and 0 <= self._pos - self._read_to < NEAR
            block = self._pos // BLOCK * BLOCK
            stop = min(self.size, max(end, block + (AHEAD if near else BLOCK)))
            self._raw.seek(self._pos)
            self._at, self._data = self._pos, self._raw.read(stop - self._pos)
            if len(self._data) != stop - self._pos:
                raise OSError(f"bytes {self._pos}..{stop} of the tar read back as {len(self._data)} bytes")
        data = self._data[self._pos - self._at:end - self._at]
        self._pos = self._read_to = end
        return data

    def readall(self) -> bytes:
        return self.read()

    def readinto(self, b) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)


def _walk(base: BinaryIO, url: str, start: int, what: str, wanted: Callable[[str], bool],
          count: int | None) -> _Walk:
    """The regular files of the tar from the header at byte `start` (params.<what>), header by header, up to the
    `count`-th one `wanted` takes, or to the tar's end when `count` is None or is not reached."""
    raw = _Window(base)
    size = raw.size
    if start >= size:
        raise ValueError(f"params.{what} {start} lies behind the end of {url} ({size} bytes)")
    raw.seek(start)
    try:        # tarfile takes bytes that are no header for the tar's end, unless they are its first: say so here
        tarfile.TarInfo.frombuf(raw.read(RECORD), tarfile.ENCODING, "surrogateescape")
    except tarfile.HeaderError as e:
        raise ValueError(f"{url}: byte {start} is not the start of a tar header ({e}). " + (
            "The file is not a plain tar: a tar.gz, tar.bz2 or zip needs another snippet" if start == 0 else
            f"params.{what} must be the byte of a member's header, as this snippet's listing gives it")) from None
    raw.seek(start)
    files: list[_Member] = []
    found: list[_Member] = []
    whole = True
    try:
        with tarfile.open(fileobj=raw, mode="r:") as tar:
            for info in tar:
                if not info.isreg() or info.issparse():
                    continue
                m = _Member(info.name.removeprefix("./"), info.offset, info.offset_data, info.size)
                files.append(m)
                if wanted(m.name):
                    found.append(m)
                    if len(found) == count:
                        whole = False
                        break
            end = tar.offset
    except tarfile.TarError as e:
        raise ValueError(f"{url} is not read as a plain tar from byte {start}: {e}") from None
    if whole and end < size:
        raw.seek(end)
        if any(raw.read(RECORD)):       # the end of a tar is a record of zeros, or the end of the file
            raise ValueError(f"{url}: byte {end} is neither a tar header nor the tar's end; the archive is damaged")
    return _Walk(files, found, start, min(end, size), whole, size)


def _offers(walk: _Walk) -> str:
    """What the walk saw, for an error: each folder with its number of files, their extensions and the byte of
    its first file's header, in archive order; and where the walk stopped."""
    folders: dict[str, tuple[int, dict[str, int]]] = {}
    for m in walk.files:
        folder, _, base = m.name.rpartition("/")
        ext = "." + base.rpartition(".")[2] if "." in base[1:] else "no extension"
        counts = folders.setdefault(folder + "/" if folder else "(top level)", (m.header, {}))[1]
        counts[ext] = counts.get(ext, 0) + 1
    listed = [f"{folder!r} ({sum(counts.values())} files: "
              f"{', '.join(f'{n} {ext}' for ext, n in sorted(counts.items()))}; first header at byte {header})"
              for folder, (header, counts) in folders.items()]
    more = f", ... ({len(listed)} folders in all)" if len(listed) > SHOWN else ""
    span = (f"that is every file from byte {walk.start} to the tar's end" if walk.whole else
            f"the walk stopped after {len(walk.files)} files, at byte {walk.end} of {walk.size}: the last folder "
            f"may hold more, and a start of {walk.end} walks on from there")
    if not listed:
        return f"the tar holds no file from byte {walk.start} on"
    return f"the tar's folders from byte {walk.start}, in its order: {', '.join(listed[:SHOWN])}{more}; {span}"


def _quote(names: list[str]) -> str:
    return ", ".join(repr(n) for n in names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


def _keyed(members: list[_Member], key: re.Pattern | None, what: str) -> dict[Key, _Member]:
    """The members by the key that orders them: the groups of `key` (params.<what>) searched in the name (the
    whole match when it has none), or the name itself without one. A name `key` does not match, or two members
    with one key, raise."""
    out: dict[Key, _Member] = {}
    unmatched: list[str] = []
    for m in members:
        if key is None:
            k: Key = (m.name,)
        else:
            hit = key.search(m.name)
            if hit is None:
                unmatched.append(m.name)
                continue
            k = tuple(g or "" for g in hit.groups()) or (hit.group(0),)
        if k in out:
            raise ValueError(f"the members {out[k].name!r} and {m.name!r} have the same "
                             f"{'name' if key is None else f'key {k} by params.{what} {key.pattern!r}'}; a key "
                             "must name one member")
        out[k] = m
    if unmatched:
        raise ValueError(f"params.{what} {key.pattern!r} does not match {len(unmatched)} of the {len(members)} "
                         f"members its glob selects: {_quote(sorted(unmatched))}")
    return out


def _natural(k: Key) -> tuple:
    """A key as it sorts: runs of digits by their number, so 2 lies before 10, and the text itself behind that,
    so two keys that differ only in how a number is written ('1', '01') keep one order."""
    parts = tuple(tuple((0, int(p), "") if p[0] in "0123456789" else (1, 0, p)
                        for p in re.split("([0-9]+)", g) if p) for g in k)
    return parts, k


def _part(raw: BinaryIO, m: _Member, at: int, n: int) -> bytes:
    """Bytes [at, at + n) of the member."""
    if at < 0 or n < 0 or at + n > m.size:
        raise ValueError(f"{m.name}: the TIFF points at its bytes {at}..{at + n}, and the member has {m.size}; "
                         "the file is damaged or cut short")
    raw.seek(m.offset + at)
    data = raw.read(n)
    if len(data) != n:
        raise OSError(f"{m.name}: bytes {at}..{at + n} of the member read back as {len(data)} bytes")
    return data


def _page(raw: BinaryIO, m: _Member) -> _Page:
    """What the first image file directory of the member says its image is and where its strips lie. Nothing
    but the directory and the values it points at is read: they lie at the head of most files, in the block the
    walk fetched for the member's tar header."""
    at, held = 0, b""

    def get(start: int, n: int) -> bytes:       # bytes of the member, read on to the end of io's block: free
        nonlocal at, held
        if start < at or start + n > at + len(held):
            if start < 0 or start + n > m.size:
                _part(raw, m, start, n)         # raises: the file points outside itself
            stop = min(m.size, max(start + n, ((m.offset + start) // BLOCK + 1) * BLOCK - m.offset))
            at, held = start, _part(raw, m, start, stop - start)
        return held[start - at:start - at + n]

    def fail(why: str) -> ValueError:
        return ValueError(f"{m.name}: {why}")

    head = get(0, 8) if m.size >= 8 else b""
    order = {b"II": "<", b"MM": ">"}.get(head[:2])
    magic = struct.unpack(order + "H", head[2:4])[0] if order else None
    if magic == 43:
        raise fail(f"a BigTIFF, which {NAME} does not read")
    if magic != 42:
        raise fail(f"not a TIFF file: header={head!r}")
    ifd = struct.unpack(order + "I", head[4:8])[0]
    n = struct.unpack(order + "H", get(ifd, 2))[0]
    entries = get(ifd + 2, 12 * n + 4)
    tags: dict[int, tuple[int, ...]] = {}
    for i in range(n):
        tag, kind, count = struct.unpack(order + "HHI", entries[12 * i:12 * i + 8])
        if tag not in TAGS:
            continue
        if kind not in FIELDS or not count:
            raise fail(f"its tag {TAGS[tag]} has the field type {kind} and {count} values, which are not read")
        size = count * struct.calcsize(FIELDS[kind])
        value = entries[12 * i + 8:12 * i + 12]
        data = value[:size] if size <= 4 else get(struct.unpack(order + "I", value)[0], size)
        tags[tag] = struct.unpack(f"{order}{count}{FIELDS[kind]}", data)

    def one(tag: int, default: int | None = None) -> int:
        if tag in tags:
            return tags[tag][0]
        if default is None:
            raise fail(f"page 0 has no {TAGS[tag]} tag")
        return default

    width, height, samples = one(WIDTH), one(HEIGHT), one(SAMPLES, 1)
    bits = tags.get(BITS, (1,))
    if not width or not height or not samples:
        raise fail(f"page 0 is {height} x {width} with {samples} samples")
    if TILE_WIDTH in tags or TILE_OFFSETS in tags:
        raise fail(f"page 0 is tiled; {NAME} reads strips")
    if one(COMPRESSION, 1) != 1:
        raise fail(f"page 0 is compressed (Compression {one(COMPRESSION)}, "
                   f"{PACKED.get(one(COMPRESSION), 'not a scheme this snippet names')}); {NAME} reads uncompressed "
                   "strips by range, and a compressed TIFF needs a snippet that decodes its strips")
    if len(set(bits)) != 1 or bits[0] not in (8, 16) or len(bits) not in (1, samples):
        raise fail(f"page 0 has BitsPerSample {bits} for {samples} samples; 8 or 16 bits a sample are read")
    if set(tags.get(SAMPLE_FORMAT, (1,))) != {1}:
        raise fail(f"page 0 has SampleFormat {tags[SAMPLE_FORMAT]}; unsigned integers (1) are read")
    if samples > 1 and one(PLANAR, 1) != 1:
        raise fail(f"page 0 stores its {samples} samples in separate planes (PlanarConfiguration "
                   f"{one(PLANAR)}); samples stored pixel by pixel are read")
    if one(ORIENTATION, 1) != 1:
        raise fail(f"page 0 has Orientation {one(ORIENTATION)}: its rows are not stored from the top left, and "
                   f"{NAME} does not turn them")
    colour = COLOUR.get(one(PHOTOMETRIC))
    if colour is None or samples < colour:
        raise fail(f"page 0 has PhotometricInterpretation {one(PHOTOMETRIC)} with {samples} samples; grey (0, 1) "
                   "and RGB (2) are read, a palette's indices or CMYK are not")
    rows = min(one(ROWS_PER_STRIP, height), height)
    offsets = tags.get(STRIP_OFFSETS)
    if offsets is None or not rows or len(offsets) != -(-height // rows):
        raise fail(f"page 0 has {len(offsets or ())} strip offsets for {height} rows in strips of {rows}")
    row_bytes = width * samples * bits[0] // 8
    stored = tags.get(STRIP_BYTES)
    for s, offset in enumerate(offsets):
        need = min(rows, height - s * rows) * row_bytes
        if offset + need > m.size or (stored is not None and len(stored) == len(offsets) and stored[s] < need):
            raise fail(f"strip {s} of page 0 needs {need} bytes from byte {offset} for its rows; the member has "
                       f"{m.size} bytes and the strip states {stored[s] if stored else 'no size'}")
    more = struct.unpack(order + "I", entries[12 * n:])[0] != 0
    return _Page(height, width, samples, colour, np.dtype(f"{order}u{bits[0] // 8}"), rows, offsets, more)


def _span(sel: int | slice, n: int) -> tuple[int, int, int | slice]:
    """The rows an index or slice into n rows needs, as (first, one past the last), and the selection within
    those rows."""
    if not isinstance(sel, slice):
        i = range(n)[sel]           # IndexError when out of range, like numpy
        return i, i + 1, 0
    r = range(n)[sel]
    if not r:
        return 0, 0, slice(0, 0)
    lo, hi = min(r[0], r[-1]), max(r[0], r[-1]) + 1
    return lo, hi, slice(0, hi - lo, r.step) if r.step > 0 else slice(hi - lo - 1, None, r.step)


def _archive(io: IO, url: str, work: Callable[[BinaryIO], T]) -> T:
    """`work` on the tar opened by range; on the whole file, staged once, when the server has no Range or
    Content-Length (NeedsFetch, which a server that ignores Range raises at the first read)."""
    try:
        with io.open(url) as raw:
            return work(raw)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as raw:
            return work(raw)


class _Stack:
    def __init__(self, io: IO, url: str, members: list[_Member], mask: bool, threshold: object):
        self._io, self._url, self._members = io, url, members
        self._pages: list[_Page] = _archive(io, url, lambda raw: [_page(raw, m) for m in members])
        self._last: tuple[tuple[int, int, int], np.ndarray] | None = None   # the last rows read: c comes plane by plane
        by_kind: dict[tuple[tuple[int, ...], str], list[str]] = {}
        for m, p in zip(members, self._pages):
            plane = (p.height, p.width) if mask or p.samples == 1 else (p.samples, p.height, p.width)
            by_kind.setdefault((plane, p.dtype.newbyteorder("=").name), []).append(m.name)
        if len(by_kind) > 1:
            sizes = [f"{dtype} {' x '.join(map(str, plane))} ({'c, y, x' if len(plane) == 3 else 'y, x'}): "
                     f"{len(names)} files, e.g. {names[0]!r}"
                     for (plane, dtype), names in sorted(by_kind.items(), key=lambda item: -len(item[1]))]
            raise ValueError(f"the {len(members)} files params.members matches in {url} are not of one size and "
                             f"type, and one array holds files of one; narrow the glob to one of: "
                             f"{'; '.join(sizes[:SHOWN])}{'; ...' if len(sizes) > SHOWN else ''}")
        (self._plane, stored), = by_kind
        n = len(members)
        self.dtype = np.dtype("uint8" if mask else stored)
        self.axes = ("z" if n > 1 else "") + ("cyx" if len(self._plane) == 3 else "yx")
        self.shape = ((n,) if n > 1 else ()) + self._plane
        self.access = "chunk"           # uncompressed strips: a region costs the bytes of its rows, not a member
        self.voxel_size_nm = None       # TIFF resolution tags are per inch or centimetre of a print, not of a sample
        self._threshold: int | None = None
        if mask:
            top = int(np.iinfo(stored).max)
            if isinstance(threshold, bool) or not isinstance(threshold, int) or not 1 <= threshold <= top:
                said = "is needed with read: mask" if threshold is None else f"{threshold!r} does not fit"
                raise ValueError(
                    f"params.threshold {said}: an integer from 1 to {top}, the files being {stored}. A pixel is 1 "
                    f"where the mean of its colour samples is at least it, and 0 elsewhere. {self._counts(top)}. "
                    "Choose a cut between the ground's values and the objects'; no file states one")
            self._threshold = threshold

    def _counts(self, top: int) -> str:
        """How the grey values (the mean of a pixel's colour samples, rounded down) of the first, the middle and
        the last plane are spread, for an error that asks for params.threshold."""
        n, quarter = len(self._members), (top + 1) // 4
        edges = [0, 1, quarter, 2 * quarter, 3 * quarter, top, top + 1]
        names = ["0", f"1..{quarter - 1}", f"{quarter}..{2 * quarter - 1}", f"{2 * quarter}..{3 * quarter - 1}",
                 f"{3 * quarter}..{top - 1}", str(top)]
        planes = []
        for k in sorted({0, n // 2, n - 1})[:COUNTED]:
            p = self._pages[k]
            grey = self._rows(k, 0, p.height)[:, :, :p.colour].sum(axis=2, dtype=np.uint32) // p.colour
            share = np.histogram(grey, bins=edges)[0] / grey.size
            planes.append(f"{self._members[k].name!r}: " + ", ".join(
                f"{name}: {100 * s:.3f}%" for name, s in zip(names, share)))
        return (f"The grey values (that mean, rounded down) of {len(planes)} of the {n} planes, as shares of "
                f"their pixels: {'; '.join(planes)}")

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in self.axes if k not in "zy")    # c and x, or x
        lo, hi, within = _span(region.get("y", slice(None)), self._plane[-2])
        if "z" not in self.axes:
            return self._box(0, lo, hi, within, idx)
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._box(range(len(self._members))[sel], lo, hi, within, idx)   # IndexError when out of range
        planes = [self._box(k, lo, hi, within, idx) for k in range(len(self._members))[sel]]
        if not planes:
            rows = np.empty((hi - lo, self._plane[-1], self._plane[0] if len(self._plane) == 3 else 1), self.dtype)
            return np.empty((0,) + self._cut(rows, within, idx).shape, self.dtype)
        return np.stack(planes)

    def _box(self, k: int, lo: int, hi: int, within: int | slice, idx: tuple[int | slice, ...]) -> np.ndarray:
        """Rows lo..hi of member k as this array gives them, cut to the region: 0/1 by params.threshold, or the
        stored samples."""
        rows, p = self._rows(k, lo, hi), self._pages[k]
        if self._threshold is not None:     # mean of the colour samples >= threshold, in whole numbers
            rows = rows[:, :, :p.colour].sum(axis=2, dtype=np.uint32) >= self._threshold * p.colour
            return np.array(rows[within, idx[0]], self.dtype, order="C")
        return np.array(self._cut(rows, within, idx), self.dtype, order="C")    # a copy, in the machine's byte order

    def _cut(self, rows: np.ndarray, within: int | slice, idx: tuple[int | slice, ...]) -> np.ndarray:
        """The region of rows stored as (y, x, sample): [y, x] of a grey plane, [c, y, x] of a colour one."""
        if len(idx) == 1:
            return rows[within, idx[0], 0]
        return np.moveaxis(rows, 2, 0)[idx[0], within, idx[1]]

    def _rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi of member k as stored, (rows, X, samples), read by range from the strips that hold them:
        only those rows' bytes, strips that follow one another in the file in one read."""
        if self._last is not None and self._last[0] == (k, lo, hi):
            return self._last[1]
        m, p = self._members[k], self._pages[k]
        row_bytes = p.width * p.samples * p.dtype.itemsize
        runs: list[list[int]] = []      # [byte in the member, number of bytes]
        for s in range(lo // p.rows, -(-hi // p.rows)):
            first, last = max(lo, s * p.rows), min(hi, (s + 1) * p.rows)
            at, n = p.offsets[s] + (first - s * p.rows) * row_bytes, (last - first) * row_bytes
            if runs and runs[-1][0] + runs[-1][1] == at:
                runs[-1][1] += n
            else:
                runs.append([at, n])
        data = b""
        if runs:
            data = _archive(self._io, self._url, lambda raw: b"".join(_part(raw, m, at, n) for at, n in runs))
        rows = np.frombuffer(data, p.dtype).reshape(hi - lo, p.width, p.samples)
        self._last = ((k, lo, hi), rows)
        return rows


def _number(params: dict, name: str, least: int, what: str) -> int | None:
    value = params.get(name)
    if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < least):
        raise ValueError(f"params.{name} must be {what}, got {value!r}")
    return value


def _pattern(params: dict, name: str) -> re.Pattern | None:
    key = params.get(name)
    if key is None:
        return None
    if not isinstance(key, str) or not key:
        raise ValueError(f"params.{name} must be a regular expression searched in each member name, got {key!r}")
    try:
        return re.compile(key)
    except re.error as e:
        raise ValueError(f"params.{name} {key!r} is not a regular expression: {e}") from None


def _glob(params: dict, name: str) -> Callable[[str], bool] | None:
    pattern = params.get(name)
    if pattern is None:
        return None
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"params.{name} must be a member name or a glob over member names, got {pattern!r}")
    glob = pattern.removeprefix("./")
    # ._<name> is the AppleDouble file macOS tar writes beside <name>: no image
    return lambda name: fnmatchcase(name, glob) and not name.rpartition("/")[2].startswith("._")


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the members of one tar, got {len(src.urls)} urls")
    url, params = src.urls[0], src.params
    read = params.get("read")
    if read not in READS:
        raise ValueError(f"params.read is needed, got {read!r}: 'samples' for the stored samples of the TIFFs (a "
                         "raw image: zcyx for colour, zyx for grey), or 'mask' for a label drawn as a picture, as "
                         "0/1 by params.threshold (zyx)")
    if read != "mask" and params.get("threshold") is not None:
        raise ValueError("params.threshold is the cut of read: mask; read: samples returns the stored samples")
    wanted, key = _glob(params, "members"), _pattern(params, "key")
    pair, pair_key = _glob(params, "pair_members"), _pattern(params, "pair_key")
    count = _number(params, "count", 1, "a positive integer")
    header = f"the byte of a tar header, a multiple of {RECORD}"
    start, pair_start = _number(params, "start", 0, header) or 0, _number(params, "pair_start", 0, header)
    if start % RECORD or (pair_start or 0) % RECORD:
        raise ValueError(f"params.start and params.pair_start must be {header}, got {start} and {pair_start}")
    if pair is None and (pair_key is not None or pair_start is not None):
        raise ValueError("params.pair_key and params.pair_start are set without params.pair_members, the glob of "
                         "the array to pair with")
    if wanted is None:      # nothing to read: say what the tar offers, from a walk that is bounded
        walk = _archive(io, url, lambda raw: _walk(raw, url, start, "start", lambda name: True, count or LISTED))
        raise ValueError(f"params.members is needed: a glob over the names of the files in {url}, "
                         f"e.g. <folder>/*.tif; {_offers(walk)}")
    if count is None and not any(ch in params["members"] for ch in GLOB_CHARS):
        count = 1               # a plain name is one member: the walk stops at it
    walk = _archive(io, url, lambda raw: _walk(raw, url, start, "start", wanted, count))
    if not walk.found:
        raise ValueError(f"no file of {url} matches params.members {params['members']!r}; {_offers(walk)}")
    if count is not None and len(walk.found) < count:
        raise ValueError(f"{len(walk.found)} files of {url} match params.members {params['members']!r}, "
                         f"params.count says {count}; {_offers(walk)}")
    mine = _keyed(walk.found, key, "key")
    if pair is not None:    # the other array's keys, from a walk of as many matches as this array has members
        there = _archive(io, url, lambda raw: _walk(raw, url, pair_start or 0, "pair_start", pair, len(mine)))
        other = _keyed(there.found, pair_key, "pair_key")
        only_mine = sorted(set(mine) - set(other), key=_natural)
        only_other = sorted(set(other) - set(mine), key=_natural)
        if only_mine or only_other:
            raise ValueError(
                f"{url}: params.members {params['members']!r} with key {params.get('key')!r} and "
                f"params.pair_members {params['pair_members']!r} with pair_key {params.get('pair_key')!r} do not "
                f"give the same keys, so the two arrays do not pair plane by plane: {len(mine)} members and the "
                f"first {len(other)} of the pair from byte {there.start}; only under members: "
                f"{_quote([mine[k].name for k in only_mine]) or 'none'}; only under pair_members: "
                f"{_quote([other[k].name for k in only_other]) or 'none'}; {_offers(there)}")
    return _Stack(io, url, [mine[k] for k in sorted(mine, key=_natural)], read == "mask", params.get("threshold"))
