"""Grey pictures of differing height and width that are members of a zip, some of them TIFFs and some PNGs in one
folder under one numbering, one picture per z plane on a canvas (zyx uint8), and the class a CSV table gives each
picture as a label on the same planes (zyx uint8).

Such a dataset is one set of micrographs that was saved in two formats, and a table beside them with one row per
picture: a column with the picture's file name and a column with its class as text (Zenodo 23050464: 915
`micrographs/micrograph<N>.tif`, uint8 grey, and 46 `micrographs/micrograph<N>.png`, 8 bit palette PNGs whose
palette is the grey ramp, with `metadata.csv` whose `path` names all 961). A glob cannot tell the two formats
apart without splitting the set, and a table that names both has rows that either half does not hold. One snippet
reads both arrays, so that they have the same planes by the same rule:

- the planes are the members of the zips that `params.glob` matches, in the order of their member names with
  digit runs comparing as numbers (micrograph9.tif, micrograph10.png, micrograph11.tif);
- a file is a TIFF or a PNG by its first bytes, whatever its name says, and is read as one grey plane of 8 bits:
  a TIFF of one page with one sample of 8 unsigned bits a pixel (photometric MINISBLACK) as stored; a PNG's grey
  sample as stored, an RGB pixel as the value its three samples share, a palette index as the grey of its palette
  entry. A pixel whose R, G and B differ is a colour, which is not turned into a grey: the file raises;
- every plane is a canvas (height, width), `params.canvas` or the largest height and the largest width among the
  pictures: a picture sits unchanged in the centre of its plane, rows (H - h) // 2 to + h and columns
  (W - w) // 2 to + w, and the rest of the plane is 0. Nothing is cropped or resampled;
- with the table among the urls (the url that ends .csv) the array is the label: plane k holds the 1-based
  position in `params.classes` of the class of picture k's row on the pixels picture k occupies, and 0 on the fill
  around it, which is no picture and has no class.

A row belongs to the member whose file name (without folders, extension included) equals its cell in
`params.image_column`. Every chosen member must have one row; rows of pictures the glob does not choose are passed
over. No pixel is decoded at open, and the label decodes none at all: it reads a picture's height and width from
its header.
"""
import csv
import re
import struct
import zlib
from collections import Counter
from collections.abc import Callable
from fnmatch import fnmatchcase
from io import BytesIO, StringIO
from pathlib import Path
from typing import BinaryIO, NamedTuple
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-png-grey-zip-csv-image-class-canvas-i1539"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 26               # signature, IHDR length and tag, width, height, bit depth, colour type
PNG_COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
PNG_READ = {0: (8,), 2: (8,), 3: (1, 2, 4, 8)}              # colour type -> the bit depths this snippet reads
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")     # classic and BigTIFF, either byte order
WIDTH, LENGTH, BITS, PHOTOMETRIC, SAMPLES, FORMAT = 256, 257, 258, 262, 277, 339    # the TIFF tags that are read
WHOLE = {3: "H", 4: "I", 16: "Q"}                           # TIFF field types SHORT, LONG, LONG8 as struct codes
PHOTOMETRICS = {0: "MINISWHITE", 1: "MINISBLACK", 2: "RGB", 3: "PALETTE", 5: "SEPARATED", 6: "YCBCR"}
READS = ("this snippet reads grey pictures of 8 bits: TIFFs of one page with one sample of 8 unsigned bits a pixel, "
         "photometric MINISBLACK; grey PNGs (colour type 0), RGB PNGs whose three samples are equal (colour type "
         "2) and palette PNGs whose colours are greys (colour type 3), without transparency")
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
IFD = 1024                  # bytes read for a TIFF's first IFD before its number of entries is known
OFFER_MAX = 40              # folders, columns or values listed in an error
SHOWN = 12                  # a column with at most this many distinct values is listed with all of them
EXAMPLES = 10               # file names or rows named in an error
MAX_CLASSES = 255           # ids are uint8, and 0 is the fill
MAX_TABLE = 1 << 28         # bytes of a table this snippet reads whole

