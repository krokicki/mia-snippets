"""PNG images of differing height and width, stored (uncompressed) members of a RAR 5 archive at a plain URL,
chosen by a glob over the member names: one image per z plane, in member name order. An array has one shape, so
every plane is a canvas (height, width): an image's pixels sit unchanged in the centre of its plane and the rest
of the plane is 0 in every sample. Nothing is cropped or resampled.

A grey PNG is one plane (`zyx`); a PNG with samples (RGB, RGB with alpha, grey with alpha) has them as `c`
(`zcyx`), all of them in file order or the ones `params.channels` chooses. The canvas is `params.canvas`, or,
without it, the largest height and the largest width among the images, read from every image's PNG header (IHDR).

No RAR reader is in the harness environment, so the RAR 5 container is read here: the archive is listed from the
copies of its headers that RAR keeps at its end (the quick open record: one read) or, without them, by walking it
from header to header. A stored member lies in the archive as it is, so its PNG header is 29 bytes at a known
offset and `read` takes the bytes of the members of the planes it is asked for, by range, each checked against
the CRC32 of its RAR header. No pixel is decoded at open. A compressed, encrypted or split member is refused.
"""
import struct
import zlib
from fnmatch import fnmatchcase
from typing import BinaryIO, Callable, NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 29                       # a PNG's signature (8 bytes) and its IHDR chunk up to the interlace byte
DTYPES = {8: np.dtype("uint8"), 16: np.dtype("uint16")}     # by bit depth
SAMPLES = {0: ("grey",), 2: ("red", "green", "blue"), 4: ("grey", "alpha"),
           6: ("red", "green", "blue", "alpha")}             # by colour type, in file order
COLOUR_TYPES = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
SHOWN = 30                      # folders or names shown by an error

RAR5 = b"Rar!\x1a\x07\x01\x00"
RAR4 = b"Rar!\x1a\x07\x00"
MAIN, FILE, SERVICE, ENCRYPTION, END = 1, 2, 3, 4, 5        # header types
HEADER_MAX = 1 << 21            # the longest header RAR 5 writes (2 MiB)
WINDOW = 1 << 16                # bytes read at a header's offset when the archive is walked

Get = Callable[[int, int], bytes]       # (offset, length) -> the archive's bytes there
Region = dict[str, int | slice]


class _Member(NamedTuple):
    name: str
    offset: int             # of its data in the archive
    packed: int             # the length of its data there
    size: int               # of the member unpacked
    crc: int | None         # CRC32 of the member unpacked, when its header has one
    refused: str | None     # why this reader cannot read it


class _RarHeader(NamedTuple):
    kind: int
    flags: int
    length: int             # of the header in the archive, its CRC and size fields included
    data: int               # length of the data area that follows it
    body: bytes             # the fields of its type
    extra: bytes            # the extra area


def _vint(data: bytes, pos: int) -> tuple[int, int]:
    """A RAR 5 variable length integer at pos (7 bits per byte, lowest first) and the position after it."""
    value = shift = 0
    while shift < 70:
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7f) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7
    raise IndexError("vint too long")


def _rar_header(get: Get, offset: int, url: str) -> _RarHeader:
    """The header at an offset of the archive, checked against its CRC32."""
    try:
        head = get(offset, 7)
        size, pos = _vint(head, 4)
        if not 0 < size <= HEADER_MAX:
            raise IndexError("header size")
        raw = get(offset, pos + size)
        if len(raw) != pos + size or zlib.crc32(raw[4:]) != int.from_bytes(raw[:4], "little"):
            raise IndexError("header CRC")
        kind, pos = _vint(raw, pos)
        flags, pos = _vint(raw, pos)
        extra, pos = _vint(raw, pos) if flags & 1 else (0, pos)
        data, pos = _vint(raw, pos) if flags & 2 else (0, pos)
        if extra > len(raw) - pos:
            raise IndexError("extra area")
    except IndexError as e:
        raise ValueError(f"{url}: no valid RAR 5 header at offset {offset} ({e}); the archive is damaged or "
                         "cut short") from None
    return _RarHeader(kind, flags, len(raw), data, raw[pos:len(raw) - extra], raw[len(raw) - extra:])


