"""A stack of single-frame grey DICOM files, one file per z plane, as one zyx array of the stored values.

The files are zip members or an HTTP directory's files chosen by glob, or plain urls; the planes are in the order
of the urls, a glob's matches by the numbers in their names. Without params the array holds the values as the
files store them, in the files' own integer dtype: the image, or a mask whose stored values are its ids. With
`values` it is a label: each listed stored value becomes its 1-based place in the list, 0 stays 0, and a pixel
holding anything else raises with what the plane holds.

`open_array` lists the files and reads the header of the first and of the last; `read` reads, of each plane it is
asked for, the header and the rows of the box (by range where the file can be read so, from the staged file where
it is a deflated zip member). The voxel size is the files' own: PixelSpacing in the plane, and across the planes
the distance between the first and the last file's ImagePositionPatient, shared among the planes between them.
Every plane read must lie where that puts it.

DICOM is parsed here (Part 10 files, implicit or explicit VR little endian, uncompressed): no DICOM package is
among the dependencies a snippet may use.
"""
import re
import struct
from typing import BinaryIO, NamedTuple

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

GLOB_CHARS = "*?["
SHOWN = 8                    # names or values quoted in an error
PREFIX = 1 << 16             # bytes of a file read for its header at first; more when the header is longer
TOLERANCE = 0.1              # of the distance between two planes: how far a plane may lie from its even place
UNDEFINED = 0xFFFFFFFF       # the length of a sequence or item that ends at a delimiter instead
ITEM, ITEM_END, SEQUENCE_END = (0xFFFE, 0xE000), (0xFFFE, 0xE00D), (0xFFFE, 0xE0DD)
TRANSFER_SYNTAX, PIXEL_DATA = (0x0002, 0x0010), (0x7FE0, 0x0010)
# transfer syntax uid -> whether its elements state their VR; both little endian with the pixels as they are
SYNTAXES = {"1.2.840.10008.1.2": False, "1.2.840.10008.1.2.1": True}
LONG_VR = {b"OB", b"OD", b"OF", b"OL", b"OV", b"OW", b"SQ", b"SV", b"UC", b"UN", b"UR", b"UT", b"UV"}   # 4-byte length
WANTED = {(0x0020, 0x0032): "ImagePositionPatient", (0x0020, 0x0037): "ImageOrientationPatient",
          (0x0028, 0x0002): "SamplesPerPixel", (0x0028, 0x0004): "PhotometricInterpretation",
          (0x0028, 0x0008): "NumberOfFrames", (0x0028, 0x0010): "Rows", (0x0028, 0x0011): "Columns",
          (0x0028, 0x0030): "PixelSpacing", (0x0028, 0x0100): "BitsAllocated",
          (0x0028, 0x0103): "PixelRepresentation"}
Region = dict[str, int | slice]


class _More(Exception):
    """The header goes on past the bytes read so far."""


class _Head(NamedTuple):
    """What one file's header says of its image."""
    rows: int
    columns: int
    dtype: np.dtype                         # of the stored values, little endian
    at: int                                 # offset of the pixel data in the file
    spacing: tuple[float, float] | None     # PixelSpacing: mm between rows (y), mm between columns (x)
    along: float | None                     # mm of the plane along the stack: its position on the planes' normal


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _file(url: str) -> str:
    """A file's own name, without the zip, the host and the folders."""
    return (_split(url)[1] or url).rsplit("/", 1)[-1]


def _natural(url: str) -> list[str | int]:
    """A sort key that compares the runs of digits in a name as numbers: img_2 before img_10."""
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", url)]


def _some(items: list, total: int | None = None) -> str:
    """The first SHOWN of a list, for an error."""
    total = len(items) if total is None else total
    return ", ".join(map(str, items[:SHOWN])) + (f", ... ({total} in all)" if total > SHOWN else "")


