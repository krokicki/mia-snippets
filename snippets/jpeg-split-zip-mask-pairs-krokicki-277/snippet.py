"""Colour JPEG pictures in a zip that is split into parts (`name.z01`, `name.z02`, ..., `name.zip`), and their
binary masks, grey JPEGs in a second zip of one part, paired by member name. One array is the pictures
(`params.read: image`, `zcyx`, uint8, c = red, green, blue) and one the masks (`params.read: mask`, `zyx`, uint8,
0 or 1), with the same pairs as z planes in the same order.

The urls are the parts of the pictures' zip in order, the `.zip` that ends them last, and after them the masks'
zip. The directory of a split zip is in its last part and gives, for each member, the part its local header is
in and the offset within that part; the member's bytes run on into the next part where a part ends. `zipfile`
refuses such an archive, so the directory is parsed here, and each member is read by range from its part(s),
inflated and checked against the directory's CRC.

`params.images` and `params.masks` are member name patterns with one `*` each. A picture and a mask are a pair
when the `*` parts of their names are the same; the planes are the pairs in the natural order of that text
(`2` before `10`). A mask pixel is 1 where the JPEG's grey value is 128 or more.

`open_array` reads the two directories and the first pair's file of the kind it gives (for the shape), and
decodes nothing.
"""
import re
import struct
import zlib
from collections import Counter
from typing import BinaryIO, NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

END, END64, LOCATOR64, CENTRAL, LOCAL = b"PK\x05\x06", b"PK\x06\x06", b"PK\x06\x07", b"PK\x01\x02", b"PK\x03\x04"
TAIL = 22 + 0xFFFF      # the longest end record: 22 bytes and a comment
STORED, DEFLATED = 0, 8
JPEG = b"\xff\xd8\xff"
LISTED = 12             # folders or names an error lists
FOREGROUND = 128        # a mask pixel is 1 where its grey value is at least this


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
            data = self._read(part, offset, min(count, length - offset))
            if not data:
                raise OSError(f"{self.urls[part]}: no bytes at {offset} of {length}")
            out += data
            offset, count = offset + len(data), count - len(data)
        return bytes(out)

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
        if i >= 20 and tail[i - 20:i - 16] == LOCATOR64:     # more than 65535 members, or 4 GiB: the zip64 records
            part64, offset64 = struct.unpack_from("<LQ", tail, i - 16)
            record = self.at(part64, offset64, 56)
            if record[:4] != END64:
                raise ValueError(f"{self.what}: no zip64 end record at byte {offset64} of part {part64 + 1} of "
                                 f"{len(self.urls)}; the urls must be the archive's parts, complete and in order")
            this, first, _, count, size, offset = struct.unpack_from("<2L4Q", record, 16)
        if this + 1 != len(self.urls):
            raise ValueError(
                f"{self.urls[last]} is part {this + 1} of {self.what}, which is split into {this + 1} parts, and "
                f"{len(self.urls)} {'url was' if last == 0 else 'urls were'} given for it. Give all {this + 1} in "
                f"order: the files beside it named .z01 to .z{this:02d}, then this one")
        directory = self.at(first, offset, size)
        found: dict[str, _Member] = {}
        at = 0
        for _ in range(count):
            if directory[at:at + 4] != CENTRAL or at + 46 > len(directory):
                raise ValueError(f"{self.what}: its directory is damaged at byte {at} of {len(directory)}")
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

    def read(self, m: _Member) -> bytes:
        """The member's bytes, inflated, with their length and CRC checked against the directory."""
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
        body = self.at(m.part, m.offset + 30, n_name + n_extra + m.stored)
        if body[:n_name] != m.raw_name:
            raise ValueError(f"{name}: the header at byte {m.offset} of part {m.part + 1} ({self.urls[m.part]}) "
                             f"is that of {body[:n_name]!r}{order}")
        data = body[n_name + n_extra:]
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


def _jpeg_frame(data: bytes, name: str) -> tuple[int, int, int, int]:
    """(precision, height, width, components) from the frame header (SOFn) of the JPEG in `data`."""
    if data[:3] != JPEG:
        raise ValueError(f"{name} is not a JPEG (starts {data[:8]!r})")
    i = 2
    while i + 4 <= len(data):
        marker = data[i + 1]
        if data[i] != 0xFF or marker in (0xD9, 0xDA):       # no marker where one is due, or image data already
            break
        if marker == 0xFF:                                      # a fill byte before a marker
            i += 1
        elif marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:  # markers without a segment
            i += 2
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):   # SOFn: length, precision, Y, X, Nf
            if i + 10 > len(data):
                break
            precision, height, width, components = struct.unpack_from(">BHHB", data, i + 4)
            return precision, height, width, components
        else:
            i += 2 + struct.unpack_from(">H", data, i + 2)[0]
    raise ValueError(f"{name}: a JPEG without a readable frame header")