def _records(extra: bytes) -> dict[int, bytes]:
    """The records of a header's extra area by type."""
    out, pos = {}, 0
    try:
        while pos < len(extra):
            size, pos = _vint(extra, pos)
            kind, start = _vint(extra, pos)
            out[kind] = extra[start:pos + size]
            pos += size
    except IndexError:
        pass                    # a record cut short: the ones before it stand
    return out


def _member(h: _RarHeader, offset: int, url: str) -> _Member | None:
    """The member a file header describes; None for a directory."""
    b = h.body
    try:
        flags, pos = _vint(b, 0)
        size, pos = _vint(b, pos)
        _, pos = _vint(b, pos)                              # attributes
        pos += 4 if flags & 2 else 0                        # modification time
        crc = int.from_bytes(b[pos:pos + 4], "little") if flags & 4 else None
        pos += 4 if flags & 4 else 0
        compression, pos = _vint(b, pos)
        _, pos = _vint(b, pos)                              # host OS
        length, pos = _vint(b, pos)
        if pos + length > len(b):
            raise IndexError
        name = b[pos:pos + length].decode("utf-8", "replace")
    except IndexError:
        raise ValueError(f"{url}: the file header at offset {offset} is cut short") from None
    if flags & 1:
        return None
    method = (compression >> 7) & 7
    records = _records(h.extra)
    refused = ("it is encrypted" if 1 in records else
               "it is a link, not a file" if 5 in records else
               "it is split between the volumes of a multi-volume archive" if h.flags & 0x18 else
               f"it is compressed (RAR method {method}); this snippet reads stored members (method 0, what "
               "`rar a -m0` writes) and does not unpack RAR's compression" if method else
               f"it is stored, but as {h.data} bytes for a file of {size}" if flags & 8 or h.data != size else None)
    return _Member(name, offset + h.length, h.data, size, crc, refused)


def _quick_open(get: Get, offset: int, size: int, url: str) -> dict[int, bytes]:
    """The copies of the archive's headers in its quick open record, by the offset of the header each one
    copies; {} when the record is not there or not whole (the archive is then walked)."""
    out: dict[int, bytes] = {}
    try:
        if not 0 < offset < size or size - offset > HEADER_MAX * 64:
            return {}
        tail = get(offset, size - offset)
        h = _rar_header(lambda at, n: tail[at - offset:at - offset + n], offset, url)
        record = _member(h, offset, url)
        if h.kind != SERVICE or record is None or record.name != "QO" or record.refused:
            return {}
        data = tail[h.length:h.length + h.data]
        pos = 0
        while pos < len(data):
            n, start = _vint(data, pos + 4)
            entry = data[pos + 4:start + n]
            if len(entry) != start + n - pos - 4 or zlib.crc32(entry) != int.from_bytes(data[pos:pos + 4], "little"):
                return {}
            _, at = _vint(data, start)                                  # flags
            back, at = _vint(data, at)
            length, at = _vint(data, at)
            out[offset - back] = data[at:at + length]
            pos = start + n
    except (IndexError, ValueError):
        return {}
    return out