Size = tuple[int, int]      # height, width
First = Callable[[int], bytes]      # the first n bytes of a file, fewer where it is shorter


# ---- a picture's header: its format, its size and whether it is of a kind this snippet reads ----

class Head(NamedTuple):
    height: int
    width: int
    kind: str               # the format and its samples, in words
    read: bool              # whether this snippet reads pictures of that kind


def _png_head(png: bytes, name: str) -> Head:
    """Height, width, bit depth and colour type from the first PNG_HEAD bytes of a PNG."""
    if len(png) < PNG_HEAD or png[12:16] != b"IHDR":
        raise ValueError(f"{name} starts like a PNG but has no header (IHDR) in its first {len(png)} bytes")
    w, h, bits, colour = struct.unpack(">IIBB", png[16:PNG_HEAD])
    if not h or not w:
        raise ValueError(f"{name}: its PNG header gives the size {h}x{w} (height x width)")
    kind = f"PNG, {PNG_COLOURS.get(colour, f'colour type {colour}')} of {bits} bits a sample"
    return Head(h, w, kind, bits in PNG_READ.get(colour, ()))


def _tiff_head(first: First, name: str) -> Head:
    """The first IFD of a TIFF: height, width, and what its samples are. The file is read up to the end of that
    IFD and no further: a few hundred bytes where the IFD follows the header, the whole file where it follows the
    pixels."""
    def upto(n: int) -> bytes:
        buf = first(n)
        if len(buf) < n:
            raise ValueError(f"{name} starts like a TIFF but ends after {len(buf)} bytes, inside its header or "
                             f"before the end of its first IFD (which needs {n})")
        return buf

    start = upto(8)
    order = "<" if start[:2] == b"II" else ">"
    if 43 in start[2:4]:    # BigTIFF: offsets and counts of 8 bytes, entries of 20
        offset = struct.unpack_from(order + "Q", upto(16), 8)[0]
        count_code, count_size, entry_size, word = "Q", 8, 20, 8
    else:
        offset = struct.unpack_from(order + "I", start, 4)[0]
        count_code, count_size, entry_size, word = "H", 2, 12, 4
    # the IFD in one read where it is no longer than most: its entries, then the offset of the next IFD
    buf = first(offset + count_size + IFD)
    if len(buf) < offset + count_size:
        upto(offset + count_size)
    entries = struct.unpack_from(order + count_code, buf, offset)[0]
    end = offset + count_size + entries * entry_size
    if len(buf) < end + word:
        buf = first(end + word)
        if len(buf) < end:
            upto(end)
    pages = "one page" if not any(buf[end:end + word]) else "several pages"
    found: dict[int, int | None] = {}
    for at in range(offset + count_size, end, entry_size):
        tag, kind = struct.unpack_from(order + "HH", buf, at)
        if tag in (WIDTH, LENGTH, BITS, PHOTOMETRIC, SAMPLES, FORMAT):
            count = struct.unpack_from(order + ("Q" if word == 8 else "I"), buf, at + 4)[0]
            one = kind in WHOLE and count == 1  # else several values: the bits of each of several samples
            found[tag] = struct.unpack_from(order + WHOLE[kind], buf, at + 4 + word)[0] if one else None
    h, w = found.get(LENGTH), found.get(WIDTH)
    if not h or not w:
        raise ValueError(f"{name}: the first IFD of the TIFF ({entries} entries at byte {offset}) states no "
                         f"ImageWidth and ImageLength above 0, so the picture has no size")
    samples, bits = found.get(SAMPLES, 1), found.get(BITS, 1)
    photometric, fmt = found.get(PHOTOMETRIC), found.get(FORMAT, 1)
    said = (f"TIFF of {pages}, "
            + (f"1 sample a pixel of {bits} bits" if samples == 1 and bits is not None else
               f"{samples if samples is not None else 'several'} samples a pixel")
            + ("" if fmt == 1 else f" (SampleFormat {fmt if fmt is not None else 'of several values'})")
            + f", photometric {PHOTOMETRICS.get(photometric, photometric)}")
    read = pages == "one page" and samples == 1 and bits == 8 and fmt == 1 and photometric == 1
    return Head(h, w, said, read)