def _folders(io: IO, url: str) -> str:
    """What the zip of a member url holds, for an error: its folders with the number of files directly in each."""
    container, member = _split(url)
    if member is None or container.endswith("/"):
        return ""
    count: dict[str, int] = {}
    for n in io.list(container):
        if not n.endswith("/"):
            folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
            count[folder] = count.get(folder, 0) + 1
    shown = [f"{folder!r} ({n} files)" for folder, n in sorted(count.items())]
    return "; the zip has " + ", ".join(shown[:30]) + (f", ... ({len(shown)} folders)" if len(shown) > 30 else "")


def _expand(urls: tuple[str, ...], io: IO) -> list[str]:
    """The files the urls stand for, once each: the urls in the order given, a glob's matches by the numbers in
    their names. A zip glob that matches nothing says what the zip holds."""
    out: dict[str, None] = {}
    for url in urls:
        try:
            out.update(dict.fromkeys(sorted(io.expand(url), key=_natural)))
        except ValueError as e:
            if not any(ch in (_split(url)[1] or "") for ch in GLOB_CHARS):
                raise
            raise ValueError(f"{e}{_folders(io, url)}") from e
    if not out:
        raise ValueError("the binding names no urls: one DICOM file per plane, as <zip url>::<member or glob>, "
                         "<dir url>/::<glob> or plain file urls")
    return list(out)


def _element(data: bytes, pos: int, explicit: bool) -> tuple[tuple[int, int], int, int]:
    """(tag, offset of the value, length of the value) of the data element at pos. Items and delimiters (group
    FFFE) never state a VR."""
    tag = struct.unpack_from("<HH", data, pos)
    if explicit and tag[0] != 0xFFFE:
        if data[pos + 4:pos + 6] in LONG_VR:
            return tag, pos + 12, struct.unpack_from("<I", data, pos + 8)[0]
        return tag, pos + 8, struct.unpack_from("<H", data, pos + 6)[0]
    return tag, pos + 8, struct.unpack_from("<I", data, pos + 4)[0]


def _after(data: bytes, pos: int, explicit: bool, end: tuple[int, int]) -> int:
    """The offset after the delimiter `end` that closes what starts at pos: the items of a sequence of undefined
    length (SEQUENCE_END) or the elements of an item of undefined length (ITEM_END), with whatever they nest."""
    while True:
        tag, at, length = _element(data, pos, explicit)
        if tag == end:
            return at
        if length != UNDEFINED:
            pos = at + length
        else:   # in a sequence: an item of undefined length; in an item: a sequence of undefined length
            pos = _after(data, at, explicit, ITEM_END if tag == ITEM else SEQUENCE_END)


def _elements(data: bytes, total: int, where: str) -> tuple[dict[str, bytes], int, int]:
    """(the WANTED elements of the file's top level by name, offset of its pixel data, length of its pixel data),
    from the first bytes of a file of `total` bytes; `_More` when the header goes on past them. The file meta
    group (0002) is explicit VR little endian in every file and names the transfer syntax of the rest. A sequence
    is skipped whole, so the pixel data of an icon nested in one is not taken for the image's."""
    if len(data) < 132 or data[128:132] != b"DICM":
        raise ValueError(f"{where} is not a DICOM file: a DICOM (Part 10) file has 'DICM' at byte 128, this one "
                         f"has {data[128:132]!r} and starts {data[:8]!r}. Narrow the urls to the DICOM files")
    found: dict[str, bytes] = {}
    pos, syntax = 132, None
    try:
        while struct.unpack_from("<H", data, pos)[0] == 0x0002:
            tag, at, length = _element(data, pos, True)
            if at + length > len(data):
                raise struct.error
            if tag == TRANSFER_SYNTAX:
                syntax = data[at:at + length].decode("ascii", "replace").strip("\0 ")
            pos = at + length
        if syntax not in SYNTAXES:
            raise ValueError(f"{where} has the transfer syntax {syntax!r}; this snippet reads DICOM files whose "
                             "pixels are stored as they are, little endian: implicit VR (1.2.840.10008.1.2) and "
                             "explicit VR (1.2.840.10008.1.2.1). Compressed (JPEG, JPEG 2000, RLE), deflated and "
                             "big-endian files are not read")
        while True:
            tag, at, length = _element(data, pos, SYNTAXES[syntax])
            if tag == PIXEL_DATA:
                return found, at, length
            if length == UNDEFINED:
                pos = _after(data, at, SYNTAXES[syntax], SEQUENCE_END)
                continue
            if tag in WANTED:
                if at + length > len(data):
                    raise struct.error
                found[WANTED[tag]] = data[at:at + length]
            pos = at + length
    except (struct.error, RecursionError):      # an element that starts or ends past the bytes in hand
        pass
    if len(data) < total:
        raise _More
    if pos == total:
        raise ValueError(f"{where} has no pixel data (element 7FE0,0010): it is a DICOM file without an image (a "
                         "report, a structure set). Narrow the urls to the image files")
    raise ValueError(f"{where}: the DICOM data set breaks off inside an element near byte {pos} of {total}; the "
                     f"file is cut short or is not {syntax or 'DICOM'} as it says")


