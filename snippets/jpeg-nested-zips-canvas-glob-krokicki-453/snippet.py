"""Colour JPEGs of differing height and width that lie in zips nested in zips, to any depth, below the zip a url
names: one picture per z plane with red, green and blue as the c axis (`zcyx`, uint8).

Each url names one zip (`<zip url>`, or `<outer zip url>::<member zip>`). Every member of it whose name ends in
`.zip` is a nested zip and is walked, and so on down. A file is named by its chained path below the url's zip,
the member names joined by `::` (`Muscidae/Haematobia.zip::Haematobia/120.zip::120/3186.jpg`), and `params.glob`
is an fnmatch pattern over that path. macOS entries (`__MACOSX/`, `.DS_Store`, `._*`) are never files.

An array has one shape, so every plane is `params.canvas` (height, width): a picture's pixels sit unchanged in
the centre of its plane and the rest of the plane is 0. Nothing is cropped or resampled: a picture larger than
the canvas raises. `open_array` reads the zips' directories and no picture. Without `params.canvas` it reads the
header of every matched file instead and raises with the largest height and the largest width, which is the
canvas to give. `read` decodes the pictures it needs.

A zip that `io` can name is read by range or staged whole by `io.fetch`. A zip nested deeper is read in place
when its parent stores it, and inflated into memory when the parent deflates it.
"""
import struct
from collections import Counter, OrderedDict
from fnmatch import fnmatchcase
from io import BufferedReader, BytesIO, RawIOBase
from typing import BinaryIO, Iterator
from zipfile import ZIP_STORED, BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

JPEG = b"\xff\xd8\xff"
GLOB_CHARS = "*?["
HEAD = 1 << 16          # bytes of a JPEG read first when only its header is wanted
LISTED = 24             # folders an error lists
DEPTH = 16              # nested zips below one another before the walk gives up (a zip that holds itself)
HELD = 3 << 30          # bytes of inflated nested zips that one url's tree keeps in memory
OPEN = 64               # nested zips that one url's tree keeps open
PIECE = 1 << 24         # bytes inflated at a time

Chain = tuple[str, ...]     # the nested zips from the url's zip down to the one that holds a file, as member names


def _where(url: str) -> int:
    """Where the path of `url` starts: a '::' before it belongs to an IPv6 host."""
    return max(url.find("/", url.find("://") + 3), 0)


def _path(chain: Chain, name: str) -> str:
    """The chained path of a file: what params.glob is matched against."""
    return "::".join((*chain, name))


def _macos(name: str) -> bool:
    """Whether a member is one of the entries macOS adds to a zip: never a picture, never a zip to walk."""
    parts = name.split("/")
    return "__MACOSX" in parts or parts[-1] == ".DS_Store" or parts[-1].startswith("._")


class _Window(RawIOBase):
    """Bytes [start, start + size) of a seekable file as a file of their own: a zip stored in another zip, read
    in place. Every read seeks first, so the file can be shared with the zip around it."""

    def __init__(self, base: BinaryIO, start: int, size: int):
        self._base, self._start, self._size, self._pos = base, start, size, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        self._pos = max(0, pos + (0, self._pos, self._size)[whence])
        return self._pos

    def read(self, n: int | None = -1) -> bytes:
        left = max(0, self._size - self._pos)
        n = left if n is None or n < 0 else min(n, left)
        if not n:
            return b""
        self._base.seek(self._start + self._pos)
        data = self._base.read(n)
        self._pos += len(data)
        return data

    def readall(self) -> bytes:
        return self.read()

    def readinto(self, b: bytearray | memoryview) -> int:
        data = self.read(len(b))
        b[:len(data)] = data
        return len(data)