def _head(first: First, name: str) -> Head:
    """The header of the picture whose first bytes `first` gives: a PNG or a TIFF by those bytes."""
    start = first(PNG_HEAD)
    if start[:8] == PNG_MAGIC:
        return _png_head(start, name)
    if start[:4] in TIFF:
        return _tiff_head(first, name)
    raise ValueError(f"{name} is neither a TIFF nor a PNG: its first bytes are {start[:8]!r}; params.glob must "
                     "match the pictures only")


def _decode(data: bytes, head: Head, name: str) -> np.ndarray:
    """The picture as (height, width) uint8: a TIFF's samples and a PNG's grey samples as stored, a PNG's RGB pixel
    or palette index as the value that R, G and B share. A pixel whose three samples differ raises: no channel is
    chosen and no mean is taken."""
    if not head.read:
        raise ValueError(f"{name} is a {head.kind}; {READS}")
    shape: tuple[int, ...] = (head.height, head.width)
    if data[:4] in TIFF:
        try:
            with tifffile.TiffFile(BytesIO(data)) as tif:
                img = np.asarray(tif.pages[0].asarray())    # one page: the header says so
        except (tifffile.TiffFileError, struct.error, IndexError) as e:
            raise ValueError(f"{name} starts like a TIFF but cannot be read as one: {e}") from e
        if img.dtype != np.uint8 or img.size != head.height * head.width:
            raise ValueError(f"{name}: a {head.kind}, {head.height}x{head.width}, decoded as {img.dtype} "
                             f"{img.shape}; {READS}")
        return img.reshape(shape)
    try:
        img = np.asarray(imagecodecs.png_decode(data))      # libpng: a palette index comes back as its R, G, B
    except Exception as e:      # imagecodecs raises its own error types for a broken stream
        raise ValueError(f"{name} starts like a PNG but cannot be decoded: {e}") from e
    grey = head.kind.startswith("PNG, grey")
    if not grey:
        shape = (*shape, 3)
    if img.dtype != np.uint8 or img.shape != shape:         # an alpha sample that a tRNS chunk adds
        raise ValueError(f"{name}: a {head.kind}, {head.height}x{head.width}, decoded as {img.dtype} {img.shape}, "
                         f"not {shape}: it has transparency (a tRNS chunk); {READS}")
    if grey:
        return img
    r, g, b = img[..., 0], img[..., 1], img[..., 2]
    differ = (r != g) | (g != b)
    if differ.any():
        y, x = (int(v) for v in np.argwhere(differ)[0])
        raise ValueError(f"{name} ({head.kind}) is a colour picture, not a grey one: {int(differ.sum())} of its "
                         f"{head.height}x{head.width} pixels have R, G, B that differ, the first ({int(r[y, x])}, "
                         f"{int(g[y, x])}, {int(b[y, x])}) at row {y}, column {x}. No channel is chosen and no mean "
                         f"taken; {READS}")
    return r


# ---- the pictures: the members of the zips and their order ----

