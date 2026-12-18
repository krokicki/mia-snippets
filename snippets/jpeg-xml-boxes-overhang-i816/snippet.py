"""Numbered JPEG images, or the XML box annotations beside them whose boxes may reach past their image, chosen by
glob (zip members, an HTTP directory) or listed one by one, stacked along z, one file per plane.

An image keeps its samples: an RGB JPEG is three `c` planes. An annotation file is VOC-like XML without `<size>`:
`<annotation>` holding `<object>`s with a class in `<label>` (or `<name>`) and a `<bndbox>` of float corners. It
becomes a label plane on the grid of the JPEG of the same name, with every box filled: by a per-file object id
(`boxes: instance`) or by the 1-based index of its class in `classes` (`boxes: semantic`). A file without
`<object>` is an all-background plane.

Opening an annotation array reads every annotation file and places every box on the first file's image: a box
that reaches past the image is cut to it, and `overhang` declares the largest number of pixels by which any does;
a box that keeps no pixel (no area, or wholly outside) is left out, and `empty_boxes` declares how many there are.
Open raises on another number, with the boxes it is about and the number to set. `read` paints a plane's boxes
and holds its own JPEG's header against the grid. The kind is taken from the first file's leading bytes.
"""
import math
import re
import struct
import zlib
from collections import Counter
from typing import BinaryIO
from xml.etree import ElementTree
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
LABEL_ONLY = ("boxes", "classes", "image_ext", "overhang", "empty_boxes")
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
SHOWN = 12              # files, boxes or classes listed in an error before the list is cut
EMPTY_SHOWN = 100       # ... and boxes without a pixel: all of them, short of a set that is mostly such boxes
ID_MAX = 65535          # the label planes are uint16
BLOCK = 1 << 20         # io.open caches a remote file in blocks of this size
SLACK = 1024            # bytes io asks for past a member's local header as guessed, when it gets the member alone
LONG = 64 * BLOCK       # the longest run of annotation members read from a zip in one piece (held in memory once)

Obj = tuple[str, float, float, float, float]            # class string, xmin, ymin, xmax, ymax as the file has them
Box = tuple[int, int, int, int, int, int, str]          # -painted area, object number, x0, y0, x1, y1, class
Over = tuple[int, str, int, int, int, int, int, str]    # px past the edge, file, object number, x0, x1, y0, y1, class


def _cut(items: list[str], shown: int = SHOWN) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items)} in all)" if len(items) > shown else "")


