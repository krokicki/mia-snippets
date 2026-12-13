"""TIFF and PNG images of differing layout, height and width, each with a Pascal VOC XML of its name beside it,
members of one zip: one image per z plane with its channels or samples as c, and its `<object>` boxes rasterised
on the same plane.

The images of such a deposit come from many microscopes: ImageJ stacks whose pages are the channels (tifffile axes
CYX), RGB TIFFs with the samples in separate planes (SYX) or interleaved (YXS), grey TIFFs (YX) and PNGs. All are
returned as (c, height, width) in the stored values, the kind taken from each file's first bytes.

An array has one shape and one dtype. Its files are those `params.glob` matches, less the ones the params
`channels`, `dtype`, `fits` and `exceeds` leave out, and every plane is a canvas: the largest height and the
largest width among those files. A file sits unchanged at the top left of its plane (file pixel (y, x) is plane
pixel (y, x), so a box's coordinates are plane coordinates) and the rest of the plane is 0. Nothing is cropped or
resampled.

`open_array` reads the zip's directory and the first 64 KiB of every image the glob matches, which hold a PNG's
header, and a TIFF's first image file directory (IFD) where the file begins with it: so the channels, heights,
widths and dtypes are known before any pixel is read, and an error can state them. A TIFF whose first IFD lies
further in, or does not state the whole file (a BigTIFF, pages without ImageJ's or tifffile's description of them),
is read whole there. For
an array of boxes the XMLs of the array's images are read as well. `read` takes each image it is asked for from the
zip in one piece and decodes it.
"""
import json
from collections import Counter
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
DTYPES = ("uint8", "uint16")
SIDECARS = (".xml", ".txt")     # beside an image, with its name: its boxes and its description; never images
TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PNG_SAMPLES = {0: 1, 2: 3, 4: 2, 6: 4}      # PNG colour type -> samples per pixel (3, a palette, is not read)
PAGE_AXES = "CIQS"          # tifffile's letters for a leading axis of channels, of unnamed pages, or of samples
HEAD = 1 << 16              # bytes of an image inflated at open for its header
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
GAP = 1 << 20               # members closer together than io's 1 MiB blocks are read in one request ...
RUN = 8 << 20               # ... of at most this many bytes
# TIFF tags read from the first IFD: width, height, bits per sample, description, samples per pixel, planar
# configuration, sample format; and the bytes of a value of the types they have (BYTE, ASCII, SHORT, LONG)
WIDTH, HEIGHT, BITS, DESCRIPTION, SAMPLES, PLANAR, FORMAT = 256, 257, 258, 270, 277, 284, 339
FIELD = {1: 1, 2: 1, 3: 2, 4: 4}
SHOWN = 30                  # folders, names, kinds or classes listed in an error before it is cut

Kind = tuple[int, int, int, str]            # channels, height, width, dtype name
Box = tuple[str, int, int, int, int, float]     # class name; xmin, ymin, xmax, ymax cut to the image; the XML's area


class _Held:
    """A zip's file with one run of its bytes held in memory, for zipfile to read through. `io` serves every read
    from 1 MiB blocks and zipfile reads a member in small pieces, so a run that is read once is one request (a
    host that limits requests counts each) where the pieces would be one per block; a read outside the run goes
    to the file."""

    def __init__(self, f: BinaryIO):
        self._f, self._start, self._run = f, 0, b""

    def hold(self, start: int, end: int) -> None:
        self._f.seek(start)
        self._start, self._run = start, self._f.read(end - start)      # short at the end of the zip

    def drop(self) -> None:
        self._run = b""

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._f.tell()

    def seek(self, pos: int, whence: int = 0) -> int:
        return self._f.seek(pos, whence)

    def read(self, n: int = -1) -> bytes:
        k = self._f.tell() - self._start
        if 0 <= k and 0 <= n and k + n <= len(self._run):
            self._f.seek(n, 1)
            return self._run[k:k + n]
        return self._f.read(n)