class _Zip:
    """One zip: read by range where `io.open` can (a plain URL, a stored member of an outer zip), else staged whole
    (a deflated member of an outer zip, a server without Range)."""

    def __init__(self, url: str, number: int, io: IO) -> None:
        self.url, self.number = url, number     # its place among the urls
        try:
            try:                # a server that ignores Range says so at the first read, not at open
                self.f: BinaryIO = io.open(url)
                infos = ZipFile(self.f).infolist()
            except NeedsFetch:
                self.f = open(io.fetch(url), "rb")
                infos = ZipFile(self.f).infolist()
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}); the urls are the zip that holds the pictures and, for the "
                             "label, the class table (a url ending .csv); params.glob names the pictures inside "
                             "the zip") from None
        self.infos = [i for i in infos if not i.is_dir()]
        self.length = self.f.seek(0, 2)         # of the zip, in bytes

    def whole(self, io: IO) -> None:
        """Take the zip whole: one download, staged once and kept for the jobs that follow, where range reads are
        a request for every member."""
        self.f = open(io.fetch(self.url), "rb")

    def _stored(self, info: ZipInfo) -> bytes:
        """The member's bytes as the zip stores them. Its local header and its data are one read of the zip, so
        by range a member is one request (or a few side by side), not one per part."""
        name = f"{self.url}::{info.filename}"
        if info.flag_bits & 1:
            raise ValueError(f"{name} is encrypted")
        if info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
            raise ValueError(f"{name}: zip compression method {info.compress_type}; this snippet reads stored and "
                             "deflated members")
        start = info.header_offset
        self.f.seek(start)
        buf = self.f.read(min(self.length - start,
                              30 + len(info.filename.encode()) + len(info.extra) + SLACK + info.compress_size))
        if len(buf) < 30 or buf[:4] != b"PK\x03\x04":
            raise ValueError(f"{name}: no local header at offset {start} of the zip")
        at = 30 + sum(struct.unpack("<2H", buf[26:30]))     # the local header's own name and extra field
        if at + info.compress_size > len(buf):              # a local header longer than allowed for
            self.f.seek(start + at)
            buf, at = self.f.read(info.compress_size), 0
        if len(buf) - at < info.compress_size:
            raise ValueError(f"{name}: the zip ends inside the member ({info.compress_size} bytes at offset "
                             f"{start + at} of {self.length})")
        return buf[at:at + info.compress_size]

    def start(self, info: ZipInfo) -> First:
        """The member's first bytes, as many as are asked for: a deflated member is inflated that far only."""
        stored = self._stored(info)
        if info.compress_type == ZIP_STORED:
            return lambda n: stored[:n]

        def first(n: int) -> bytes:
            try:
                return zlib.decompressobj(-15).decompress(stored, max(n, 1))
            except zlib.error as e:
                raise ValueError(f"{self.url}::{info.filename}: its deflate stream is broken ({e})") from None
        return first

    def member(self, info: ZipInfo) -> bytes:
        """The member's bytes, inflated, their length and CRC checked."""
        stored = self._stored(info)
        try:
            data = stored if info.compress_type == ZIP_STORED else zlib.decompressobj(-15).decompress(
                stored, info.file_size + 1)
        except zlib.error as e:
            raise ValueError(f"{self.url}::{info.filename}: its deflate stream is broken ({e})") from None
        if len(data) != info.file_size or zlib.crc32(data) != info.CRC:
            raise ValueError(f"{self.url}::{info.filename}: {len(data)} bytes that do not match the length "
                             f"({info.file_size}) and CRC the zip's directory gives")
        return data


class _File:
    """One picture: its zip, its member, the name errors call it by and the file name its row is found by."""

    def __init__(self, z: _Zip, info: ZipInfo) -> None:
        self.zip, self.info = z, info
        self.name = f"{z.url}::{info.filename}"
        self.base = info.filename.rpartition("/")[2]
        self._head: Head | None = None

    def head(self) -> Head:
        """The picture's header, read once: no pixel is decoded."""
        if self._head is None:
            self._head = _head(self.zip.start(self.info), self.name)
        return self._head

    def size(self) -> Size:
        """(height, width) of a picture this snippet reads; one of another kind raises."""
        head = self.head()
        if not head.read:
            raise ValueError(f"{self.name} is a {head.kind}; {READS}")
        return head.height, head.width

    def pixels(self) -> np.ndarray:
        """The picture decoded whole, (height, width) uint8."""
        data = self.zip.member(self.info)
        self._head = _head(lambda n: data[:n], self.name)
        return _decode(data, self._head, self.name)


def _natural(name: str) -> list[tuple[int, int | str]]:
    """Sort key under which digit runs compare as numbers (picture 9 before picture 10), and before other text."""
    return [(0, int(t)) if t.isdigit() else (1, t) for t in re.split(r"(\d+)", name) if t]


def _more(items: list[str], limit: int) -> str:
    """`items` joined, cut at `limit` with the number left out."""
    rest = f" and {len(items) - limit} more" if len(items) > limit else ""
    return f"{', '.join(items[:limit]) or 'none'}{rest}"