class _Tree:
    """The zip a url names and the zips nested in it, each opened when a file below it is wanted."""

    def __init__(self, url: str, io: IO):
        self.url, self._io = url, io
        self._named = "::" not in url[_where(url):]     # io can name this zip's members: `<zip url>::<member>`
        try:
            self._root = self._url_zip(url)
        except KeyError:        # io: the outer zip has no such member
            outer, _, inner = url.rpartition("::")
            if not outer:
                raise
            zips = sorted(n for n in io.list(outer) if n.lower().endswith(".zip") and not _macos(n))
            raise ValueError(f"{outer} has no member {inner!r}; the zips it holds: "
                             f"{', '.join(zips[:LISTED]) or 'none'}"
                             + (f", and {len(zips) - LISTED} more" if len(zips) > LISTED else "")) from None
        # the nested zips now open, least recently used first: chain -> (zip, its file, bytes it holds in memory)
        self._held: OrderedDict[Chain, tuple[ZipFile, BinaryIO, int]] = OrderedDict()

    def _url_zip(self, url: str) -> tuple[ZipFile, BinaryIO]:
        """The zip at `url` (a plain url, or a member of an outer zip) and its file: read by range when it can
        be, else staged whole (a deflated member, a server without Range)."""
        try:
            fh = self._io.open(url)
            # zipfile reads in many small pieces; one buffer of a block serves a run of them
            return self._zip(BufferedReader(fh, 1 << 20) if isinstance(fh, RawIOBase) else fh, url)
        except NeedsFetch:
            return self._zip(open(self._io.fetch(url), "rb"), url)

    def _zip(self, fh: BinaryIO, name: str) -> tuple[ZipFile, BinaryIO]:
        try:
            return ZipFile(fh), fh
        except BadZipFile as e:
            raise ValueError(f"{name} is not a zip ({e}): a url names a zip, and every member below it whose "
                             "name ends in .zip is walked as a nested zip") from None

    def name(self, chain: Chain, member: str | None = None) -> str:
        """The full address of a nested zip, or of a file in it, for an error."""
        return "::".join((self.url, *chain, *([member] if member is not None else [])))

    def zip(self, chain: Chain) -> ZipFile:
        """The zip `chain` leads to, opened through its parents. The caller uses it before asking for another."""
        if not chain:
            return self._root[0]
        if chain in self._held:
            self._held.move_to_end(chain)
            return self._held[chain][0]
        self.zip(chain[:-1])        # the parent, and so every zip above it, is now the most recently used
        fh, cost = self._nested(chain)
        self._held[chain] = (*self._zip(fh, self.name(chain)), cost)
        self._trim(chain)
        return self._held[chain][0]

    def _nested(self, chain: Chain) -> tuple[BinaryIO, int]:
        """The file of the zip that is member chain[-1] of the zip above it, and the bytes it holds in memory."""
        parent, parent_file = self._root if len(chain) == 1 else self._held[chain[:-1]][:2]
        info = parent.getinfo(chain[-1])
        if info.compress_type == ZIP_STORED and not info.flag_bits & 1:
            return _stored(parent_file, info, self.name(chain)), 0      # read in place, through its parent
        if len(chain) == 1 and self._named:
            # a deflated member that io can name: staged whole on disk, its CRC checked by io
            return open(self._io.fetch(f"{self.url}::{chain[-1]}"), "rb"), 0
        buf = BytesIO()             # deflated, and out of io's reach: inflated into memory
        with parent.open(info) as member:
            while piece := member.read(PIECE):      # zipfile checks the CRC at the member's end
                buf.write(piece)
        return buf, info.file_size

    def _trim(self, chain: Chain) -> None:
        """Let go of the zips used longest ago, each with the zips below it (which read through it), while the
        tree holds more than HELD bytes or OPEN zips; never a zip that `chain` passes through."""
        for old in list(self._held):
            if sum(cost for _, _, cost in self._held.values()) <= HELD and len(self._held) <= OPEN:
                return
            if old in self._held and old != chain[:len(old)]:
                for c in [c for c in self._held if c[:len(old)] == old]:
                    del self._held[c]

    def walk(self, literal: str | None = None) -> Iterator[tuple[Chain, str]]:
        """(chain, member name) of every file below the url's zip that is not a macOS entry. A member whose name
        ends in .zip is a nested zip, not a file, and is walked; with `literal`, only where a chained path that
        starts with it can lie."""
        def below(chain: Chain) -> Iterator[tuple[Chain, str]]:
            if len(chain) > DEPTH:
                raise ValueError(f"{self.name(chain)}: more than {DEPTH} zips nested in one another")
            names = self.zip(chain).namelist()      # taken first: the walk below may let go of this zip
            for name in names:
                if name.endswith("/") or _macos(name):
                    continue
                if not name.lower().endswith(".zip"):
                    yield chain, name
                    continue
                inner = _path(chain, name) + "::"
                if literal is None or inner.startswith(literal) or literal.startswith(inner):
                    yield from below((*chain, name))
        yield from below(())

    def offers(self) -> str:
        """What the tree offers a glob: the folders of every zip in it, as chained paths, with the number of
        files of each extension."""
        found: dict[str, Counter] = {}
        chains: set[Chain] = set()
        for chain, name in self.walk():
            chains.add(chain)
            folder, _, file = name.rpartition("/")
            ext = "." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"
            found.setdefault(_path(chain, folder + "/" if folder else ""), Counter())[ext] += 1
        if not found:
            return "no file (macOS entries and folders left out)"
        total: Counter = sum(found.values(), Counter())
        lines = [f"'{d or '(top level)'}' ({', '.join(f'{c} {e}' for e, c in found[d].most_common(4))})"
                 for d in sorted(found)[:LISTED]]
        return (f"{', '.join(f'{c} {e}' for e, c in total.most_common(6))} in {len(found)} folders of "
                f"{len(chains)} zips, nested up to {max(len(c) for c in chains)} deep below the url's zip; as "
                "chained paths (macOS entries left out): " + "; ".join(lines)
                + (f"; and {len(found) - LISTED} more folders" if len(found) > LISTED else ""))


