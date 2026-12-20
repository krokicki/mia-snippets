"""RGB PNG images that are members of a zip split into parts (`name.z01`, `name.z02`, ..., `name.zip`), and the
shapes drawn on them, one XML per image in a second zip of one part. One array is the images (`params.read:
image`, `zcyx`, c = red, green, blue) and one the shapes of the chosen classes filled with their item numbers
(`params.read: label`, `zyx`, uint16, 0 where no shape is), with the same files as z planes in the same order.

The urls are the parts of the images' zip in order, the `.zip` that ends them last, and after them the
annotations' zip. The directory of a split zip is in its last part and gives, for each member, the part its
local header is in and the offset within that part; the member's bytes run on into the next part where a part
ends. `zipfile` refuses such an archive, so the directory is parsed here, and each member is read by range from
its part(s), inflated and checked against the directory's CRC.

The XML is not Pascal VOC. Its root is `<doc>`, with `<path>` (slide, backslash, number), `<outputs><object>`
holding one `<item>` per shape, `<labeled>` and `<size>`. An item has a `<name>` (its class) and one shape:
`<bndbox>` (xmin, ymin, xmax, ymax), `<polygon>` (x1, y1, x2, y2, ...) or `<cubic_bezier>` (anchors xN, yN with
the control points xN_c1, yN_c1 before and xN_c2, yN_c2 after each).

`params.images` and `params.annotations` are member name patterns with one `*` each; an image and an XML are a
pair when the `*` parts of their names are the same, and the planes are the pairs in the natural order of that
text (`2` before `10`). `params.classes` lists the item names a label array draws.

`open_array` reads the two directories, every XML (they are small) and the start of the first image, for its
PNG header. It decodes no image.
"""
import math
import re
import struct
import zlib
from collections import Counter
from typing import BinaryIO, NamedTuple
from xml.etree import ElementTree

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

END, END64, LOCATOR64, CENTRAL, LOCAL = b"PK\x05\x06", b"PK\x06\x06", b"PK\x06\x07", b"PK\x01\x02", b"PK\x03\x04"
TAIL = 22 + 0xFFFF      # the longest end record: 22 bytes and a comment
STORED, DEFLATED = 0, 8
WINDOW = 1 << 20        # a short read takes this much with it: a run of small members is then a few reads
SHORT = 1 << 16
LISTED = 12             # folders or names an error lists
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 33           # the signature and the IHDR chunk, which is a PNG's first
COLOUR_TYPES = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
RGB = 2
READS = ("image", "label")
SHAPES = ("bndbox", "polygon", "cubic_bezier")
STEPS = 16              # straight pieces a curve between two anchors is drawn as

# number of the item in its file (from 1), class name, kind (one of SHAPES), outline as (n, 2) x and y
Shape = tuple[int, str, str, np.ndarray]
# height, width, bit depth, colour type: what a PNG's IHDR says
Header = tuple[int, int, int, int]


class _Member(NamedTuple):
    name: str
    raw_name: bytes     # as the directory stores it: the local header must repeat it
    flags: int
    method: int
    crc: int
    stored: int         # bytes in the archive
    size: int           # bytes inflated
    part: int           # index of the part the local header is in, from 0
    offset: int         # of the local header within that part