def _members(f: BinaryIO, url: str) -> list[_Member]:
    """The files of a RAR 5 archive, in archive order. No member's data is read."""
    size = f.seek(0, 2)
    start, window = 0, b""

    def get(offset: int, n: int) -> bytes:
        nonlocal start, window
        if not (start <= offset and offset + n <= start + len(window)):
            f.seek(offset)
            start, window = offset, f.read(max(n, WINDOW))
        return window[offset - start:offset - start + n]

    magic = get(0, len(RAR5))
    if magic != RAR5:
        raise ValueError(f"{url}: not a RAR 5 archive: " + ("a RAR 1.5 to 4 archive, which this snippet does not "
                         "read" if magic.startswith(RAR4) else f"its first bytes are {magic!r}"))
    offset = len(RAR5)
    main = _rar_header(get, offset, url)
    if main.kind == ENCRYPTION:
        raise ValueError(f"{url}: the archive's headers are encrypted")
    if main.kind != MAIN:
        raise ValueError(f"{url}: the archive starts with a header of type {main.kind}, not the main header")
    try:
        flags = _vint(main.body, 0)[0]
        locator = _records(main.extra).get(1, b"")
        where = _vint(locator, _vint(locator, 0)[1])[0] if locator and _vint(locator, 0)[0] & 1 else 0
    except IndexError:
        raise ValueError(f"{url}: the main archive header is cut short") from None
    if flags & 1:
        raise ValueError(f"{url}: a volume of a multi-volume RAR archive; this snippet reads single archives")
    copies = _quick_open(get, offset + where, size, url) if where else {}
    members = []
    offset += main.length + main.data
    while offset < size:
        copy = copies.get(offset)
        h = (_rar_header(lambda at, n: copy[at - offset:at - offset + n], offset, url) if copy is not None
             else _rar_header(get, offset, url))
        if h.kind == END:
            break
        if h.kind == ENCRYPTION:
            raise ValueError(f"{url}: the archive's headers are encrypted")
        if h.kind == FILE and (m := _member(h, offset, url)) is not None:
            if m.offset + m.packed > size:
                raise ValueError(f"{url}: member {m.name!r} ends after the archive's {size} bytes; the archive is "
                                 "cut short")
            members.append(m)
        offset += h.length + h.data
    return members


class _Archive:
    """A RAR 5 archive at a plain url: its file members, and the bytes of the stored ones."""

    def __init__(self, io: IO, url: str):
        self.url = url
        try:
            self._f: BinaryIO = io.open(url)
            self.members = _members(self._f, url)
        except NeedsFetch:              # a host that serves no ranges says so at the first read: the archive
            self._f = open(io.fetch(url), "rb")     # whole, staged once
            self.members = _members(self._f, url)

    def what(self, m: _Member) -> str:
        return f"{self.url} member {m.name!r}"

    def offer(self) -> str:
        """The archive's folders by the extension of their files, with counts: what the glob chooses from.
        Folders beside each other that hold the same kind of file are one entry, '<parent>/*/*<ext>'."""
        count: dict[tuple[str, str], int] = {}
        for m in self.members:
            folder, _, base = m.name.rpartition("/")
            key = (folder, base[base.rfind("."):] if "." in base else "")
            count[key] = count.get(key, 0) + 1
        groups: dict[tuple[str, str], list[tuple[str, int]]] = {}
        for (folder, ext), n in sorted(count.items()):
            parent = folder.rpartition("/")[0] if "/" in folder else None
            groups.setdefault((folder if parent is None else parent + "/*", ext), []).append((folder, n))
        entries = []
        for (pattern, ext), folders in groups.items():
            files = sum(n for _, n in folders)
            if len(folders) == 1:
                folder = folders[0][0]
                entries.append(f"'{folder + '/' if folder else ''}*{ext}' ({files} file{'s' if files > 1 else ''}"
                               f"{'' if folder else ' at the top level'})")
            else:
                entries.append(f"'{pattern}/*{ext}' ({files} files in {len(folders)} folders: "
                               + ", ".join(repr(f.rpartition("/")[2]) for f, _ in folders[:SHOWN])
                               + (", ..." if len(folders) > SHOWN else "") + ")")
        if not entries:
            return "the archive has no file members"
        return (f"the archive's {len(self.members)} members are " + ", ".join(entries[:SHOWN])
                + (f" and {len(entries) - SHOWN} more folders" if len(entries) > SHOWN else ""))

    def matching(self, pattern: object) -> list[_Member]:
        """The members whose full name matches the glob, sorted by name."""
        if not isinstance(pattern, str) or not pattern:
            raise ValueError(f"{self.url}: set params.glob to a pattern over the member names of the RAR archive "
                             f"(fnmatch syntax, * also crosses /) such as 'images/*/*.png', got {pattern!r}; "
                             f"{self.offer()}")
        found = sorted((m for m in self.members if fnmatchcase(m.name, pattern)), key=lambda m: m.name)
        if not found:
            raise ValueError(f"{self.url}: no member matches params.glob {pattern!r}; {self.offer()}")
        if len({m.name for m in found}) != len(found):
            raise ValueError(f"{self.url}: params.glob {pattern!r} matches a member name the archive holds twice")
        for m in found:
            if m.refused:
                raise ValueError(f"{self.what(m)} cannot be read: {m.refused}")
        return found

    def head(self, m: _Member) -> bytes:
        """The first HEAD bytes of a stored member, where they lie in the archive."""
        self._f.seek(m.offset)
        return self._f.read(min(HEAD, m.size))

    def data(self, m: _Member) -> bytes:
        """A stored member's bytes, checked against the CRC32 of its header."""
        self._f.seek(m.offset)
        data = self._f.read(m.size) if m.size else b""
        if len(data) != m.size:
            raise ValueError(f"{self.what(m)}: {len(data)} of its {m.size} bytes could be read")
        if m.crc is not None and zlib.crc32(data) != m.crc:
            raise ValueError(f"{self.what(m)}: its bytes fail the CRC32 of the member's RAR header")
        return data