def _split(url: str) -> tuple[str, str | None]:
    """(the file's or zip's url, the zip member named after `::` in its path or None)."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return (url, None) if at < 0 else (url[:at], url[at + 2:])


def _name(url: str) -> str:
    """A file as an error names it: its member name in the zip, or its url."""
    return _split(url)[1] or url


def _bytes(io: IO, url: str) -> bytes:
    try:
        with io.open(url) as f:
            return f.read()
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url).read_bytes()


def _on_disk(f: BinaryIO) -> bool:
    """Whether `f` is a file of this machine (one `io` holds whole), not one read by range requests."""
    try:
        f.fileno()
        return True
    except OSError:
        return False


def _held(io: IO, url: str) -> bool:
    """Whether `io` has this file on this machine already: a member that a fetch job extracted, read by a job
    without the network, or a file dropped by hand."""
    try:
        with io.open(url) as f:
            return _on_disk(f)
    except NeedsFetch:
        return False


def _inflated(data: bytes, at: int, info: ZipInfo, where: str) -> bytes | None:
    """The member whose local header starts at `data[at]`, inflated, its size and CRC32 checked; None when its
    data ends past `data` (a local header longer than guessed)."""
    head = data[at:at + 30]
    if len(head) < 30 or head[:4] != b"PK\x03\x04":
        raise ValueError(f"{where}: the zip has no local file header where its directory says")
    name_length, extra_length = struct.unpack("<2H", head[26:30])
    start = at + 30 + name_length + extra_length
    stored = data[start:start + info.compress_size]
    if len(stored) < info.compress_size:
        return None
    try:        # never more than the directory's size: a member that lies about it fails the check below
        out = (zlib.decompressobj(-15).decompress(stored, info.file_size + 1)
               if info.compress_type == ZIP_DEFLATED else stored)
    except zlib.error as e:
        raise ValueError(f"{where}: the member does not inflate: {e}") from None
    if len(out) != info.file_size or zlib.crc32(out) != info.CRC:
        raise ValueError(f"{where}: CRC32 or size mismatch")
    return out


def _together(io: IO, zip_url: str, members: list[str]) -> dict[str, bytes]:
    """Members of one zip, by name, read through the zip itself in long reads: the annotation files of a set lie
    together in their zip, so a thousand of them are a request or two this way and a thousand requests when asked
    for one by one. {} when that would ask the host for more bytes than the members cost one by one (few members,
    or members scattered among the images), when a run of them is too long to hold, or when the zip is not read by
    range; a member whose data lies past its guessed end is left out. The caller reads what is missing one by one."""
    try:
        f = io.open(zip_url)
    except NeedsFetch:
        return {}
    try:
        try:
            zf = ZipFile(f)
        except (NeedsFetch, BadZipFile):
            return {}
        size = f.seek(0, 2)
        spans: list[tuple[int, int, ZipInfo]] = []
        for member in members:
            try:
                info = zf.getinfo(member)
            except KeyError:
                return {}       # read one by one, `io` says what is wrong with it
            if info.flag_bits & 1 or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
                return {}
            start = info.header_offset
            spans.append((start, min(size, start + 30 + len(member.encode()) + SLACK + info.compress_size), info))
        spans.sort(key=lambda span: span[:2])
        runs: list[list[int]] = []      # members less than a block apart are one read: no block lies between them
        for start, end, _ in spans:
            if runs and start - runs[-1][1] <= BLOCK:
                runs[-1][1] = max(runs[-1][1], end)
            else:
                runs.append([start, end])
        if any(end - start > LONG for start, end in runs):
            return {}
        blocks = sum((end - 1) // BLOCK - start // BLOCK + 1 for start, end in runs)
        if not _on_disk(f) and blocks * BLOCK > sum(end - start for start, end, _ in spans):
            return {}
        out: dict[str, bytes] = {}
        at = 0
        for start, end in runs:
            f.seek(start)
            data = f.read(end - start)
            while at < len(spans) and spans[at][0] < end:
                info = spans[at][2]
                member = _inflated(data, spans[at][0] - start, info, f"{zip_url}::{info.filename}")
                if member is not None:
                    out[info.filename] = member
                at += 1
        return out
    finally:
        f.close()


def _annotations(io: IO, urls: list[str]) -> list[bytes]:
    """Every annotation file's bytes, in the urls' order."""
    by_zip: dict[str, list[str]] = {}
    for url in urls:
        zip_url, member = _split(url)
        if member is not None:
            by_zip.setdefault(zip_url, []).append(member)
    got: dict[str, bytes] = {}
    for zip_url, members in by_zip.items():
        if len(members) > 1 and not _held(io, f"{zip_url}::{members[0]}"):
            got.update({f"{zip_url}::{m}": data for m, data in _together(io, zip_url, members).items()})
    return [got[url] if url in got else _bytes(io, url) for url in urls]


def _orientation(exif: bytes) -> int | None:
    """The Orientation tag (0x0112) of a TIFF-structured Exif block's first IFD, or None."""
    order = {b"II": "little", b"MM": "big"}.get(exif[:2])
    if order is None or len(exif) < 8:
        return None
    ifd = int.from_bytes(exif[4:8], order)
    for k in range(int.from_bytes(exif[ifd:ifd + 2], order)):
        entry = exif[ifd + 2 + 12 * k:ifd + 14 + 12 * k]
        if len(entry) == 12 and int.from_bytes(entry[:2], order) == 0x0112:
            return int.from_bytes(entry[8:10], order)
    return None