def _offer(z: _Zip) -> str:
    """What a zip holds, as file counts by folder and extension with a first file: a glob is written from it."""
    folders: dict[str, tuple[dict[str, int], str]] = {}
    for info in z.infos:
        folder, _, base = info.filename.rpartition("/")
        ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
        counts, _ = folders.setdefault(folder + "/" if folder else "(top level)", ({}, info.filename))
        counts[ext] = counts.get(ext, 0) + 1
    said = [f"{folder!r}: " + ", ".join(f"{n} {ext}" for ext, n in sorted(counts.items())) + f", e.g. {first!r}"
            for folder, (counts, first) in sorted(folders.items())]
    return (f"{z.url} holds {len(z.infos)} files in {len(folders)} folders: {_more(said, OFFER_MAX)}. A pattern "
            "that matches both the TIFFs and the PNGs of one folder ends in *, e.g. 'pictures/*'")


def _images(urls: list[str], glob: object, io: IO) -> list[_File]:
    """The pictures in plane order: of each zip, in the order of the urls, the members that are no folder and
    match the glob, by member name with digit runs comparing as numbers."""
    if len(set(urls)) != len(urls):
        raise ValueError(f"the urls name the same zip twice: {urls}")
    files: list[_File] = []
    for number, url in enumerate(urls):
        if any(ch in url.partition("::")[2] for ch in "*?["):
            raise ValueError(f"{url}: a url names the zip that holds the pictures; the pattern for the pictures "
                             "inside it goes in params.glob")
        z = _Zip(url, number, io)
        if not isinstance(glob, str) or not glob:
            raise ValueError(f"params.glob is needed, a pattern over member names such as 'pictures/*' (`*` also "
                             f"crosses `/`), got {glob!r}. {_offer(z)}")
        matched = [i for i in z.infos if fnmatchcase(i.filename, glob)]
        if not matched:
            raise ValueError(f"no member matches params.glob {glob!r}. {_offer(z)}")
        files += [_File(z, i) for i in sorted(matched, key=lambda i: (_natural(i.filename), i.filename))]
    return files


def _kinds(files: list[_File], heads: list[Head]) -> None:
    """Raise where a picture is of a kind that is not read, with how many there are of each kind."""
    unread = [k for k, head in enumerate(heads) if not head.read]
    if unread:
        counts = Counter(head.kind for head in heads)
        said = "; ".join(f"{n} {kind}" for kind, n in counts.most_common())
        raise ValueError(f"{files[unread[0]].name} is a {heads[unread[0]].kind}, the first of {len(unread)} files "
                         f"of a kind that is not read; the {len(files)} files that params.glob matches are: "
                         f"{said}. {READS[0].upper()}{READS[1:]}")


# ---- the table: its columns, the class of each row and the row of each picture ----

class _Table:
    """A CSV table as text: the header's names, and each data row with the line it ends on."""

    def __init__(self, url: str, header: list[str], rows: list[list[str]], lines: list[int]) -> None:
        self.url, self.header, self.rows, self.lines = url, header, rows, lines

    def column(self, index: int) -> list[str]:
        return [row[index] for row in self.rows]


def _counts(values: list[str]) -> str:
    """The distinct values with the rows that have each, as an error names them."""
    counts = Counter(values)
    return _more([f"{v!r} (x{counts[v]})" for v in sorted(counts)], OFFER_MAX)


def _columns(table: _Table) -> str:
    """What the table offers: each column, with its values and their rows when they are few, else examples."""
    out: list[str] = []
    for i, name in enumerate(table.header):
        values = table.column(i)
        distinct = len(set(values))
        if distinct <= SHOWN:
            out.append(f"{name!r} ({distinct} distinct: {_counts(values)})")
        else:
            examples = list(dict.fromkeys(values))[:3]
            out.append(f"{name!r} ({distinct} distinct, e.g. {', '.join(repr(v) for v in examples)})")
    return (f"the table has {len(table.rows)} rows and the columns {_more(out, OFFER_MAX)}. params.image_column is "
            "the one that holds each picture's file name, params.class_column the one that holds its class")