class _Zip:
    """A zip archive in one part, or split into several (`urls` in order, the part with the directory last)."""

    def __init__(self, urls: list[str], io: IO, what: str):
        self.urls, self.what, self._io = urls, what, io
        self._files: dict[int, BinaryIO] = {}
        self._sizes: dict[int, int] = {}
        self._window: tuple[int, int, bytes] = (-1, 0, b"")     # part, offset, the bytes last read ahead

    def _file(self, part: int) -> BinaryIO:
        if part not in self._files:
            try:
                self._files[part] = self._io.open(self.urls[part])
            except NeedsFetch:      # a server that names no length: the part is staged whole
                self._files[part] = open(self._io.fetch(self.urls[part]), "rb")
        return self._files[part]

    def _length(self, part: int) -> int:
        if part not in self._sizes:
            self._sizes[part] = self._file(part).seek(0, 2)
        return self._sizes[part]

    def _read(self, part: int, offset: int, count: int) -> bytes:
        try:
            f = self._file(part)
            f.seek(offset)
            return f.read(count)
        except NeedsFetch:          # a server that ignores Range: the part is staged whole
            f = self._files[part] = open(self._io.fetch(self.urls[part]), "rb")
            f.seek(offset)
            return f.read(count)

    def _piece(self, part: int, offset: int, count: int) -> bytes:
        """`count` bytes of one part. A short read is answered from the window read with the one before it, or
        reads a window itself."""
        if count > SHORT:
            return self._read(part, offset, count)
        held, start, data = self._window
        if held != part or offset < start or offset + count > start + len(data):
            data = self._read(part, offset, min(WINDOW, self._length(part) - offset))
            self._window = (part, offset, data)
            start = offset
        return data[offset - start:offset - start + count]

    def at(self, part: int, offset: int, count: int) -> bytes:
        """`count` bytes from `offset` of part `part`, running on into the parts after it."""
        out = bytearray()
        while count:
            if part >= len(self.urls):
                raise ValueError(f"{self.what}: its directory names bytes past the end of its last part "
                                 f"({self.urls[-1]}); the urls must be the archive's parts, complete and in order")
            length = self._length(part)
            if offset >= length:
                part, offset = part + 1, offset - length
                continue
            data = self._piece(part, offset, min(count, length - offset))
            if not data:
                raise OSError(f"{self.urls[part]}: no bytes at {offset} of {length}")
            out += data
            offset, count = offset + len(data), count - len(data)
        return bytes(out)

    def _parts(self, parts: int) -> None:
        """Raises unless the archive is in as many parts as there are urls for it."""
        if parts != len(self.urls):
            raise ValueError(
                f"{self.urls[-1]} is part {parts} of {self.what}, which is split into {parts} parts, and "
                f"{len(self.urls)} {'url was' if len(self.urls) == 1 else 'urls were'} given for it. Give all "
                f"{parts} in order: the files beside it named .z01 to .z{parts - 1:02d}, then this one")

    def members(self) -> dict[str, _Member]:
        """The archive's files by name, from the directory at the end of its last part."""
        last = len(self.urls) - 1
        length = self._length(last)
        tail = self.at(last, max(0, length - TAIL), min(length, TAIL))
        i = tail.rfind(END)
        while i >= 0 and (i + 22 > len(tail) or i + 22 + struct.unpack_from("<H", tail, i + 20)[0] != len(tail)):
            i = tail.rfind(END, 0, i)
        if i < 0:
            raise ValueError(f"{self.urls[last]} does not end with a zip's end record, so it is not the zip that "
                             f"{self.what} is, or not the last part of it: a split zip's parts are named .z01, "
                             ".z02, ... and the .zip, which holds the directory and comes last in the urls")
        this, first, _, count, size, offset = struct.unpack_from("<4H2L", tail, i + 4)
        wide = i >= 20 and tail[i - 20:i - 16] == LOCATOR64     # more than 65535 members, or 4 GiB: zip64 records
        self._parts(struct.unpack_from("<L", tail, i - 4)[0] if wide else this + 1)
        if wide:
            part64, offset64 = struct.unpack_from("<LQ", tail, i - 16)
            record = self.at(part64, offset64, 56)
            if record[:4] != END64:
                raise ValueError(f"{self.what}: no zip64 end record at byte {offset64} of part {part64 + 1} of "
                                 f"{len(self.urls)}; the urls must be the archive's parts, complete and in order")
            this, first, _, count, size, offset = struct.unpack_from("<2L4Q", record, 16)
            self._parts(this + 1)
        directory = self.at(first, offset, size)
        found: dict[str, _Member] = {}
        at = 0
        for _ in range(count):
            if directory[at:at + 4] != CENTRAL or at + 46 > len(directory):
                raise ValueError(f"{self.what}: its directory is damaged at byte {at} of {len(directory)}; the "
                                 "urls must be the archive's parts, complete and in order")
            (flags, method, _, _, crc, stored, inflated, n_name, n_extra, n_comment, part, _, _,
             where) = struct.unpack_from("<4H3L5H2L", directory, at + 8)
            raw_name = directory[at + 46:at + 46 + n_name]
            extra = directory[at + 46 + n_name:at + 46 + n_name + n_extra]
            at += 46 + n_name + n_extra + n_comment
            wide = _zip64_field(extra)      # the values that do not fit their fields, in this order
            if inflated == 0xFFFFFFFF:
                inflated, wide = struct.unpack_from("<Q", wide)[0], wide[8:]
            if stored == 0xFFFFFFFF:
                stored, wide = struct.unpack_from("<Q", wide)[0], wide[8:]
            if where == 0xFFFFFFFF:
                where, wide = struct.unpack_from("<Q", wide)[0], wide[8:]
            if part == 0xFFFF:
                part = struct.unpack_from("<L", wide)[0]
            name = raw_name.decode("utf-8" if flags & 0x800 else "cp437")
            found[name] = _Member(name, raw_name, flags, method, crc, stored, inflated, part, where)
        return found

    def _data(self, m: _Member, count: int | None) -> bytes:
        """The member's bytes as the archive stores them: all of them, or no more than the first `count`."""
        name = f"{self.what} member {m.name}"
        if m.flags & 1:
            raise ValueError(f"{name} is encrypted")
        if m.method not in (STORED, DEFLATED):
            raise ValueError(f"{name} is compressed by method {m.method}; this snippet reads stored and deflated "
                             "members")
        order = "; the urls must be the archive's parts, complete and in order"
        head = self.at(m.part, m.offset, 30)
        if head[:4] != LOCAL:
            raise ValueError(f"{name}: no local header at byte {m.offset} of part {m.part + 1} "
                             f"({self.urls[m.part]}){order}")
        n_name, n_extra = struct.unpack_from("<2H", head, 26)
        body = self.at(m.part, m.offset + 30, n_name + n_extra + (m.stored if count is None else min(m.stored, count)))
        if body[:n_name] != m.raw_name:
            raise ValueError(f"{name}: the header at byte {m.offset} of part {m.part + 1} ({self.urls[m.part]}) "
                             f"is that of {body[:n_name]!r}{order}")
        return body[n_name + n_extra:]

    def start(self, m: _Member, count: int) -> bytes:
        """The first `count` bytes of the member, inflated: a file's header, for which no more is fetched than
        the read around the member's own header holds. Nothing is checked against the CRC."""
        data = self._data(m, 4 * count + 1024)
        if m.method == DEFLATED:
            try:
                data = zlib.decompressobj(-15).decompress(data, count)
            except zlib.error as e:
                raise ValueError(f"{self.what} member {m.name}: its bytes do not inflate ({e}); the urls must be "
                                 "the archive's parts, complete and in order") from None
        return data[:count]

    def read(self, m: _Member) -> bytes:
        """The member's bytes, inflated, with their length and CRC checked against the directory."""
        name = f"{self.what} member {m.name}"
        order = "; the urls must be the archive's parts, complete and in order"
        data = self._data(m, None)
        if m.method == DEFLATED:
            inflate = zlib.decompressobj(-15)
            try:
                data = inflate.decompress(data, m.size + 1)     # no further than its stated size
            except zlib.error as e:
                raise ValueError(f"{name}: its bytes do not inflate ({e}){order}") from None
        if len(data) != m.size or zlib.crc32(data) != m.crc:
            raise ValueError(f"{name}: {len(data)} bytes with CRC {zlib.crc32(data):08x}, where the directory "
                             f"says {m.size} bytes with CRC {m.crc:08x}{order}")
        return data