def _jpeg_header(data: bytes, url: str) -> tuple[tuple[int, ...], int | None]:
    """((Y, X) or (Y, X, 3), Exif orientation or None) from the segments before the scan; nothing is decoded."""
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError(f"{url}: not a JPEG file: header={data[:4]!r}")
    pos, orientation = 2, None
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xFF:                              # a fill byte before the marker
            pos += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:    # markers without a length
            pos += 2
            continue
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        if marker == 0xE1 and data[pos + 4:pos + 10] == b"Exif\x00\x00" and orientation is None:
            orientation = _orientation(data[pos + 10:pos + 2 + length])
        if marker in SOF and pos + 10 <= len(data):
            bits, ny, nx, ns = (data[pos + 4], int.from_bytes(data[pos + 5:pos + 7], "big"),
                                int.from_bytes(data[pos + 7:pos + 9], "big"), data[pos + 9])
            if bits != 8 or ns not in (1, 3) or not (ny and nx):
                raise ValueError(f"{url}: a {bits}-bit JPEG of {ny}x{nx} (Y x X) with {ns} components; this "
                                 "snippet reads 8-bit grey or 3-component JPEGs only")
            return ((ny, nx) if ns == 1 else (ny, nx, ns)), orientation
        if marker == 0xDA:                              # start of scan: no frame header came before it
            break
        pos += 2 + length
    raise ValueError(f"{url}: no JPEG start-of-frame segment found")