class _Zip:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip, a server without Range)."""

    def __init__(self, url: str, io: IO):
        self.url = url
        try:
            try:                    # a server that ignores Range says so at the first read, of the zip's directory
                self._f = _Held(io.open(url))
                self._zip = ZipFile(self._f)        # zipfile needs seek, tell and read of its file, no more
            except NeedsFetch:
                self._f = _Held(open(io.fetch(url), "rb"))
                self._zip = ZipFile(self._f)
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}): the url names the zip that holds the images and their "
                             "XMLs, and the pattern for the images inside it goes in params.glob") from None
        # a name the directory lists twice is read as zipfile reads it, from its last entry
        self.infos: dict[str, ZipInfo] = {i.filename: i for i in self._zip.infolist() if not i.is_dir()}

    def _span(self, info: ZipInfo, head: bool = False) -> int:
        """The stored bytes that hold a member, or its first HEAD bytes (deflate adds less than SLACK to them)."""
        size = min(info.compress_size, HEAD + SLACK) if head else info.compress_size
        return 30 + len(info.filename.encode()) + SLACK + size

    def read(self, name: str) -> bytes:
        """One member, its bytes taken from the zip in one read; zipfile inflates them and checks the CRC."""
        info = self.infos[name]
        self._f.hold(info.header_offset, info.header_offset + self._span(info))
        try:
            return self._zip.read(info)
        finally:
            self._f.drop()

    def read_all(self, names: list[str], head: bool = False) -> dict[str, bytes]:
        """Many members: the whole of each (small ones, the XMLs), or with `head` its first HEAD bytes (the
        images' headers). Those that lie close together in the zip are read in one piece: a request for a run is
        cheaper than one per member, and the XMLs of a folder are stored one after another."""
        order = sorted((self.infos[n] for n in names), key=lambda i: i.header_offset)
        out: dict[str, bytes] = {}
        k = 0
        while k < len(order):
            start = order[k].header_offset
            end, j = start + self._span(order[k], head), k + 1
            while j < len(order) and order[j].header_offset - end < GAP and order[j].header_offset - start < RUN:
                end, j = max(end, order[j].header_offset + self._span(order[j], head)), j + 1
            self._f.hold(start, end)
            for info in order[k:j]:
                if head:
                    with self._zip.open(info) as member:    # zipfile inflates as far as it is read
                        out[info.filename] = member.read(HEAD)
                else:
                    out[info.filename] = self._zip.read(info)
            k = j
        self._f.drop()
        return out


def _cut(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _offers(names: list[str]) -> str:
    """What the zip holds, as patterns a binding can use: one per folder and extension, with its file count."""
    count: Counter[str] = Counter()
    for name in names:
        folder, slash, base = name.rpartition("/")
        ext = base.rpartition(".")[2] if "." in base[1:] else ""
        count[f"{folder}{slash}*" + (f".{ext}" if ext else "")] += 1
    return _cut([f"'{pattern}' ({n})" for pattern, n in sorted(count.items())])


def _beside(name: str, ext: str) -> str:
    """The sidecar of an image: its name with `ext` for its own extension, in the same folder."""
    folder, slash, base = name.rpartition("/")
    stem, dot, _ = base.rpartition(".")
    return f"{folder}{slash}{stem if dot and stem else base}{ext}"


def _png(data: bytes, name: str) -> Kind:
    """A PNG's kind from its IHDR chunk; nothing is decoded."""
    if len(data) < 29 or data[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk at its start")
    w, h = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    bits, colour = data[24], data[25]
    if colour not in PNG_SAMPLES or bits not in (8, 16):
        raise ValueError(f"{name}: a PNG of colour type {colour} with {bits} bits per sample; this snippet reads "
                         "grey, grey+alpha, RGB and RGBA PNGs of 8 or 16 bits (no palette, no 1, 2 or 4 bits)")
    return PNG_SAMPLES[colour], h, w, f"uint{bits}"


def _tiff_head(head: bytes) -> Kind:
    """A TIFF's kind from its first IFD alone, `head` being the start of the file. LookupError when that does not
    state the whole file: the IFD or a value lies beyond `head`, the file is a BigTIFF, or it has further IFDs
    and no description of what they are (ImageJ's `images=` and `channels=`, tifffile's `{"shape": ...}`)."""
    order = {b"II*\x00": "little", b"MM\x00*": "big"}.get(head[:4])
    at = int.from_bytes(head[4:8], order or "big")
    entries = int.from_bytes(head[at:at + 2], order or "big")
    end = at + 2 + 12 * entries
    if order is None or at < 8 or end + 4 > len(head):
        raise LookupError
    tags: dict[int, tuple[int, ...] | bytes] = {}
    for k in range(at + 2, end, 12):
        tag, kind, count = (int.from_bytes(head[k + i:k + j], order) for i, j in ((0, 2), (2, 4), (4, 8)))
        if tag in (WIDTH, HEIGHT, BITS, DESCRIPTION, SAMPLES, PLANAR, FORMAT):
            size = FIELD.get(kind, 0) * count
            start = k + 8 if size <= 4 else int.from_bytes(head[k + 8:k + 12], order)     # inline, or an offset
            if not size or start + size > len(head):
                raise LookupError
            raw = head[start:start + size]
            tags[tag] = raw if kind == 2 else tuple(
                int.from_bytes(raw[i:i + FIELD[kind]], order) for i in range(0, size, FIELD[kind]))
    last = int.from_bytes(head[end:end + 4], order) == 0
    w, h, samples, planar = (tags.get(t, (d,))[0] for t, d in ((WIDTH, 0), (HEIGHT, 0), (SAMPLES, 1), (PLANAR, 1)))
    bits, formats = set(tags.get(BITS, (1,))), set(tags.get(FORMAT, (1,)))
    if not (w and h and samples) or len(bits) != 1 or formats != {1} or f"uint{min(bits)}" not in DTYPES:
        raise LookupError
    dtype = f"uint{min(bits)}"
    text = tags.get(DESCRIPTION, b"")
    text = text.rstrip(b"\x00").decode("latin-1") if isinstance(text, bytes) else ""
    if text.startswith("ImageJ="):          # a stack: `images` pages, which are channels when `channels` says so
        said = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
        images, channels = said.get("images", "1"), said.get("channels", "1")
        if samples == 1 and images.isdigit() and int(images) > 0 and images in ("1", channels):
            return int(images), h, w, dtype
        if samples > 1 and images == "1":
            return samples, h, w, dtype
    elif text.startswith("{"):              # tifffile's: the shape of the array it saved, in pages of [h, w]
        try:
            said = json.loads(text)
        except ValueError:
            said = None
        shape = said.get("shape") if isinstance(said, dict) and "axes" not in said else None
        if samples == 1 and shape == [h, w]:
            return 1, h, w, dtype
        if (samples == 1 and isinstance(shape, list) and len(shape) == 3 and shape[1:] == [h, w]
                and type(shape[0]) is int and shape[0] > 0):
            return shape[0], h, w, dtype
        if samples > 1 and shape == ([samples, h, w] if planar == 2 else [h, w, samples]):
            return samples, h, w, dtype
    elif last:                              # one page
        return samples, h, w, dtype
    raise LookupError


def _tiff(data: bytes, name: str) -> tuple[tifffile.TiffFile, str, Kind]:
    """A TIFF as tifffile reads it: the opened file, the axes of its one series and its kind. Raises for a file
    that is not one picture with its channels or samples along one axis, saying what it is."""
    try:
        tif = tifffile.TiffFile(BytesIO(data))
        series = tif.series
        axes, shape = series[0].axes, tuple(series[0].shape)
        dtype = np.dtype(series[0].dtype).newbyteorder("=").name
    except Exception as e:      # tifffile raises its own errors, struct.error and others on a damaged file
        raise ValueError(f"{name}: tifffile cannot read it: {type(e).__name__}: {e}") from None
    if dtype not in DTYPES:
        tif.close()
        raise ValueError(f"{name}: dtype {dtype} is not one of {DTYPES}")
    if len(series) == 1 and axes == "YX":
        return tif, axes, (1, *shape, dtype)
    if len(series) == 1 and len(axes) == 3 and axes[0] in PAGE_AXES and axes[1:] == "YX":
        return tif, axes, (*shape, dtype)
    if len(series) == 1 and axes == "YXS":
        return tif, axes, (shape[2], shape[0], shape[1], dtype)
    tif.close()
    raise ValueError(f"{name}: tifffile reads {len(series)} series, the first with axes {axes!r} {shape}; this "
                     "snippet reads files of one series that is one picture: YX, pages that are channels (CYX, "
                     "or IYX and QYX for pages the file does not name), or RGB samples (SYX, YXS). Pages that "
                     "the file calls Z or T are not read as channels")


def _layout(data: bytes, name: str, head: bool = False) -> Kind:
    """A file's kind from its own header, the file taken by its first bytes; no pixel is decoded. With `head`,
    `data` is the start of a longer file, and a TIFF that it does not state raises LookupError."""
    if data[:8] == PNG_MAGIC:
        return _png(data, name)
    if data[:4] in TIFF_MAGIC:
        if head:
            return _tiff_head(data)
        tif, _, kind = _tiff(data, name)
        tif.close()
        return kind
    raise ValueError(f"{name} is neither a TIFF nor a PNG (starts {data[:8]!r}); give params.glob a pattern that "
                     "matches the images only (members ending .xml and .txt are left out as their sidecars)")


def _pixels(data: bytes, name: str) -> np.ndarray:
    """A file's pixels as (channels, height, width), in the stored values and native byte order."""
    if data[:8] == PNG_MAGIC:
        c, h, w, dtype = _png(data, name)
        a = np.asarray(imagecodecs.png_decode(data))
        if a.dtype != np.dtype(dtype) or a.shape not in ((h, w), (h, w, c)) or (a.ndim == 2) != (c == 1):
            raise ValueError(f"{name}: decoded as {a.dtype} {a.shape}, but its header says {c} samples of "
                             f"{h}x{w} {dtype}")
        return a[None] if a.ndim == 2 else np.moveaxis(a, 2, 0)
    if data[:4] not in TIFF_MAGIC:
        _layout(data, name)             # raises, naming what the file starts with
    tif, axes, (c, h, w, dtype) = _tiff(data, name)
    with tif:
        try:
            a = np.asarray(tif.series[0].asarray())
        except Exception as e:
            raise ValueError(f"{name}: tifffile cannot decode it: {type(e).__name__}: {e}") from None
    if axes == "YXS":
        a = np.moveaxis(a, 2, 0)
    return a.reshape(c, h, w).astype(dtype, copy=False)     # the same values, native order


def _whole(node: ElementTree.Element | None, tag: str, name: str) -> int:
    text = node.findtext(tag) if node is not None else None
    try:
        value = float(text)
    except (TypeError, ValueError):
        raise ValueError(f"{name}: <{tag}> is missing or not a number: {text!r}") from None
    if not value.is_integer():
        raise ValueError(f"{name}: <{tag}> {text!r} is not a whole number of pixels")
    return int(value)


def _voc(data: bytes, name: str, ny: int, nx: int) -> list[Box]:
    """The <object> boxes of a Pascal VOC annotation, in file order, for an image of ny rows and nx columns. A
    box is cut to the image: its part beyond an edge is no pixel of the file. A box that the XML gives no height
    or no width keeps its place in the list and covers no pixel; one that lies wholly outside the image raises,
    since boxes drawn on another grid would otherwise vanish."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{name}: XML with a DOCTYPE or entity declaration is refused")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{name}: not an XML file ({e})") from None
    if root.tag != "annotation":
        raise ValueError(f"{name}: root element <{root.tag}>, not a Pascal VOC <annotation>")
    boxes: list[Box] = []
    for obj in root.findall("object"):
        label = (obj.findtext("name") or "").strip()
        if not label:
            raise ValueError(f"{name}: object {len(boxes) + 1} has no <name>")
        bb = obj.find("bndbox")
        x0, y0, x1, y1 = (_whole(bb, t, name) for t in ("xmin", "ymin", "xmax", "ymax"))
        cut = (max(x0, 0), max(y0, 0), min(x1, nx), min(y1, ny))
        if x0 < x1 and y0 < y1 and (cut[0] >= cut[2] or cut[1] >= cut[3]):
            raise ValueError(f"{name}: box {len(boxes) + 1} ({label!r}, x {x0}..{x1}, y {y0}..{y1}) lies outside "
                             f"its {ny}x{nx} (height x width) image")
        boxes.append((label, *cut, float(max(x1 - x0, 0)) * max(y1 - y0, 0)))
    return boxes


class _Planes:
    """One file per z plane, each plane a canvas of zeros with the file at its top left. The last file built is
    kept, so the channels and patches of one file cost one decoding."""
    access = "plane"            # one deflated file per z plane: any region that meets the file costs it whole
    voxel_size_nm = None        # an array holds images of many pixel sizes, and has one value to give

    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self, sizes: list[tuple[int, int]]):
        self._sizes = sizes                                 # (height, width) of each plane's file
        self._last: tuple[int, np.ndarray] | None = None

    def _build(self, k: int) -> np.ndarray:
        """File k without the fill: the array's shape between z and y, then the file's height and width."""
        raise NotImplementedError

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        planes, *inner, rows, cols = (np.atleast_1d(v) for v in asked)
        out = np.zeros((len(planes), *map(len, inner), len(rows), len(cols)), self.dtype)
        for i, k in enumerate(planes.tolist()):
            h, w = self._sizes[k]
            on_y, on_x = rows < h, cols < w
            if out[i].size and on_y.any() and on_x.any():       # a region on the fill reads no file
                if self._last is None or self._last[0] != k:
                    self._last = None                           # two large files are not held at once
                    self._last = (k, self._build(k))
                out[i][..., np.flatnonzero(on_y)[:, None], np.flatnonzero(on_x)] = \
                    self._last[1][np.ix_(*inner, rows[on_y], cols[on_x])]
        return out[tuple(0 if np.ndim(v) == 0 else slice(None) for v in asked)]


class _Images(_Planes):
    """The images: (c, Y, X) per plane."""
    axes = "zcyx"

    def __init__(self, zf: _Zip, members: list[str], kinds: list[Kind], canvas: tuple[int, int]):
        super().__init__([k[1:3] for k in kinds])
        self._zip, self._members, self._kinds = zf, members, kinds
        self.shape = (len(members), kinds[0][0], *canvas)
        self.dtype = np.dtype(kinds[0][3])

    def _build(self, k: int) -> np.ndarray:
        name = f"{self._zip.url}::{self._members[k]}"
        a = _pixels(self._zip.read(self._members[k]), name)
        found = (*a.shape, a.dtype.name)
        if found != self._kinds[k]:
            c, h, w, dtype = self._kinds[k]
            raise ValueError(f"{name}: the file holds {found[0]} channels of {found[1]}x{found[2]} (height x "
                             f"width) {found[3]}, but its header gave {c} channels of {h}x{w} {dtype} at open")
        return a


class _Boxes(_Planes):
    """The boxes of each XML painted on its image's plane, 0 where no box is."""
    axes = "zyx"

    def __init__(self, boxes: list[list[Box]], sizes: list[tuple[int, int]], canvas: tuple[int, int], mode: str,
                 classes: list[str]):
        super().__init__(sizes)
        self._boxes, self._mode = boxes, mode
        self._ids = {label: i + 1 for i, label in enumerate(classes)}
        self.shape = (len(boxes), *canvas)
        self.dtype = np.dtype("uint16" if max(map(len, boxes)) <= 65535 else "uint32")

    def _build(self, k: int) -> np.ndarray:
        """Boxes filled over pixels [ymin, ymax) x [xmin, xmax), largest first (by the area the XML gives, before
        the cut to the image), so the smaller of two overlapping boxes is on top; file order breaks ties, the
        later box on top. instance: 1-based object number in the file; semantic: 1-based index of the object's
        name in `classes`."""
        plane = np.zeros(self._sizes[k], self.dtype)
        boxes = self._boxes[k]
        for i in sorted(range(len(boxes)), key=lambda i: -boxes[i][5]):
            label, x0, y0, x1, y1, _ = boxes[i]
            plane[y0:y1, x0:x1] = i + 1 if self._mode == "instance" else self._ids[label]
        return plane


def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def _kinds(found: list[tuple[str, Kind]]) -> str:
    """What the files offer `channels`, `dtype`, `fits` and `exceeds`: per number of channels and dtype, the
    number of files, the range of their heights and widths (which is the canvas they would get) and one of them."""
    groups: dict[tuple[int, str], list[tuple[str, Kind]]] = {}
    for name, kind in found:
        groups.setdefault((kind[0], kind[3]), []).append((name, kind))
    shown = []
    for (c, dtype), files in sorted(groups.items()):
        hs, ws = [k[1] for _, k in files], [k[2] for _, k in files]
        shown.append(f"channels: {c}, dtype: {dtype} ({len(files)} files, {min(hs)} to {max(hs)} high and "
                     f"{min(ws)} to {max(ws)} wide, canvas [{max(hs)}, {max(ws)}], e.g. {files[0][0]})")
    return _cut(shown)


def _member(url: str) -> str | None:
    """The part of a url after `::` (a zip member), or None."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return None if at < 0 else url[at + 2:]


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, channels, dtype, fits, exceeds = (p.get(k) for k in ("glob", "channels", "dtype", "fits", "exceeds"))
    mode, classes = p.get("boxes"), p.get("classes")
    if len(src.urls) != 1 or any(ch in (_member(src.urls[0]) or "") for ch in "*?["):
        raise ValueError(f"the binding gives one url, the zip that holds the images and their XMLs (got "
                         f"{list(src.urls)}); the member pattern of the images goes in params.glob")
    if channels is not None and (not isinstance(channels, int) or isinstance(channels, bool) or channels < 1):
        raise ValueError(f"params.channels must be a positive whole number, got {channels!r}")
    if dtype is not None and dtype not in DTYPES:
        raise ValueError(f"params.dtype must be one of {DTYPES}, got {dtype!r}")
    for key, value in (("fits", fits), ("exceeds", exceeds)):
        if value is not None and not _size(value):
            raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    if mode is not None and mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (the array is then the boxes; leave it out "
                         f"for the images), got {mode!r}")
    if mode is None and classes is not None:
        raise ValueError(f"params.classes is given without params.boxes: set boxes to one of {BOX_MODES} for the "
                         "array of boxes, or drop classes for the array of images")
    zf = _Zip(src.urls[0], io)
    url, names = zf.url, sorted(zf.infos)
    if not isinstance(glob, str) or not glob:
        raise ValueError("params.glob is required: an fnmatch pattern over the zip's member names for the images "
                         f"(TIFF or PNG), e.g. 'folder/*.tif'; got {glob!r}. {url} holds: {_offers(names)}")
    images = [n for n in names if fnmatchcase(n, glob) and not n.lower().endswith(SIDECARS)]
    if not images:
        raise ValueError(f"params.glob {glob!r} matches no image among the members of {url} (members ending "
                         f".xml and .txt are sidecars, never images). It holds: {_offers(names)}")

    # every image's kind, from its first HEAD bytes where they state it, else from the whole file
    found: list[tuple[str, Kind]] = []
    for n, head in sorted(zf.read_all(images, head=True).items()):
        try:
            found.append((n, _layout(head, f"{url}::{n}", head=len(head) < zf.infos[n].file_size)))
        except LookupError:
            found.append((n, _layout(zf.read(n), f"{url}::{n}")))

    kept = [(n, k) for n, k in found if channels in (None, k[0]) and dtype in (None, k[3])]
    if not kept:
        raise ValueError(f"no image that params.glob {glob!r} matches has channels: {channels}, dtype: {dtype}. "
                         f"The {len(found)} images are: {_kinds(found)}")
    if len({(k[0], k[3]) for _, k in kept}) > 1:
        raise ValueError(f"the {len(kept)} images of one array must have one number of channels and one dtype. "
                         f"Give params.channels and params.dtype to choose the images of one kind (the others "
                         f"are left out, for another array), or a narrower params.glob. They are: {_kinds(kept)}")
    left = ""
    for key, size, keep in (("fits", fits, lambda k, s: k[1] <= s[0] and k[2] <= s[1]),
                            ("exceeds", exceeds, lambda k, s: k[1] > s[0] or k[2] > s[1])):
        if size is not None:
            rest = [(n, k) for n, k in kept if keep(k, size)]
            if not rest:
                raise ValueError(f"no image is left by params.{key} {size}{left}: {_kinds(kept)}")
            left += f" (params.{key} {size} left out {len(kept) - len(rest)} of {len(kept)})"
            kept = rest
    members, kinds = [n for n, _ in kept], [k for _, k in kept]
    canvas = (max(k[1] for k in kinds), max(k[2] for k in kinds))
    if mode is None:
        return _Images(zf, members, kinds, canvas)

    xmls = {n: _beside(n, ".xml") for n in members if _beside(n, ".xml") in zf.infos}
    lone = [n for n in members if n not in xmls]
    if lone:
        raise ValueError(f"{len(lone)} of the array's {len(members)} images have no XML of their name beside "
                         f"them: {_cut(lone)}. A plane of boxes is the XML of its image; give params.glob (and "
                         "the raw array it pairs with) a pattern without these images")
    sidecars = zf.read_all(sorted(xmls.values()))
    boxes = [_voc(sidecars[xmls[n]], f"{url}::{xmls[n]}", *k[1:3]) for n, k in kept]
    used = Counter(label for file in boxes for label, *_ in file)
    offer = _cut([f"{label!r} ({n})" for label, n in sorted(used.items())])
    if not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
            and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes is required with params.boxes: every object <name> the XMLs use, as a "
                         f"list of distinct names in class id order, got {classes!r}. The XMLs of the array's "
                         f"{len(members)} images use, with their object counts: {offer}")
    unknown = sorted(label for label in used if label not in classes)
    if unknown:
        raise ValueError(f"params.classes {classes} lacks {unknown}, which the XMLs use. The XMLs of the array's "
                         f"{len(members)} images use, with their object counts: {offer}")
    return _Boxes(boxes, [k[1:3] for k in kinds], canvas, mode, classes)