def _zip64_field(extra: bytes) -> bytes:
    """The data of the zip64 field (id 1) among a directory entry's extra fields, or nothing."""
    at = 0
    while at + 4 <= len(extra):
        kind, length = struct.unpack_from("<2H", extra, at)
        if kind == 1:
            return extra[at + 4:at + 4 + length]
        at += 4 + length
    return b""


def _png_header(data: bytes, name: str) -> Header:
    """(height, width, bit depth, colour type) from a PNG's IHDR; nothing is decoded."""
    if data[:8] != PNG_MAGIC:
        raise ValueError(f"{name} is not a PNG (starts {data[:8]!r})")
    if len(data) < PNG_HEAD or data[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk at its start")
    nx, ny, depth, colour = struct.unpack_from(">2L2B", data, 16)
    return ny, nx, depth, colour


def _kind(header: Header) -> str:
    ny, nx, depth, colour = header
    return f"{ny}x{nx} (height x width), {depth}-bit {COLOUR_TYPES.get(colour, f'colour type {colour}')}"


class _Problems:
    """What is wrong with the XMLs, gathered over all of them: each kind with the files that have it."""

    def __init__(self) -> None:
        self.found: dict[str, list[str]] = {}

    def add(self, kind: str, name: str) -> None:
        files = self.found.setdefault(kind, [])
        if not files or files[-1] != name:
            files.append(name)

    def text(self) -> str:
        return "; ".join(f"{kind}: {len(files)} file{'' if len(files) == 1 else 's'} ({_some(files)})"
                         for kind, files in self.found.items())


class _Doc(NamedTuple):
    size: tuple[int, int, int] | None       # height, width, depth as <size> gives them
    shapes: list[Shape]


def _number(node: ElementTree.Element, tag: str) -> float | None:
    try:
        value = float(node.findtext(tag) or "")
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _outline(shape: ElementTree.Element) -> np.ndarray | None:
    """The closed outline of an item's shape as (n, 2) x and y, or None where a coordinate is missing or no
    number."""
    def points(suffix: str = "") -> list[tuple[float, float]] | None:
        found: list[tuple[float, float]] = []
        while True:
            n = len(found) + 1
            x, y = _number(shape, f"x{n}{suffix}"), _number(shape, f"y{n}{suffix}")
            if x is None or y is None:
                break
            found.append((x, y))
        # every xN and yN of this kind is one of the run from 1: a gap or a text that is no number is refused
        tags = sum(1 for node in shape if re.fullmatch(rf"[xy]\d+{suffix}", node.tag))
        return found if found and tags == 2 * len(found) else None

    if shape.tag == "bndbox":
        x0, y0, x1, y1 = (_number(shape, tag) for tag in ("xmin", "ymin", "xmax", "ymax"))
        if x0 is None or y0 is None or x1 is None or y1 is None:
            return None
        return np.array([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], float)
    anchors = points()
    if anchors is None:
        return None
    if shape.tag == "polygon":
        return np.array(anchors, float)
    before, after = points("_c1"), points("_c2")
    if before is None or after is None or not len(before) == len(after) == len(anchors):
        return None
    t = (np.arange(STEPS) / STEPS)[:, None]
    pieces = []
    for i in range(len(anchors)):       # from each anchor to the next, and from the last back to the first
        j = (i + 1) % len(anchors)
        p0, p1, p2, p3 = (np.array(p, float) for p in (anchors[i], after[i], before[j], anchors[j]))
        pieces.append((1 - t) ** 3 * p0 + 3 * (1 - t) ** 2 * t * p1 + 3 * (1 - t) * t ** 2 * p2 + t ** 3 * p3)
    return np.concatenate(pieces)


def _doc(data: bytes, name: str, stem: str, problems: _Problems) -> _Doc:
    """One annotation file: its <size> and its items in file order. What does not fit the format goes to
    `problems` under the file's name."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{name}: XML with a DOCTYPE or entity declaration is refused")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{name}: not an XML file ({e})") from None
    if root.tag != "doc":
        problems.add(f"the root element is <{root.tag}>, not <doc>", name)
        return _Doc(None, [])
    if (root.findtext("labeled") or "").strip() != "true":
        problems.add(f"<labeled> is {root.findtext('labeled')!r}, not 'true'", name)
    # <path> is the file the annotator had: its folder (the slide) and number, or its name, must be the member's
    path = [p for p in re.split(r"[\\/]", (root.findtext("path") or "").strip()) if p]
    last = path[-1].rpartition(".")[0] or path[-1] if path else ""
    if stem not in (last, f"{path[-2]}_{last}" if len(path) > 1 else last):
        problems.add("<path> names another file than the XML's own name", name)
    size = root.find("size")
    hwd = [_number(size, tag) for tag in ("height", "width", "depth")] if size is not None else [None]
    if any(n is None or n <= 0 or not n.is_integer() for n in hwd):
        problems.add("<size> is missing or its <height>, <width>, <depth> are not whole numbers", name)
    objects = root.findall("outputs/object")
    if len(root.findall("outputs")) > 1 or len(objects) > 1:
        problems.add("more than one <outputs> or <object>", name)
    shapes: list[Shape] = []
    for number, item in enumerate((i for o in objects for i in o.findall("item")), 1):
        label = (item.findtext("name") or "").strip()
        if not label:
            problems.add("an <item> without a <name>", name)
        kinds = [node for node in item if node.tag != "name"]
        if len(kinds) != 1 or kinds[0].tag not in SHAPES:
            problems.add(f"an <item> that holds {' and '.join(f'<{k.tag}>' for k in kinds) or 'no shape'}, not "
                         f"one of {', '.join(f'<{s}>' for s in SHAPES)}", name)
            continue
        outline = _outline(kinds[0])
        if outline is None:
            problems.add(f"a <{kinds[0].tag}> with a coordinate that is missing or not a number", name)
            continue
        shapes.append((number, label, kinds[0].tag, outline))
    return _Doc(None if any(n is None for n in hwd) else (int(hwd[0]), int(hwd[1]), int(hwd[2])), shapes)


def _fill(outline: np.ndarray, ny: int, nx: int) -> tuple[int, int, np.ndarray] | None:
    """The pixels of an ny x nx image that lie in a closed outline, as (first row, first column, mask), or None
    where there are none. Pixel (row, column) is the square from (column, row) to (column + 1, row + 1) in the
    outline's x and y, and it is in when its centre is: crossed an odd number of times from the left (even-odd,
    so a part that an outline goes round twice is out). A centre on an outline's left or top edge is in, one on
    its right or bottom edge out, so a box of whole numbers fills rows ymin to ymax - 1 and columns xmin to
    xmax - 1."""
    x, y = outline[:, 0], outline[:, 1]
    r0, r1 = max(0, math.ceil(y.min() - 0.5)), min(ny, math.ceil(y.max() - 0.5))
    c0, c1 = max(0, math.ceil(x.min() - 0.5)), min(nx, math.ceil(x.max() - 0.5))
    if r0 >= r1 or c0 >= c1:
        return None
    centre = np.arange(r0, r1) + 0.5
    xb, yb = np.roll(x, -1), np.roll(y, -1)             # each edge runs from (x, y) to (xb, yb)
    rows, edges = np.nonzero((y[None, :] <= centre[:, None]) != (yb[None, :] <= centre[:, None]))
    cross = x[edges] + (centre[rows] - y[edges]) * (xb[edges] - x[edges]) / (yb[edges] - y[edges])
    # a crossing changes in to out, or out to in, from the first pixel whose centre is at it or right of it
    first = np.clip(np.ceil(cross - 0.5).astype(np.int64) - c0, 0, c1 - c0)
    changes = np.zeros((r1 - r0, c1 - c0 + 1), np.int32)
    np.add.at(changes, (rows, first), 1)
    mask = (np.cumsum(changes[:, :-1], axis=1) & 1).astype(bool)
    return (r0, c0, mask) if mask.any() else None


class _Stack:
    """One file per z plane."""
    access = "plane"            # any y/x region of a plane costs its whole file
    voxel_size_nm = None        # a PNG's pHYs is a print density, and the XML has none

    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self) -> None:
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: an image's c planes share it

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _plane(self, k: int) -> np.ndarray:
        last = self._last
        if last is None or last[0] != k:
            last = self._last = (k, self._build(k))
        return last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[z])[idx].copy()     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(self.shape[0])[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)


class _Images(_Stack):
    """The PNGs, (3, Y, X) per plane, c = red, green, blue."""

    def __init__(self, archive: _Zip, members: list[_Member], header: Header):
        super().__init__()
        self._zip, self._members, self._header = archive, members, header
        ny, nx, depth, _ = header
        self.axes = "zcyx"
        self.shape = (len(members), 3, ny, nx)
        self.dtype = np.dtype(np.uint8 if depth == 8 else np.uint16)

    def _build(self, k: int) -> np.ndarray:
        name = f"{self._zip.what} member {self._members[k].name}"
        data = self._zip.read(self._members[k])
        header = _png_header(data, name)
        if header != self._header:
            raise ValueError(f"{name} is {_kind(header)}, and the first plane, {self._members[0].name}, is "
                             f"{_kind(self._header)}, which is also every XML's <size>; all planes of one array "
                             "must be alike")
        img = np.asarray(imagecodecs.png_decode(data))
        if img.dtype != self.dtype or img.shape != (*self.shape[2:], 3):
            # e.g. a tRNS chunk, which the decoder turns into an alpha sample the IHDR does not announce
            raise ValueError(f"{name}: decoded as {img.dtype} {img.shape}, not the {self.dtype} "
                             f"{(*self.shape[2:], 3)} its header announces (a transparency chunk?); this snippet "
                             "reads plain RGB PNGs only")
        return np.ascontiguousarray(np.moveaxis(img, 2, 0))


class _Labels(_Stack):
    """The shapes of each XML painted on its plane: uint16, 0 where no shape is."""

    def __init__(self, shapes: list[list[Shape]], size: tuple[int, int]):
        super().__init__()
        self._shapes = shapes
        self.axes = "zyx"
        self.shape = (len(shapes), *size)
        self.dtype = np.dtype(np.uint16)

    def _build(self, k: int) -> np.ndarray:
        """Each shape filled with the number of its item in the file, those of most pixels first, so the smaller
        of two shapes that overlap is on top; of two of one size the later item is."""
        plane = np.zeros(self.shape[1:], self.dtype)
        filled = [(number, _fill(outline, *self.shape[1:])) for number, _, _, outline in self._shapes[k]]
        drawn = [(number, at) for number, at in filled if at is not None]
        for number, (r0, c0, mask) in sorted(drawn, key=lambda d: -int(d[1][2].sum())):
            plane[r0:r0 + mask.shape[0], c0:c0 + mask.shape[1]][mask] = number
        return plane


def _folders(members: dict[str, _Member]) -> str:
    """What a zip offers a pattern: its folders, each with the number of files of each extension and one name."""
    found: dict[str, tuple[Counter, str]] = {}
    for n in members:
        if not n.endswith("/"):
            folder, _, file = n.rpartition("/")
            found.setdefault(folder + "/" if folder else "(top level)", (Counter(), file))[0][
                "." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"] += 1
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), -sum(found[d][0].values()), d))
    lines = [f"{d} ({', '.join(f'{c} {e}' for e, c in found[d][0].most_common(4))}, e.g. {found[d][1]})"
             for d in order[:LISTED]]
    return "; ".join(lines) + (f"; and {len(order) - LISTED} more folders" if len(order) > LISTED else "")


def _some(names: list[str]) -> str:
    return ", ".join(names[:LISTED]) + (f" and {len(names) - LISTED} more" if len(names) > LISTED else "")


def _matches(archive: _Zip, param: str, pattern: object) -> dict[str, _Member]:
    """The members `pattern` matches, by the text its `*` stands for (the key that pairs them)."""
    example = "'JPEGImages/*.png'" if param == "images" else "'anno_copy/*.xml'"
    members = archive.members()
    if pattern is None:
        raise ValueError(f"params.{param} is missing: a member name pattern with one `*`, such as {example}. "
                         f"{archive.what} ({archive.urls[-1]}) holds: {_folders(members)}")
    if not isinstance(pattern, str) or pattern.count("*") != 1 or "?" in pattern or "[" in pattern:
        raise ValueError(f"params.{param} must be a member name pattern with exactly one `*` and no other "
                         f"wildcard, such as {example}, got {pattern!r}: the text the `*` stands for is what pairs "
                         "an image with its XML")
    head, tail = pattern.split("*")
    found: dict[str, _Member] = {}
    for n, m in members.items():
        if n.endswith("/") or len(n) < len(head) + len(tail) or not (n.startswith(head) and n.endswith(tail)):
            continue
        key = n[len(head):len(n) - len(tail)]
        if "/" not in key:          # the `*` stays inside one folder
            found[key] = m
    if not found:
        raise ValueError(f"no member of {archive.what} ({archive.urls[-1]}) matches params.{param} {pattern!r} "
                         f"(its `*` does not cross `/`). It holds: {_folders(members)}")
    return found


def _natural(key: str) -> list[int | str]:
    """A sort key that puts `2` before `10`: the runs of digits in `key` compare as numbers."""
    return [int(t) if i % 2 else t for i, t in enumerate(re.split(r"(\d+)", key))]


def _classes(docs: list[_Doc]) -> str:
    """What the XMLs offer `params.classes`: each item name with its items, its files and its kinds of shape."""
    items: Counter[str] = Counter()
    files: Counter[str] = Counter()
    kinds: dict[str, Counter[str]] = {}
    for doc in docs:
        for label in {label for _, label, _, _ in doc.shapes}:
            files[label] += 1
        for _, label, kind, _ in doc.shapes:
            items[label] += 1
            kinds.setdefault(label, Counter())[kind] += 1
    if not items:
        return "the XMLs hold no item"
    return "; ".join(f"{label!r} ({n} item{'' if n == 1 else 's'} in {files[label]} "
                     f"file{'' if files[label] == 1 else 's'}: "
                     f"{', '.join(f'{c} {kind}' for kind, c in kinds[label].most_common())})"
                     for label, n in items.most_common())


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    read, classes = params.get("read"), params.get("classes")
    if read not in READS:
        raise ValueError("params.read must be 'image' (the PNG images, zcyx, c = red, green, blue) or 'label' "
                         f"(the shapes of their XMLs filled with their item numbers, zyx), got {read!r}")
    urls = list(src.urls)
    if len(urls) < 2 or len(set(urls)) != len(urls) or any("::" in u.partition("://")[2] for u in urls):
        raise ValueError("the urls must be the parts of the images' zip in order (for a split zip the files "
                         "named .z01, .z02, ... and last the .zip that ends them; for a zip of one part that zip) "
                         "and after them the annotations' zip, each once and none with a `::member` part: the "
                         f"members are chosen by params.images and params.annotations. Got {urls}")
    if read == "image" and classes is not None:
        raise ValueError("params.classes is given with read: image; it chooses the shapes of a label array "
                         "(read: label), so drop it here")
    pictures, notes = _Zip(urls[:-1], io, "the images' zip"), _Zip(urls[-1:], io, "the annotations' zip")
    images, xmls = (_matches(pictures, "images", params.get("images")),
                    _matches(notes, "annotations", params.get("annotations")))
    alone = (sorted((images[k].name for k in images.keys() - xmls.keys()), key=_natural)
             + sorted((xmls[k].name for k in xmls.keys() - images.keys()), key=_natural))
    if alone:
        raise ValueError(f"{len(alone)} of the {len(images)} images and {len(xmls)} XMLs matched have no partner "
                         f"whose `*` part is the same: {_some(alone)}. Give patterns that match the pairs only")
    order = sorted(images, key=_natural)

    first = f"{pictures.what} member {images[order[0]].name}"
    header = _png_header(pictures.start(images[order[0]], PNG_HEAD), first)
    if header[3] != RGB or header[2] not in (8, 16):
        raise ValueError(f"{first} is {_kind(header)}; this snippet reads 8- and 16-bit RGB PNGs only (no grey, "
                         "no palette, no alpha)")

    # every XML, in the order the zip stores them (a run of small members is a few reads)
    problems = _Problems()
    docs: dict[str, _Doc] = {}
    for k in sorted(order, key=lambda k: (xmls[k].part, xmls[k].offset)):
        docs[k] = _doc(notes.read(xmls[k]), xmls[k].name, k, problems)
    if problems.found:
        raise ValueError(f"the XMLs matched by params.annotations {params.get('annotations')!r} are not all what "
                         f"this snippet reads. {problems.text()}")
    sizes = Counter(docs[k].size for k in order)
    if set(sizes) != {(header[0], header[1], 3)}:
        raise ValueError(
            f"the <size> of the XMLs is not everywhere that of the first image, {first}, which is {_kind(header)} "
            "with 3 samples; the shapes are placed by <size> and all planes of one array have one shape. <size> "
            "as height x width x depth: "
            + "; ".join(f"{s[0]}x{s[1]}x{s[2]} in {n} file{'' if n == 1 else 's'} (e.g. "
                        f"{xmls[next(k for k in order if docs[k].size == s)].name})" for s, n in sizes.most_common()))
    if read == "image":
        return _Images(pictures, [images[k] for k in order], header)

    offer = (f"The {len(order)} XMLs name their items (blanks around a name dropped): "
             f"{_classes([docs[k] for k in order])}")
    if not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
            and all(isinstance(c, str) and c == c.strip() and c for c in classes)):
        raise ValueError("params.classes is required with read: label: the item names whose shapes this array "
                         f"draws, a list of distinct names, got {classes!r}. {offer}")
    used = {label for k in order for _, label, _, _ in docs[k].shapes}
    unknown = [c for c in classes if c not in used]
    if unknown:
        raise ValueError(f"params.classes names {unknown}, which no XML uses. {offer}")
    most = max(order, key=lambda k: len(docs[k].shapes))
    if len(docs[most].shapes) > 65535:
        raise ValueError(f"{xmls[most].name}: {len(docs[most].shapes)} items in one file exceed uint16 ids")
    return _Labels([[s for s in docs[k].shapes if s[1] in classes] for k in order], header[:2])