def _objects(data: bytes, url: str) -> list[Obj]:
    """The <object>s of an annotation file, in file order, their corners as the file states them; [] for a file
    without <object>."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{url}: XML with a DOCTYPE or entity declaration is refused")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{url}: not well-formed XML ({e}); every file of an annotation array is an "
                         "<annotation> document") from None
    if root.tag != "annotation":
        raise ValueError(f"{url}: root element <{root.tag}>, not <annotation>")
    out: list[Obj] = []
    for i, obj in enumerate(root.findall("object"), 1):
        label = obj.findtext("label")
        name = (label if label is not None else obj.findtext("name") or "").strip()
        box = obj.find("bndbox")
        corners = []
        for tag in ("xmin", "ymin", "xmax", "ymax"):
            text = box.findtext(tag) if box is not None else None
            try:
                value = float(text)
            except (TypeError, ValueError):
                value = math.nan
            if not math.isfinite(value):
                raise ValueError(f"{url}: object {i} ({name!r}): <bndbox><{tag}> is missing or not a number: "
                                 f"{text!r}")
            corners.append(value)
        out.append((name, corners[0], corners[1], corners[2], corners[3]))
    return out


def _placed(urls: list[str], objects: list[list[Obj]], ny: int, nx: int,
            ) -> tuple[list[list[Box]], list[str], list[Over]]:
    """(the boxes of each file as they are painted, the boxes that keep no pixel, the boxes that reach past the
    image). A box covers every pixel it touches: xmin / ymin are moved down and xmax / ymax up to pixel boundaries
    (0-based, the far corner exclusive), then the box is cut to the image. A box without area, or wholly outside
    the image, gets no entry; the others keep their object numbers."""
    placed: list[list[Box]] = []
    empty: list[str] = []
    over: list[Over] = []
    for url, file_objects in zip(urls, objects):
        boxes: list[Box] = []
        for i, (name, xmin, ymin, xmax, ymax) in enumerate(file_objects, 1):
            said = f"{_name(url)} object {i} ({name!r}, xmin {xmin:g}, ymin {ymin:g}, xmax {xmax:g}, ymax {ymax:g})"
            if xmax <= xmin or ymax <= ymin:
                empty.append(f"{said}: no area")
                continue
            x0, y0, x1, y1 = math.floor(xmin), math.floor(ymin), math.ceil(xmax), math.ceil(ymax)
            past = max(-x0, x1 - nx, -y0, y1 - ny)
            cx0, cy0, cx1, cy1 = max(x0, 0), max(y0, 0), min(x1, nx), min(y1, ny)
            if not (cx0 < cx1 and cy0 < cy1):
                empty.append(f"{said}: wholly outside the image")
                continue
            if past > 0:
                over.append((past, _name(url), i, x0, x1, y0, y1, name))
            boxes.append((-(cx1 - cx0) * (cy1 - cy0), i, cx0, cy0, cx1, cy1, name))
        placed.append(sorted(boxes))        # largest first: the smaller of two that overlap is painted on top
    return placed, empty, over


def _declared(overhang: int | None, empty_boxes: int | None, n_files: int, total: int, empty: list[str],
              over: list[Over], ny: int, nx: int) -> list[str]:
    """What params.empty_boxes and params.overhang say against what the files hold: a sentence for each that is
    another number, with the boxes it is about and the number to set."""
    wrong = []
    if len(empty) != (empty_boxes or 0):
        wrong.append(f"params.empty_boxes is {empty_boxes!r}, but the {n_files} annotation files hold "
                     f"{len(empty)} box(es) with no pixel on their image ({nx} wide and {ny} high), among {total} "
                     "boxes" + (f": {_cut(empty, EMPTY_SHOWN)}" if empty else "")
                     + ". Such a box (xmax <= xmin or ymax <= ymin, or wholly outside the image) is left out, the "
                     f"other objects keeping their object numbers. Set params.empty_boxes to {len(empty)} to say "
                     "that these are left out" + ("" if empty else " (or drop it)"))
    most = max((o[0] for o in over), default=0)
    if most != (overhang or 0):
        by_px = Counter(o[0] for o in over)
        worst = [f"{file} object {i} ({name!r}) by {past} px: pixel edges x {x0}..{x1}, y {y0}..{y1}"
                 for past, file, i, x0, x1, y0, y1, name in sorted(over, key=lambda o: (-o[0], o[1], o[2]))]
        wrong.append(f"params.overhang is {overhang!r}, but {len(over)} of the {total} boxes, in "
                     f"{len({o[1] for o in over})} of the {n_files} annotation files, reach past their image "
                     f"({nx} wide and {ny} high, x 0..{nx}, y 0..{ny}), by {most} px at most"
                     + (f" (px past the edge: boxes) {_cut([f'{px}: {n}' for px, n in sorted(by_px.items())], 40)}"
                        f". The furthest: {_cut(worst)}" if over else "")
                     + f". Such a box is cut to its image. Set params.overhang to {most}, the largest overhang "
                     "of these files in whole pixels, to say that they are cut" + ("" if over else " (or drop it)"))
    return wrong


def _image(url: str, ext: str) -> str:
    """The JPEG an annotation file belongs to: the same name with the image extension."""
    stem, dot, _ = url.rpartition(".")
    if not dot or "/" in url[len(stem):]:
        raise ValueError(f"{url}: an annotation file needs an extension to find its image by")
    return f"{stem}.{ext}"


class _Stack:
    """One file per z plane; the last plane made is kept, so its c planes are read in turn."""
    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self, io: IO, urls: list[str]) -> None:
        self._io, self._urls = io, urls
        self._last: tuple[int, np.ndarray] | None = None
        self.access = "plane"           # a y/x region costs its file: one member, staged whole when deflated
        self.voxel_size_nm = None       # JPEG densities describe print size, and the XML has none

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._kept(range(len(self._urls))[z])[inner]     # IndexError when out of range, like numpy
        planes = [self._kept(k)[inner] for k in range(len(self._urls))[z]]
        if planes:
            return np.stack(planes)
        return np.zeros((0,) + np.zeros(self.shape[1:], bool)[inner].shape, self.dtype)

    def _kept(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._plane(k))
        return self._last[1]

    def _plane(self, k: int) -> np.ndarray:
        raise NotImplementedError


class _Images(_Stack):
    """JPEG images of one shape: (Y, X) per file, axes zyx, or (3, Y, X), axes zcyx. uint8."""

    def __init__(self, io: IO, urls: list[str], first: tuple[int, ...]) -> None:
        super().__init__(io, urls)
        self._file_shape = first
        self.axes = "zcyx" if len(first) == 3 else "zyx"
        self.shape = (len(urls),) + first[2:] + first[:2]
        self.dtype = np.dtype("uint8")

    def _plane(self, k: int) -> np.ndarray:
        url = self._urls[k]
        data = _bytes(self._io, url)
        shape, _ = _jpeg_header(data, url)                  # refused before decoding when it is another shape
        if shape != self._file_shape:
            raise ValueError(f"{url}: {shape}, not the first file's {self._file_shape}; all files of one array "
                             "must agree, choose each shape's files with params.numbers / params.skip")
        a = np.asarray(imagecodecs.jpeg_decode(data))
        if a.shape != shape or a.dtype != self.dtype:
            raise ValueError(f"{url}: decoded as {a.dtype} {a.shape}, its header says {shape}")
        return np.moveaxis(a, 2, 0) if a.ndim == 3 else a


class _Boxes(_Stack):
    """The boxes of one annotation file per plane, as open placed them on the first file's image. zyx, uint16."""

    def __init__(self, io: IO, urls: list[str], yx: tuple[int, int], boxes: list[list[Box]], mode: str,
                 classes: list[str], ext: str) -> None:
        super().__init__(io, urls)
        self._yx, self._boxes, self._mode, self._classes, self._ext = yx, boxes, mode, classes, ext
        self.axes = "zyx"
        self.shape = (len(urls),) + yx
        self.dtype = np.dtype("uint16")

    def _plane(self, k: int) -> np.ndarray:
        """Boxes filled over pixels [y0, y1) x [x0, x1), largest first, so the smaller of two overlapping boxes is
        on top (file order breaks ties). instance: 1-based object number in the file; semantic: 1-based index of
        the object's class in `classes`. 0 is background. The file's own JPEG header is read (nothing is
        decoded): its shape must be the one the boxes were placed on."""
        url = self._urls[k]
        image = _image(url, self._ext)
        shape, orientation = _jpeg_header(_bytes(self._io, image), image)
        if shape[:2] != self._yx:
            raise ValueError(f"{url}: the image of this file ({_name(image)}) is {shape[:2]}, not the first "
                             f"file's {self._yx}, on which open placed every box; all files of one array must "
                             "agree, choose each shape's files with params.numbers / params.skip")
        if self._boxes[k] and orientation not in (None, 1):
            raise ValueError(f"{url}: {image} has Exif orientation {orientation}, so its stored pixels are "
                             "turned against the picture the boxes were drawn on; this snippet cannot tell "
                             "which of the two the box coordinates mean")
        out = np.zeros(self._yx, np.uint16)
        for _, i, x0, y0, x1, y1, name in self._boxes[k]:
            out[y0:y1, x0:x1] = i if self._mode == "instance" else self._classes.index(name) + 1
        return out