def _stored(base: BinaryIO, info: ZipInfo, name: str) -> _Window:
    """The bytes of a stored member of the zip in `base`, found through the member's local header."""
    base.seek(info.header_offset)
    head = base.read(30)
    if len(head) != 30 or head[:4] != b"PK\x03\x04":
        raise ValueError(f"{name}: its zip has no local header where the directory says it is")
    name_len, extra_len = struct.unpack("<HH", head[26:30])
    return _Window(base, info.header_offset + 30 + name_len + extra_len, info.compress_size)


File = tuple[_Tree, Chain, str]     # (the url's tree, the nested zips down to the file, member name): one z plane


def _name(f: File) -> str:
    return f[0].name(f[1], f[2])


def _jpeg_header(data: bytes) -> tuple[int, int, int, int] | None:
    """(height, width, bits per sample, samples) from the frame header (SOFn) of the JPEG whose first bytes are
    `data`, or None when the frame header lies past them."""
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            raise ValueError("no marker where one is due")
        marker = data[i + 1]
        if marker == 0xFF:                                      # a fill byte before a marker
            i += 1
        elif marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:  # markers without a segment
            i += 2
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):   # SOFn: length, precision, Y, X, Nf
            if i + 10 > len(data):
                return None
            bits, height, width, samples = struct.unpack(">BHHB", data[i + 4:i + 10])
            return height, width, bits, samples
        elif marker in (0xD9, 0xDA):
            raise ValueError("image data before any frame header")
        else:
            i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return None


def _header(f: File) -> tuple[int, int, int]:
    """(height, width, samples) of file `f` from its header: the first bytes of the member are inflated, not
    the member. Raises on a file `read` would refuse."""
    with f[0].zip(f[1]).open(f[2]) as member:
        data = member.read(HEAD)        # a JPEG's frame header follows its metadata segments
        if data[:3] != JPEG:
            raise ValueError(f"{_name(f)} is not a JPEG (starts {data[:8]!r}); params.glob must match the "
                             "JPEG files of the array and nothing else")
        try:
            found = _jpeg_header(data)
            if found is None:           # metadata (EXIF, a colour profile, a thumbnail) longer than HEAD
                found = _jpeg_header(data + member.read())
        except ValueError as e:
            raise ValueError(f"{_name(f)}: not a readable JPEG header ({e})") from None
    if found is None:
        raise ValueError(f"{_name(f)}: a JPEG without a frame header")
    height, width, bits, samples = found
    if bits != 8 or samples not in (1, 3):
        raise ValueError(f"{_name(f)}: a JPEG of {samples} samples per pixel and {bits} bits per sample; this "
                         "snippet reads 8-bit JPEGs of three samples (colour) or one (grey)")
    return height, width, samples


def _decode(data: bytes, name: str) -> np.ndarray:
    """The JPEG in `data` as uint8 (Y, X, 3) RGB."""
    if data[:3] != JPEG:
        raise ValueError(f"{name} is not a JPEG (starts {data[:8]!r}); params.glob must match the JPEG files "
                         "of the array and nothing else")
    a = np.asarray(imagecodecs.jpeg_decode(data))
    if a.dtype != np.uint8 or a.ndim not in (2, 3) or (a.ndim == 3 and a.shape[2] != 3):
        raise ValueError(f"{name}: the JPEG decoded as {a.dtype} {a.shape}; this snippet reads 8-bit grey "
                         "(Y, X) and three-sample (Y, X, 3) pictures only")
    if a.ndim == 2:                     # grey: the same value in R, G and B
        a = np.repeat(a[:, :, None], 3, axis=2)
    return a