def _frame(data: bytes, name: str, image: bool) -> tuple[int, int]:
    """(height, width) of the JPEG in `data`; raises on one that is not the kind this array reads."""
    precision, height, width, components = _jpeg_frame(data, name)
    if precision != 8 or components != (3 if image else 1):
        raise ValueError(
            f"{name} is a JPEG of {precision} bits and {components} component{'' if components == 1 else 's'}; "
            + ("params.images names the pictures, 8-bit JPEGs of three components (colour)" if image else
               "params.masks names the masks, 8-bit JPEGs of one component (grey)"))
    return height, width


class _Planes:
    access = "plane"            # one file per z plane: any y/x region costs reading and decoding that whole file
    voxel_size_nm = None        # a JPEG's JFIF density is a print size, not a pixel size
    dtype = np.dtype(np.uint8)

    def __init__(self, archive: _Zip, members: list[_Member], image: bool):
        self._zip, self._members, self._image = archive, members, image
        self._size = _frame(archive.read(members[0]), self._name(0), image)     # every plane must have it
        self.axes = "zcyx" if image else "zyx"
        self._plane_shape = (3, *self._size) if image else self._size
        self.shape = (len(members), *self._plane_shape)
        self._last: tuple[int, np.ndarray] | None = None    # the last plane decoded: a picture's c planes share it

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])     # within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._members))[z])[idx]          # IndexError when out of range, as numpy
        planes = [self._plane(k)[idx] for k in range(len(self._members))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self._plane_shape, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _name(self, k: int) -> str:
        return f"{self._zip.what} member {self._members[k].name}"

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            data, name = self._zip.read(self._members[k]), self._name(k)
            size = _frame(data, name, self._image)
            if size != self._size:
                raise ValueError(f"{name} is {size[0]}x{size[1]} (height x width), and the first plane, "
                                 f"{self._members[0].name}, is {self._size[0]}x{self._size[1]}; all planes of one "
                                 "array must have one size")
            a = np.asarray(imagecodecs.jpeg_decode(data))
            if a.dtype != np.uint8 or a.shape != (*size, 3)[:3 if self._image else 2]:
                raise ValueError(f"{name}: decoded as {a.dtype} {a.shape}, not what its frame header says")
            self._last = (k, np.ascontiguousarray(np.moveaxis(a, 2, 0)) if self._image
                          else (a >= FOREGROUND).astype(np.uint8))
        return self._last[1]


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
    example = "'slides/A/A_*.jpg'" if param == "images" else "'masks/A_masks/A_mask_*.jpg'"
    members = archive.members()
    if pattern is None:
        raise ValueError(f"params.{param} is missing: a member name pattern with one `*`, such as {example}. "
                         f"{archive.what} ({archive.urls[-1]}) holds: {_folders(members)}")
    if not isinstance(pattern, str) or pattern.count("*") != 1 or "?" in pattern or "[" in pattern:
        raise ValueError(f"params.{param} must be a member name pattern with exactly one `*` and no other "
                         f"wildcard, such as {example}, got {pattern!r}: the text the `*` stands for is what pairs "
                         "a picture with its mask")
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


def open_array(src: Source, io: IO) -> Array:
    read = src.params.get("read")
    if read not in ("image", "mask"):
        raise ValueError(f"params.read must be 'image' (the JPEG pictures, zcyx) or 'mask' (their JPEG masks as "
                         f"0/1, zyx), got {read!r}")
    urls = list(src.urls)
    if len(urls) < 2 or len(set(urls)) != len(urls) or any("::" in u.partition("://")[2] for u in urls):
        raise ValueError("the urls must be the parts of the pictures' zip in order (for a split zip the files "
                         "named .z01, .z02, ... and last the .zip that ends them; for a zip of one part that zip) "
                         "and after them the masks' zip, each once and none with a `::member` part: the members "
                         f"are chosen by params.images and params.masks. Got {urls}")
    pictures, masks = _Zip(urls[:-1], io, "the pictures' zip"), _Zip(urls[-1:], io, "the masks' zip")
    images, labels = (_matches(pictures, "images", src.params.get("images")),
                      _matches(masks, "masks", src.params.get("masks")))
    alone = (sorted((images[k].name for k in images.keys() - labels.keys()), key=_natural)
             + sorted((labels[k].name for k in labels.keys() - images.keys()), key=_natural))
    if alone:
        raise ValueError(f"{len(alone)} of the {len(images)} pictures and {len(labels)} masks matched have no "
                         f"partner whose `*` part is the same: {_some(alone)}. Give patterns that match the pairs "
                         "only")
    chosen = images if read == "image" else labels
    return _Planes(pictures if read == "image" else masks, [chosen[k] for k in sorted(chosen, key=_natural)],
                   read == "image")