def _numbers(value: bytes | None, count: int) -> tuple[float, ...] | None:
    """`count` decimal numbers written as text and split by backslashes (DS), or None when the element is not
    there or is not that."""
    try:
        numbers = tuple(float(part) for part in (value or b"").decode("ascii").strip("\0 ").split("\\"))
    except ValueError:
        return None
    return numbers if len(numbers) == count and all(np.isfinite(numbers)) else None


def _head(f: BinaryIO, where: str) -> _Head:
    """The header of an open single-frame grey DICOM file, read from as few of its first bytes as hold it."""
    total, size = f.seek(0, 2), PREFIX
    while True:
        f.seek(0)
        try:
            found, at, length = _elements(f.read(min(size, total)), total, where)
            break
        except _More:
            size *= 8

    def number(name: str, default: int | None = None) -> int:
        value = found.get(name, b"")
        if name == "NumberOfFrames":        # an integer written as text (IS)
            value = value.strip(b"\0 ")
        if not value:
            if default is None:
                raise ValueError(f"{where} has no {name}; an image has one")
            return default
        if name == "NumberOfFrames":
            return int(value.decode("ascii", "replace"))
        return int.from_bytes(value[:2], "little")     # an unsigned short (US): 32 is b" \0", not an empty text

    samples, frames = number("SamplesPerPixel", 1), number("NumberOfFrames", 1)
    photometric = found.get("PhotometricInterpretation", b"").decode("ascii", "replace").strip("\0 ")
    rows, columns, bits = number("Rows"), number("Columns"), number("BitsAllocated")
    signed = number("PixelRepresentation", 0)
    if samples != 1 or photometric not in ("MONOCHROME1", "MONOCHROME2") or frames != 1:
        raise ValueError(f"{where} holds {frames} frame(s) of {samples} sample(s) per pixel, photometric "
                         f"interpretation {photometric!r}; this snippet reads single-frame grey files (one sample, "
                         "MONOCHROME1 or MONOCHROME2), one file per plane")
    if bits not in (8, 16, 32) or signed not in (0, 1) or not rows or not columns:
        raise ValueError(f"{where} is {rows} rows x {columns} columns and allocates {bits} bits per pixel with "
                         f"pixel representation {signed}; this snippet reads images of 8, 16 and 32-bit integers, "
                         "unsigned (0) or signed (1)")
    dtype = np.dtype(f"<{'i' if signed else 'u'}{bits // 8}")
    need = rows * columns * dtype.itemsize
    if length == UNDEFINED or length < need or at + need > total:
        have = "of undefined length (encapsulated)" if length == UNDEFINED else f"{length} bytes"
        whole = min(0 if length == UNDEFINED else length, max(0, total - at)) // (columns * dtype.itemsize)
        raise ValueError(f"{where} is cut short: {rows} rows x {columns} columns of {dtype.name} are {need} bytes, "
                         f"but its pixel data is {have}, {max(0, total - at)} of them in the file ({whole} whole "
                         "rows). A plane is a whole image; leave this file out of the urls (and its plane out of "
                         "the arrays paired with this one)")
    spacing, along = _numbers(found.get("PixelSpacing"), 2), None
    position, cosines = _numbers(found.get("ImagePositionPatient"), 3), _numbers(found.get("ImageOrientationPatient"), 6)
    if position is not None and cosines is not None:
        normal = np.cross(cosines[:3], cosines[3:])     # of the plane: the direction the planes are stacked along
        if np.linalg.norm(normal) > 0:
            along = float(np.dot(position, normal / np.linalg.norm(normal)))
    if spacing is not None and not all(s > 0 for s in spacing):
        spacing = None
    return _Head(rows, columns, dtype, at, spacing, along)