class _Canvas:
    access = "plane"            # one file per z plane: any y/x region costs decoding that whole picture
    voxel_size_nm = None        # a JPEG's JFIF density is a print size, not a pixel size
    axes = "zcyx"
    dtype = np.dtype(np.uint8)

    def __init__(self, files: list[File], canvas: tuple[int, int]):
        self._files = files
        self._canvas = canvas
        self._plane_shape = (3, *canvas)
        self.shape = (len(files), *self._plane_shape)
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: its c planes share it

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "cyx")      # within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self._plane_shape, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k as (3, Y, X): picture k in the centre of a canvas of zeros."""
        if self._last is None or self._last[0] != k:
            f = self._files[k]
            img = _decode(f[0].zip(f[1]).read(f[2]), _name(f))      # zipfile inflates it and checks its CRC
            (h, w), (H, W) = img.shape[:2], self._canvas
            if h > H or w > W:
                raise ValueError(f"{_name(f)}: the picture is {h}x{w} (height x width), larger than "
                                 f"params.canvas {H}x{W}; nothing is cropped, so give a canvas that holds the "
                                 "largest picture of the array (leave params.canvas out and open reads every "
                                 "file's header and names it)")
            y, x = (H - h) // 2, (W - w) // 2
            plane = np.zeros(self._plane_shape, self.dtype)
            plane[:, y:y + h, x:x + w] = np.moveaxis(img, 2, 0)
            self._last = (k, plane)
        return self._last[1]


def _measured(files: list[File]) -> str:
    """What the files offer `canvas`: the largest height and the largest width among their headers."""
    heads = [_header(f) for f in files]
    sizes = [h[:2] for h in heads]
    tall, wide = max(range(len(files)), key=lambda k: sizes[k][0]), max(range(len(files)), key=lambda k: sizes[k][1])
    low, narrow = min(s[0] for s in sizes), min(s[1] for s in sizes)
    grey = sum(h[2] == 1 for h in heads)
    return (f"the {len(files)} files matched are {low} to {sizes[tall][0]} high and {narrow} to {sizes[wide][1]} "
            f"wide ({len(set(sizes))} different sizes; the highest is {_name(files[tall])}, "
            f"{sizes[tall][0]}x{sizes[tall][1]}, the widest {_name(files[wide])}, "
            f"{sizes[wide][0]}x{sizes[wide][1]}; {len(files) - grey} colour and {grey} grey), "
            f"so the canvas that holds them all is [{sizes[tall][0]}, {sizes[wide][1]}]")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    glob, canvas = src.params.get("glob"), src.params.get("canvas")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError("params.glob must be a pattern over the chained paths below the url's zip, such as "
                         f"'*.zip::*.zip::*.jpg', got {glob!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    for url in src.urls:
        if url.count("::", _where(url)) > 1:
            raise ValueError(f"{url}: a url names one zip, plain or as '<outer zip url>::<member zip>' (at most "
                             "one '::'); the zips nested in it are walked, and the rest of the chain goes in "
                             "params.glob, a pattern over '<member zip>::...::<file>'")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    # nested zips are walked only where the pattern's start, up to its first wildcard, lets a match lie
    literal = glob[:min((glob.find(ch) for ch in GLOB_CHARS if ch in glob), default=len(glob))] if glob else ""
    files: list[File] = []
    for url in urls:
        tree = _Tree(url, io)
        found = sorted((_path(chain, name), chain, name) for chain, name in tree.walk(literal)
                       if fnmatchcase(_path(chain, name), glob)) if glob else []
        if not found:
            what = f"no file below {url} matches {glob!r}" if glob else "params.glob is missing"
            raise ValueError(f"{what}; give params.glob an fnmatch pattern over the chained path of the pictures "
                             "below the url's zip, '<member zip>::<member zip>::<folder>/<file>' ('*' also "
                             "crosses '/' and '::'), such as '*.jpg' for every depth or '*.zip::*.zip::*.jpg' "
                             f"for two nested zips or more. {url} holds: {tree.offers()}")
        files += [(tree, chain, name) for _, chain, name in found]
    if canvas is None:
        raise ValueError(f"params.canvas is missing: {_measured(files)}. Give that as params.canvas; open then "
                         "reads no picture")
    return _Canvas(files, (canvas[0], canvas[1]))