def _read_table(path: Path, url: str) -> _Table:
    """The CSV at `path` (comma separated, UTF-8, a BOM accepted): a header line, then one row per picture. Names
    and cells lose the blanks around them. Empty lines are passed over; a row with another number of fields than
    the header raises."""
    if path.stat().st_size > MAX_TABLE:
        raise ValueError(f"{url} is {path.stat().st_size} bytes, more than the {MAX_TABLE} of a class table this "
                         "snippet reads whole")
    data = path.read_bytes()
    if data[:4] == b"PK\x03\x04":
        raise ValueError(f"{url} is a zip, not a CSV table: the urls are the class table (a url ending .csv) and "
                         "the zip that holds the pictures")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{url} is not UTF-8 text ({e}), so it is not a CSV table this snippet reads") from e
    header: list[str] | None = None
    rows: list[list[str]] = []
    lines: list[int] = []
    reader = csv.reader(StringIO(text, newline=""))
    try:
        for row in reader:
            if not any(cell.strip() for cell in row):
                continue
            cells = [cell.strip() for cell in row]
            if header is None:
                header = cells
            elif len(cells) != len(header):
                raise ValueError(f"{url} line {reader.line_num}: {len(cells)} fields, but the header names "
                                 f"{len(header)} columns ({_more([repr(h) for h in header], OFFER_MAX)}); this "
                                 "snippet reads a comma separated table with a header line")
            else:
                rows.append(cells)
                lines.append(reader.line_num)
    except csv.Error as e:
        raise ValueError(f"{url} line {reader.line_num}: not CSV ({e})") from e
    if header is None or not rows:
        raise ValueError(f"{url} has no rows under a header line: not a table with one row per picture")
    return _Table(url, header, rows, lines)


def _column(table: _Table, name: object, param: str, what: str) -> int:
    """The index of the column `name`, which must be one of the header's, once."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"params.{param} is needed, the name of the column that holds {what} (got {name!r}); "
                         f"{_columns(table)}")
    found = [i for i, h in enumerate(table.header) if h == name.strip()]
    if len(found) != 1:
        problem = "is not a column of" if not found else f"names {len(found)} columns of"
        raise KeyError(f"params.{param}: {name!r} {problem} {table.url}; {_columns(table)}")
    return found[0]


def _pair(table: _Table, column: int, files: list[_File]) -> list[int]:
    """For each picture, in plane order, the index of its row: the one whose image column equals the member's file
    name (its name without folders, extension included). Refused: two chosen members of one file name, a member
    without a row and two rows for one member. Rows of pictures that were not chosen are passed over."""
    name = table.header[column]
    by_base: dict[str, _File] = {}
    for file in files:
        if file.base in by_base:
            raise ValueError(f"{by_base[file.base].name} and {file.name} have one file name, {file.base!r}, and a "
                             f"row of the table is found by the file name alone: params.glob must choose one "
                             "folder's pictures")
        by_base[file.base] = file
    rows_of: dict[str, list[int]] = {}
    for k, image in enumerate(table.column(column)):
        if image in by_base:
            rows_of.setdefault(image, []).append(k)
    twice = [f"{image!r} (x{len(at)}: lines {_more([str(table.lines[k]) for k in at], 3)})"
             for image, at in rows_of.items() if len(at) > 1]
    if twice:
        raise ValueError(f"column {name!r} of {table.url} names {len(twice)} of the pictures more than once: "
                         f"{_more(twice, EXAMPLES)}. A picture has one row, and this snippet does not choose "
                         f"between two; {_columns(table)}")
    no_row = [file.info.filename for file in files if file.base not in rows_of]
    if no_row:
        raise ValueError(f"{len(no_row)} of the {len(files)} members that params.glob matches have no row in "
                         f"column {name!r} of {table.url}: {_more([repr(n) for n in no_row], EXAMPLES)}. A row is "
                         "matched by the member's file name without folders, extension included (the first is "
                         f"{files[0].info.filename!r} -> {files[0].base!r}), and a picture without a row has no class: "
                         f"params.glob must choose the pictures the table names; {_columns(table)}")
    return [rows_of[file.base][0] for file in files]


def _class_ids(table: _Table, column: int, classes: object, rows: list[int]) -> np.ndarray:
    """The class id of each picture: the 1-based position in `classes` of its row's value in the class column.
    Refused: a list that is no list of distinct names, and one that leaves out a value a picture's row holds."""
    name = table.header[column]
    cells = table.column(column)
    values = [cells[r] for r in rows]
    holds = (f"column {name!r} holds {len(set(values))} distinct values on the rows of the {len(rows)} pictures, "
             f"each with its rows: {_counts(values)}")
    named = [str(c).strip() if isinstance(c, (str, int)) and not isinstance(c, bool) else None
             for c in (classes if isinstance(classes, (list, tuple)) else [None])]
    if not named or None in named or "" in named or len(set(named)) != len(named) or len(named) > MAX_CLASSES:
        raise ValueError(f"params.classes is needed, the values of column {name!r} in class id order (id = "
                         f"position, from 1; each once, at most {MAX_CLASSES}; got {classes!r}); {holds}. Name "
                         "every one of these, in the order the record lists its classes")
    position = {str(c): k + 1 for k, c in enumerate(named)}
    counts = Counter(values)
    unnamed = [f"{v!r} (x{counts[v]}, first on line {table.lines[rows[values.index(v)]]})"
               for v in sorted(counts) if v not in position]
    if unnamed:
        raise ValueError(f"params.classes {list(position)} leaves out {len(unnamed)} of the values of the class "
                         f"column: {_more(unnamed, OFFER_MAX)}. A picture whose value is not a class has no id, "
                         f"and nothing is left 0 for it; {holds}. Name every one of these")
    return np.array([position[v] for v in values], dtype=np.uint8)