class _Kind(NamedTuple):
    """What all images of one array share."""
    colour: int
    bits: int

    def __str__(self) -> str:
        return f"{COLOUR_TYPES.get(self.colour, f'colour type {self.colour}')}, {self.bits} bits a sample"


class _Png:
    """What a PNG's IHDR says: height, width, bit depth and colour type."""

    def __init__(self, what: str, data: bytes):
        if data[:8] != PNG or len(data) < HEAD or data[8:16] != b"\x00\x00\x00\rIHDR":
            raise ValueError(f"{what} is not a PNG (its first bytes are {data[:8]!r}); params.glob chooses the PNG "
                             "images")
        self.what = what
        self.width, self.height, bits, colour = struct.unpack(">IIBB", data[16:26])
        self.kind = _Kind(colour, bits)
        if colour not in SAMPLES or bits not in DTYPES:
            raise ValueError(f"{what} is a PNG of {self.kind}; this snippet reads grey, grey with alpha, RGB and "
                             "RGB with alpha PNGs of 8 or 16 bits a sample (no palette, no 1, 2 or 4 bit grey)")


class _Canvas:
    access = "plane"            # one member per z plane: any y/x region costs that member whole
    voxel_size_nm = None        # not read from the files (a pHYs chunk, where there is one, is a print density)

    def __init__(self, files: list[tuple[_Archive, _Member]], kind: _Kind, pick: list[int] | None,
                 canvas: tuple[int, int], measured: bool):
        self._files = files                             # one per z plane
        self._kind, self._pick = kind, pick             # pick: the samples of the c axis; None for a grey PNG
        self._canvas, self._measured = canvas, measured
        self._plane_shape = canvas if pick is None else (len(pick), *canvas)
        self.axes = "zyx" if pick is None else "zcyx"
        self.shape = (len(files), *self._plane_shape)
        self.dtype = DTYPES[kind.bits]
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: its c planes are read in turn

    def read(self, region: Region) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx]    # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self._plane_shape, bool)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k: image k, decoded whole, in the centre of a canvas of zeros."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        archive, m = self._files[k]
        what = archive.what(m)
        data = archive.data(m)
        png = _Png(what, data[:HEAD])
        if png.kind != self._kind:
            raise ValueError(f"{what} is a PNG of {png.kind}, but the array is {self._kind} as its first file is; "
                             "all files of one array must agree, so narrow params.glob to the files of one kind")
        img = np.asarray(imagecodecs.png_decode(data))
        samples = len(SAMPLES[png.kind.colour])
        if img.shape != (png.height, png.width, *((samples,) if samples > 1 else ())) or img.dtype != self.dtype:
            raise ValueError(f"{what}: a PNG of {png.kind}, {png.height}x{png.width}, decoded as {img.dtype} "
                             f"{img.shape}; this snippet reads PNGs without a transparent colour (tRNS) only")
        (h, w), (H, W) = img.shape[:2], self._canvas
        if h > H or w > W:
            hint = ("the file changed since open" if self._measured else
                    "nothing is cropped, so give a canvas that holds the largest image, or leave params.canvas out "
                    "and the snippet measures the largest height and width itself")
            raise ValueError(f"{what}: the image is {h}x{w} (height x width), larger than the canvas {H}x{W}; {hint}")
        y, x = (H - h) // 2, (W - w) // 2
        plane = np.zeros(self._plane_shape, self.dtype)
        if self._pick is None:
            plane[y:y + h, x:x + w] = img
        else:
            for c, sample in enumerate(self._pick):
                plane[c, y:y + h, x:x + w] = img[..., sample]
        self._last = (k, plane)
        return plane


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _offered(kind: _Kind) -> str:
    """The samples the files have, for an error about params.channels."""
    return f"the files are {kind}: " + ", ".join(f"{i} = {s}" for i, s in enumerate(SAMPLES[kind.colour]))