def _stem_key(url: str) -> tuple[str, str]:
    """A file's url without its extension, then the extension: `a-1.jpg`, `a-2.jpg` and `a-1.xml`, `a-2.xml` sort
    alike, so an image glob and an annotation glob over the same stems pair plane for plane."""
    head, sep, name = url.rpartition("/")
    stem, dot, ext = name.rpartition(".")
    return (head + sep + stem, ext) if dot else (url, "")


def _expand(urls: tuple[str, ...], io: IO) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching files, sorted by stem; other urls
    pass through, in binding order."""
    out = [u for url in urls for u in sorted(io.expand(url), key=_stem_key)]
    if not out:
        raise ValueError("the urls match no file")
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return out


def _numbers(value: object, name: str) -> set[int]:
    """A list of file numbers and inclusive runs (`7`, `"60-61"`) as the set of numbers."""
    out: set[int] = set()
    if not isinstance(value, list) or not value:
        raise ValueError(f"params.{name} must be a list of file numbers and 'a-b' runs, got {value!r}")
    for item in value:
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", str(item)) if isinstance(item, (int, str)) else None
        if m is None or isinstance(item, bool) or (m[2] is not None and int(m[2]) < int(m[1])):
            raise ValueError(f"params.{name}: {item!r} is not a file number or an 'a-b' run")
        run = range(int(m[1]), int(m[2] or m[1]) + 1)
        if not out.isdisjoint(run):
            raise ValueError(f"params.{name}: {item!r} repeats a number")
        out.update(run)
    return out


def _select(urls: list[str], params: dict) -> list[str]:
    """The files `numbers` names, or all but those `skip` names, in the urls' order. A file's number is the last
    run of digits in its name. Every number listed must be a file's, so a missing file is not passed over."""
    numbers, skip, count = params.get("numbers"), params.get("skip"), params.get("count")
    if numbers is not None and skip is not None:
        raise ValueError("params.numbers and params.skip are two ways to choose the files; set one")
    if numbers is not None or skip is not None:
        which = "numbers" if numbers is not None else "skip"
        want = _numbers(numbers if numbers is not None else skip, which)
        by_number: dict[int, str] = {}
        for url in urls:
            digits = re.findall(r"\d+", _name(url).rpartition("/")[2])
            if not digits:
                raise ValueError(f"{url}: no number in the file name to choose it by")
            if by_number.setdefault(int(digits[-1]), url) != url:
                raise ValueError(f"{url} and {by_number[int(digits[-1])]} have the same file number")
        if missing := sorted(want - set(by_number)):
            raise ValueError(f"params.{which}: no file has the number(s) {_cut([str(n) for n in missing])}; the "
                             f"{len(by_number)} files the urls stand for have the numbers {min(by_number)} to "
                             f"{max(by_number)}")
        urls = [u for n, u in by_number.items() if (n in want) == (numbers is not None)]
        if not urls:
            raise ValueError("params.skip leaves no file")
    if count is not None and (isinstance(count, bool) or count != len(urls)):
        raise ValueError(f"params.count is {count!r}, but the urls and numbers / skip choose {len(urls)} files "
                         f"({_name(urls[0])} to {_name(urls[-1])})")
    return urls