# ---- the arrays ----

class _Canvas:
    """zyx uint8, one plane per picture. The pictures: picture k in the centre of plane k, 0 around it. The label
    (`ids` given): picture k's class id on the pixels picture k occupies, 0 around them."""

    def __init__(self, files: list[_File], canvas: Size, measured: bool, ids: np.ndarray | None = None,
                 classes: list[str] | None = None, rows_passed_over: int = 0) -> None:
        self._files, self._ids = files, ids             # one file, and for the label one uint8 id, per z plane
        self._canvas, self._measured = canvas, measured
        self.classes = classes                          # the label's class names in id order: id = position, from 1
        self.rows_passed_over = rows_passed_over        # rows of the table whose picture the glob did not choose
        self.axes: str = "zyx"                          # z is there for one picture too
        self.shape: tuple[int, ...] = (len(files), *canvas)
        self.dtype: np.dtype = np.dtype(np.uint8)
        # The pictures of one array need not share a pixel size, a plane has one grid, and these files state none
        # that is one: a TIFF's resolution tags and a PNG's pHYs chunk are not read.
        self.voxel_size_nm: dict[str, float] | None = None
        # A picture is one file per z plane: any y/x region costs inflating and decoding it. The label touches no
        # file once every size was read at open; with a given canvas plane k costs the header of picture k.
        self.access: str = "chunk" if ids is not None and measured else "plane"
        self._last: tuple[int, np.ndarray] | None = None    # the last plane of pictures built

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = (region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z], y, x)    # IndexError when out of range, like numpy
        planes = [self._plane(k, y, x) for k in range(len(self._files))[z]]
        if not planes:      # an empty z range, as numpy
            return np.zeros((0, *np.empty(self._canvas, bool)[y, x].shape), self.dtype)
        return np.stack(planes)

    def _place(self, file: _File, size: Size) -> tuple[int, int]:
        """The row and column of the canvas where a picture of `size` starts: it lies in the centre."""
        (h, w), (H, W) = size, self._canvas
        if h > H or w > W:
            hint = ("the file changed since open" if self._measured else
                    "nothing is cropped, so give a canvas that holds the largest picture, the same on the pictures "
                    "and their label, or leave params.canvas out and the snippet measures it itself")
            raise ValueError(f"{file.name}: the picture is {h}x{w} (height x width), larger than the canvas "
                             f"{H}x{W}; {hint}")
        return (H - h) // 2, (W - w) // 2

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """The region (y, x) of plane k."""
        file = self._files[k]
        if self._ids is not None:       # the label: the class id where the region meets the picture
            h, w = file.size()
            top, left = self._place(file, (h, w))
            rows, cols = np.zeros(self._canvas[0], bool), np.zeros(self._canvas[1], bool)
            rows[top:top + h] = True
            cols[left:left + w] = True
            inside = np.logical_and.outer(rows[y], cols[x])     # IndexError for a row or column that is not there
            return np.asarray(inside, dtype=self.dtype) * self._ids[k]
        if self._last is None or self._last[0] != k:
            img = file.pixels()         # decoded whole: a deflated member and a PNG cannot be read from the middle
            top, left = self._place(file, img.shape)
            plane = np.zeros(self._canvas, self.dtype)
            plane[top:top + img.shape[0], left:left + img.shape[1]] = img
            self._last = (k, plane)
        return self._last[1][y, x].copy()


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_table(url: str) -> bool:
    """Whether the url names the table: its path ends .csv (a query and a trailing /content left out)."""
    path = url.partition("?")[0].partition("#")[0].lower()
    return path.removesuffix("/content").endswith(".csv")


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    tables = [u for u in src.urls if _is_table(u)]
    zips = [u for u in src.urls if not _is_table(u)]
    if len(tables) > 1 or not zips:
        raise ValueError(f"{NAME} takes the zip that holds the pictures (one url or several) and, for the label, "
                         f"the class table (one url ending .csv), got {list(src.urls)}")
    given = [k for k in ("image_column", "class_column", "classes") if params.get(k) is not None]
    if given and not tables:
        raise ValueError(f"params.{', params.'.join(given)} make the array the label, which needs the class table "
                         f"among the urls (a url ending .csv, a plain file or `<zip url>::<member>`), got "
                         f"{list(src.urls)}; without the table and these params the array is the pictures")
    canvas = params.get("canvas")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "without it the snippet measures the largest height and width itself")
    files = _images(zips, params.get("glob"), io)
    ids, classes, passed = None, None, 0
    if tables:
        table = _read_table(io.fetch(tables[0]), tables[0])
        image_column = _column(table, params.get("image_column"), "image_column", "each picture's file name")
        class_column = _column(table, params.get("class_column"), "class_column", "each picture's class")
        rows = _pair(table, image_column, files)
        ids = _class_ids(table, class_column, params.get("classes"), rows)
        classes = [str(c).strip() for c in params["classes"]]
        passed = len(table.rows) - len(rows)
    if canvas is not None:
        h, w = files[0].size()      # the first picture's header only: the others are checked when read
        if h > canvas[0] or w > canvas[1]:
            raise ValueError(f"{files[0].name}: the picture is {h}x{w} (height x width), larger than params.canvas "
                             f"{canvas[0]}x{canvas[1]}; nothing is cropped, so give a canvas that holds the largest "
                             "picture, or leave params.canvas out and the snippet measures the largest height and "
                             "width itself")
        return _Canvas(files, (canvas[0], canvas[1]), False, ids, classes, passed)
    # Measuring reads the header of every picture, which is all of a TIFF whose IFD follows its pixels. A zip
    # whose matched members are half of it or more is taken whole: the pictures and their label then share one
    # staged file.
    for z in {f.zip.url: f.zip for f in files}.values():
        if 2 * sum(f.info.compress_size for f in files if f.zip is z) >= z.length:
            z.whole(io)
    # in the order the pictures lie in their zip: a range-read zip is then read front to back
    for file in sorted(files, key=lambda f: (f.zip.number, f.info.header_offset)):
        file.head()
    heads = [file.head() for file in files]
    _kinds(files, heads)
    return _Canvas(files, (max(h.height for h in heads), max(h.width for h in heads)), True, ids, classes, passed)