def _held(values: np.ndarray) -> str:
    """The values of an array with their pixel counts, the most frequent first, for an error."""
    found, counts = np.unique(values, return_counts=True)
    held = sorted(zip(found.tolist(), counts.tolist()), key=lambda vc: (-vc[1], vc[0]))
    return _some([f"{v} ({n} px)" for v, n in held])


class _Stack:
    """One DICOM file per plane, as the stored values; after `label`, as the ids of the listed values."""

    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        self._values: list[int] = []
        first, ranged = self._header(0)
        last = self._header(len(urls) - 1)[0] if len(urls) > 1 else first
        self._first = first
        self._stored = first.dtype.newbyteorder("=")
        self._plane_shape = (first.rows, first.columns)
        self.axes = "zyx" if len(urls) > 1 else "yx"
        self.shape = ((len(urls),) if len(urls) > 1 else ()) + self._plane_shape
        self.dtype = self._stored
        # a file read by range costs the rows of a box; a deflated zip member costs its whole plane
        self.access = "chunk" if ranged else "plane"
        size = dict(zip("yx", first.spacing)) if first.spacing else {}
        # mm from one plane to the next along the stack, signed; None where the files do not place themselves
        self._step: float | None = None
        if len(urls) > 1 and first.along is not None and last.along is not None and last.along != first.along:
            self._step = (last.along - first.along) / (len(urls) - 1)
            size["z"] = abs(self._step)
        self.voxel_size_nm: dict[str, float] | None = (
            {axis: round(size[axis] * 1e6, 3) for axis in self.axes if axis in size} or None)     # mm -> nm

    def label(self, values: list[int]) -> None:
        """Present each of `values` as its 1-based place in the list, 0 as 0, and refuse anything else."""
        self._values = values
        self.dtype = np.dtype("uint8" if len(values) < 256 else "uint16")

    def _open(self, z: int) -> tuple[BinaryIO, bool]:
        """(plane z's file, whether it is read by range)."""
        try:
            return self._io.open(self._urls[z]), True
        except NeedsFetch:      # a deflated member, or a server without Range: staged whole, once
            return self._io.fetch(self._urls[z]).open("rb"), False
        except KeyError as e:   # no such member: say what the zip holds, as its index spells it
            raise ValueError(f"{e.args[0] if e.args else e}{_folders(self._io, self._urls[z])}. Name members as "
                             "the zip's index lists them, or by glob") from e

    def _header(self, z: int) -> tuple[_Head, bool]:
        f, ranged = self._open(z)
        with f:
            return _head(f, self._urls[z]), ranged

    def _plane(self, z: int, ys: int | slice, xs: int | slice) -> np.ndarray:
        """The stored values of plane z in the box: only its rows are read from the file."""
        url = self._urls[z]
        f, _ = self._open(z)
        with f:
            head = _head(f, url)
            if (head.rows, head.columns, head.dtype) != (self._first.rows, self._first.columns, self._first.dtype):
                raise ValueError(f"{url} is {head.rows} rows x {head.columns} columns of {head.dtype.name}, but the "
                                 f"planes of the array are {self._first.rows} x {self._first.columns} of "
                                 f"{self._first.dtype.name}, as its first file {self._urls[0]}; an array has one "
                                 "shape and dtype. Narrow the urls to the files of one series")
            if self._step is not None:
                expected = self._first.along + z * self._step
                if head.along is None or abs(head.along - expected) > abs(self._step) * TOLERANCE:
                    raise ValueError(f"{url} is plane {z} of {len(self._urls)} by its place among the urls, which is "
                                     f"{expected:.6g} mm along the stack by the ImagePositionPatient of the first "
                                     f"and the last file ({self._first.along:.6g} mm, {self._step:.6g} mm a plane), "
                                     f"but its own puts it at {'no place' if head.along is None else f'{head.along:.6g} mm'}"
                                     ": the files are not evenly spaced planes in the order of the urls (a file "
                                     "missing, files of two series, or names that do not sort as the planes lie)")
            rows = np.arange(head.rows)[ys]     # the rows asked for, as numpy selects them
            if rows.size == 0:
                return np.broadcast_to(np.zeros((), self._stored), self._plane_shape)[ys, xs].copy()
            low, high = int(rows.min()), int(rows.max()) + 1
            row = head.columns * head.dtype.itemsize
            f.seek(head.at + low * row)
            data = f.read((high - low) * row)
        if len(data) != (high - low) * row:
            raise ValueError(f"{url}: rows {low} to {high - 1} of its pixel data are {(high - low) * row} bytes, "
                             f"{len(data)} were read; the file is cut short")
        block = np.frombuffer(data, head.dtype).reshape(high - low, head.columns)
        return block[rows - low][..., xs].astype(self._stored, copy=False)

    def held(self, z: int) -> str:
        """What the whole of plane z holds, for an error."""
        return f"plane {z} ({_file(self._urls[z])}) holds {_held(self._plane(z, slice(None), slice(None)))}"

    def _ids(self, z: int, stored: np.ndarray) -> np.ndarray:
        """The label of a box of plane z: each of `values` as its 1-based place, 0 as 0, nothing else."""
        ids, known = np.zeros(stored.shape, self.dtype), stored == 0
        for i, value in enumerate(self._values, 1):
            hit = stored == value
            ids[hit] = i
            known |= hit
        if not known.all():
            raise ValueError(f"{self._urls[z]}: the region read of plane {z} holds {_held(stored)}; "
                             f"{_held(stored[~known])} is neither 0 nor in params.values {self._values}. values "
                             "lists every stored value that is a class of the label: add it if it is one, and say "
                             "in reasons what it marks")
        return ids

    def read(self, region: Region) -> np.ndarray:
        ys, xs = region.get("y", slice(None)), region.get("x", slice(None))
        # the planes asked for, as numpy selects them: an index out of range is an IndexError
        zi = np.arange(len(self._urls))[region.get("z", slice(None)) if "z" in self.axes else 0]
        yx = np.broadcast_to(np.zeros((), self.dtype), self._plane_shape)[ys, xs].shape
        out = np.empty((zi.size,) + yx, self.dtype)
        for i, z in enumerate(zi.ravel()):
            stored = self._plane(int(z), ys, xs)
            out[i] = self._ids(int(z), stored) if self._values else stored
        return out.reshape(zi.shape + yx)


def open_array(src: Source, io: IO) -> Array:
    urls = _expand(tuple(src.urls), io)
    stack = _Stack(io, urls)
    values = src.params.get("values")
    if values is None:
        return stack        # the stored values
    info = np.iinfo(stack.dtype)
    if not (isinstance(values, list) and values and len(values) <= 65535 and all(
            isinstance(v, int) and not isinstance(v, bool) and 0 < v <= info.max for v in values)
            and len(set(values)) == len(values)):
        planes = sorted({0, len(urls) // 2, len(urls) - 1})     # what the files offer, on three planes
        raise ValueError("params.values lists the stored values that are the classes of a label, e.g. [786]: "
                         f"distinct whole numbers above 0 that a {stack.dtype.name} holds. The value listed first "
                         f"becomes id 1, the next id 2, and 0 stays 0; got {values!r}. Of the {len(urls)} planes of "
                         "this array, " + "; ".join(stack.held(z) for z in planes) + ". A label is a few values on "
                         "many pixels; a plane with hundreds of values is an image, read without values")
    stack.label(values)
    return stack