def _paired(io: IO, urls: list[str], ext: str) -> None:
    """Every annotation file that is a zip member has the image of its name in the zip: with the same `count` on
    both arrays, the image glob and the annotation glob then hold the same stems, plane for plane."""
    members: dict[str, set[str]] = {}
    missing = []
    for url in urls:
        zip_url, member = _split(url)
        if member is not None:
            if zip_url not in members:
                members[zip_url] = set(io.list(zip_url))
            if _image(member, ext) not in members[zip_url]:
                missing.append(_image(member, ext))
    if missing:
        raise ValueError(f"{len(missing)} of the {len(urls)} annotation files have no image of their name with "
                         f"the extension params.image_ext = {ext!r} in the zip: {_cut(missing)} is not there. "
                         "The grid of a label plane is its image's")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    mode, classes, ext = p.get("boxes"), p.get("classes"), p.get("image_ext", "jpg")
    overhang, empty_boxes = p.get("overhang"), p.get("empty_boxes")
    if mode is not None and mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {mode!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class strings, got {classes!r}")
    if not (isinstance(ext, str) and re.fullmatch(r"\w+", ext)):
        raise ValueError(f"params.image_ext must be a file extension without the dot, got {ext!r}")
    for key, value in (("overhang", overhang), ("empty_boxes", empty_boxes)):
        if value is not None and not _whole(value):
            raise ValueError(f"params.{key} must be a whole number of 0 or more, got {value!r}")
    urls = _select(_expand(src.urls, io), p)
    head = _bytes(io, urls[0])
    if head.removeprefix(b"\xef\xbb\xbf").lstrip()[:1] != b"<":
        if given := [k for k in LABEL_ONLY if p.get(k) is not None]:
            raise ValueError(f"{urls[0]} is not XML: params.{', params.'.join(given)} apply to annotation files "
                             "only; leave them out for the images")
        return _Images(io, urls, _jpeg_header(head, urls[0])[0])

    objects = [_objects(data, url) for data, url in zip(_annotations(io, urls), urls)]
    found = Counter(obj[0] for file_objects in objects for obj in file_objects)
    total = sum(found.values())
    offers = (f"the {len(urls)} annotation files hold {total} boxes with the class strings (<label>, else <name>) "
              + _cut([f"{name!r} ({n} boxes)" for name, n in sorted(found.items())])) if found else (
              f"the {len(urls)} annotation files hold no <object>")
    if mode is None or not classes:
        raise ValueError(f"{urls[0]} is an XML annotation: set params.boxes ({' or '.join(BOX_MODES)}) and "
                         f"params.classes (every class string the files use, in class id order); {offers}")
    if unknown := sorted(set(found) - set(classes)):
        raise ValueError(f"params.classes {classes} does not list {_cut([repr(name) for name in unknown])}; "
                         f"{offers}. List every one of them, in class id order")
    for url, file_objects in zip(urls, objects):
        if len(file_objects) > ID_MAX:
            raise ValueError(f"{url}: {len(file_objects)} objects exceed uint16 ids")
    _paired(io, urls, ext)
    image = _image(urls[0], ext)
    ny, nx = _jpeg_header(_bytes(io, image), image)[0][:2]
    boxes, empty, over = _placed(urls, objects, ny, nx)
    if wrong := _declared(overhang, empty_boxes, len(urls), total, empty, over, ny, nx):
        raise ValueError(" ALSO: ".join(wrong))
    return _Boxes(io, urls, (ny, nx), boxes, mode, classes, ext)