def open_array(src: Source, io: IO) -> Array:
    glob, canvas, channels = src.params.get("glob"), src.params.get("canvas"), src.params.get("channels")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "without it the snippet measures the largest height and width itself")
    if channels is not None and not (isinstance(channels, list) and channels and len(set(channels)) == len(channels)
                                     and all(isinstance(c, int) and not isinstance(c, bool) for c in channels)):
        raise ValueError("params.channels must be a list of different 0-based sample indices, e.g. [0, 1, 2], "
                         f"got {channels!r}")
    urls = list(src.urls)
    if not urls or any("::" in u for u in urls) or len(set(urls)) != len(urls):
        raise ValueError("urls: the plain url of each RAR 5 archive, once; the images inside it go in params.glob "
                         f"('<url>::<member>' addresses a zip member). Got {urls}")
    files: list[tuple[_Archive, _Member]] = []
    for url in urls:
        archive = _Archive(io, url)
        files += [(archive, m) for m in archive.matching(glob)]
    # the PNG header of every image, to measure the canvas; with a canvas given, of the first image only: the
    # others are checked when they are read
    pngs = [_Png(a.what(m), a.head(m)) for a, m in (files if canvas is None else files[:1])]
    kind = pngs[0].kind
    for p in pngs:
        if p.kind != kind:
            raise ValueError(f"{p.what} is a PNG of {p.kind}, but the first file, {pngs[0].what}, is {kind}; all "
                             "files of one array must agree, so narrow params.glob to the files of one kind")
    samples = SAMPLES[kind.colour]
    if len(samples) == 1:
        if channels is not None:
            raise ValueError(f"params.channels is set, but the files are grey PNGs without samples ({kind}); "
                             "leave channels out")
        pick = None
    else:
        pick = list(range(len(samples))) if channels is None else list(channels)
        if bad := [c for c in pick if not 0 <= c < len(samples)]:
            raise ValueError(f"params.channels: no sample {bad}; {_offered(kind)}")
    tallest, widest = max(pngs, key=lambda p: p.height), max(pngs, key=lambda p: p.width)
    if canvas is not None and (tallest.height > canvas[0] or widest.width > canvas[1]):
        raise ValueError(f"{pngs[0].what}: the image is {tallest.height}x{widest.width} (height x width), larger "
                         f"than params.canvas {canvas[0]}x{canvas[1]}; nothing is cropped, so give a canvas that "
                         "holds the largest image, or leave params.canvas out and the snippet measures the largest "
                         "height and width itself")
    size = (canvas[0], canvas[1]) if canvas is not None else (tallest.height, widest.width)
    return _Canvas(files, kind, pick, size, canvas is None)
