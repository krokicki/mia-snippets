"""TIFF and PNG images of one zip, each with a Pascal VOC XML of its name beside it that states NO `<size>`: one
image per z plane (its channels as c), or the XML's `<object>` boxes rasterised on the same plane.

The urls are the images, as member globs of the zip (`<zip url>::<folder>/*.tif`). The XML of an image is the
member of the same name with `.xml` in place of the extension. Such an XML does not say how large its image is,
so the snippet reads every matched image's own header at open (a PNG's IHDR, a TIFF's first IFD: the start of the
deflated member is inflated from a range read of the zip, and only a TIFF whose first IFD does not lie at its
start, or does not say how many pages follow, is fetched whole). It then knows each file's height, width, channel
count and sample type, and an array has one of each: `params.channels` and `params.dtype` take the files of one
channel count and one sample type, and `params.size` takes the files of one `[height, width]` as they are, or
with `canvas` all of them on planes of the largest height and width, each file unchanged at the top left of its
plane (file pixel (y, x) is plane pixel (y, x), so a box's coordinates are plane coordinates) with 0 beyond it.
A param that is needed and missing, or that fits no file, raises with what the files are.

Without `params.boxes` the array is the images, `zcyx`; with it the array is the boxes, `zyx` uint16, filled with
an object number (`instance`) or a class id (`semantic`, by `params.classes`). `read` fetches the one member a
plane needs and decodes only the TIFF strips or tiles that the region meets; a plane of boxes costs no bytes.
"""
import json
from collections import Counter
from io import BufferedReader, BytesIO, RawIOBase
from typing import NamedTuple
from xml.etree import ElementTree
from zipfile import ZipFile

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
CANVAS = "canvas"
GLOB_CHARS = "*?["
TIFF_EXT, PNG_EXT = (".tif", ".tiff"), (".png",)
HEAD = 1 << 16          # bytes from the start of an image that are read for its header
BUFFER = 1 << 17        # the zip is read through a buffer of this size: a header costs one or two 1 MiB blocks
BLOCK = 1 << 20         # `io` reads and keeps a range-read file in blocks of this size
RUN = 8                 # adjacent blocks that are read at once
SHOWN = 40              # folders, file names or sizes listed in an error before it is cut
SHOWN_CLASSES = 300     # class names: the binding copies them from the error, so they are not cut early
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 33           # the signature and the IHDR chunk
PNG_COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
PNG_SAMPLES = {0: 1, 2: 3}      # the colour types this snippet reads, and their samples per pixel
MINISBLACK, RGB, PALETTE = 1, 2, 3      # the TIFF photometric interpretations this snippet reads

# class name; xmin, ymin, xmax, ymax as the XML gives them
Box = tuple[str, int, int, int, int]


class _Layout(NamedTuple):
    """What an image's header says: `channels` planes of height x width. `form` is how they are stored: `png`,
    `pages` (a TIFF of one grey page per channel) or `samples` (a TIFF of one page with the channels as the
    samples of a pixel, RGB for example)."""
    height: int
    width: int
    channels: int
    dtype: str
    form: str

    def offer(self) -> str:
        stored = {"png": "a PNG", "pages": "a TIFF of one grey page per channel",
                  "samples": "a TIFF of one page, the channels being the samples of a pixel"}[self.form]
        return f"{self.channels} channel(s) of {self.height}x{self.width} (height x width), {self.dtype}, {stored}"


# -- the zip and its members

def _split(url: str) -> tuple[str, str | None]:
    """(zip url, member or glob) of `<zip>::<member>`; (url, None) for a url without a member."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return (url, None) if at < 0 else (url[:at], url[at + 2:])


def _open_zip(url: str, io: IO) -> tuple[ZipFile, RawIOBase | None]:
    """The zip at `url`, read by range when it can be (in the 1 MiB blocks `io` keeps), else staged whole (a
    deflated inner zip, a server without Range). With it the range file itself, where there is one."""
    try:
        fh = io.open(url)
    except NeedsFetch:
        return ZipFile(io.fetch(url)), None
    if not isinstance(fh, RawIOBase):       # a local file: the zip is in the cache
        return ZipFile(fh), None
    # zipfile reads a member in many small pieces; one buffer serves a header, or a run of small XMLs
    return ZipFile(BufferedReader(fh, BUFFER)), fh


def _warm(raw: RawIOBase | None, zf: ZipFile, wanted: list[tuple[str, int | None]]) -> None:
    """Reads, in as few requests as can be, the blocks of the zip that the starts of the `wanted` members lie in
    ((member, how many of its bytes are read; None for all)). `io` fetches a block whole for any byte of it, and
    one request for a run of adjacent blocks; read member by member, each block would be a request of its own,
    and a host that limits requests counts them. No block is read that the members do not need."""
    if raw is None:
        return
    blocks: set[int] = set()
    for member, length in wanted:
        info = zf.getinfo(member)
        need = 30 + len(info.filename.encode()) + 256 + min(info.compress_size, info.compress_size
                                                             if length is None else length + 1024)
        end = info.header_offset + BUFFER * -(-need // BUFFER)      # the buffer is filled whole
        blocks.update(range(info.header_offset // BLOCK, min(end, zf.start_dir) // BLOCK + 1))
    run: list[int] = []
    for block in sorted(blocks) + [-1]:
        if run and (block != run[-1] + 1 or len(run) == RUN):
            raw.seek(run[0] * BLOCK)
            raw.read(len(run) * BLOCK)
            run = []
        run.append(block)


def _cut(items: list[str], shown: int = SHOWN) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items) - shown} more)" if len(items) > shown else "")


def _xml_of(member: str) -> str:
    return member[:member.rfind(".")] + ".xml"


def _offers(names: list[str], zip_url: str) -> str:
    """The images the zip holds, as urls a binding can use: one glob per folder and extension, with its file
    count and how many of the files have an XML beside them."""
    have = set(names)
    count: Counter[str] = Counter()
    paired: Counter[str] = Counter()
    for name in names:
        folder, slash, base = name.rpartition("/")
        dot = base.rfind(".")
        if dot <= 0 or base[dot:].lower() not in TIFF_EXT + PNG_EXT:
            continue
        pattern = f"{folder}{slash}*{base[dot:]}"
        count[pattern] += 1
        paired[pattern] += _xml_of(name) in have
    if not count:
        return f"{zip_url} holds no .tif, .tiff or .png member"
    return (f"{zip_url} holds these images (files, and how many of them have an XML of their name beside them): "
            + _cut([f"'{zip_url}::{p}' ({n}, {paired[p]} with XML)" for p, n in sorted(count.items())]))


def _members(urls: list[str], io: IO) -> tuple[str, list[str]]:
    """(zip url, image members in name order) that the urls stand for. Every url is `<zip>::<member or glob>` of
    one zip and matches TIFF and PNG files only."""
    zips = {_split(url)[0] for url in urls}
    if len(zips) != 1:
        raise ValueError(f"the urls must name the images of one zip, as `<zip url>::<member or glob>`, got "
                         f"{len(zips)} containers: {_cut(sorted(zips))}")
    zip_url = zips.pop()
    if any(_split(url)[1] is None for url in urls):
        raise ValueError(f"the urls name the images, as `<zip url>::<member or glob>` (fnmatch syntax, `*` also "
                         f"crosses `/`), not the zip alone; the XML of each image is found beside it. "
                         f"{_offers(io.list(zip_url), zip_url)}")
    members: set[str] = set()
    for url in urls:
        try:
            found = io.expand(url)
        except ValueError:      # a glob that matches nothing
            raise ValueError(f"{url} matches no member. {_offers(io.list(zip_url), zip_url)}") from None
        members.update(_split(u)[1] or "" for u in found)
    other = sorted(m for m in members if not m.lower().endswith(TIFF_EXT + PNG_EXT))
    if other:
        raise ValueError(f"the urls must match images only (.tif, .tiff, .png), but they also match {len(other)} "
                         f"other member(s): {_cut(other)}. The XML of an image is found by its name and is not "
                         f"given. {_offers(io.list(zip_url), zip_url)}")
    return zip_url, sorted(members)


# -- headers

def _png_layout(head: bytes, name: str) -> _Layout:
    """A PNG's layout from its IHDR, which is its first chunk; nothing is decoded. Anything but 8- or 16-bit grey
    or RGB raises, saying what the file is."""
    if head[:8] != PNG_MAGIC:
        raise ValueError(f"{name} is not a PNG (starts {head[:4]!r})")
    if len(head) < PNG_HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk at its start")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    depth, colour = head[24], head[25]
    if colour not in PNG_SAMPLES or depth not in (8, 16):
        raise ValueError(f"{name}: a {depth}-bit {PNG_COLOURS.get(colour, f'colour type {colour}')} PNG; this "
                         "snippet reads 8- and 16-bit grey and RGB PNGs only (no palette, no alpha, no 1-, 2- or "
                         "4-bit samples)")
    return _Layout(height, width, PNG_SAMPLES[colour], "uint8" if depth == 8 else "uint16", "png")


def _first_ifd(head: bytes, tif: tifffile.TiffFile) -> tuple[int, int] | None:
    """(the end of the first IFD, the offset of the next IFD or 0) read from the start of a TIFF, or None when
    the first IFD does not lie inside `head`."""
    order = "little" if tif.byteorder == "<" else "big"
    at = tif.pages[0].offset
    count_size, entry, offset_size = (8, 20, 8) if tif.is_bigtiff else (2, 12, 4)
    if at + count_size > len(head):
        return None
    end = at + count_size + entry * int.from_bytes(head[at:at + count_size], order)
    if end + offset_size > len(head):
        return None
    return end + offset_size, int.from_bytes(head[end:end + offset_size], order)


def _page_kind(page: tifffile.TiffPage, name: str, imagej: bool) -> tuple[int, int, int, str]:
    """(height, width, samples per pixel, dtype) of a TIFF page; a page this snippet does not read raises. The
    samples of a pixel are channels, whatever the file calls them (the fourth sample of an RGB page, which TIFF
    calls an extra sample, is a fourth channel). A page with a colour map is read only in an ImageJ file, where
    the map is the colour a channel is displayed in and the stored values are its intensities."""
    dtype = np.dtype(page.dtype).newbyteorder("=") if page.dtype is not None else None
    samples, photometric = page.samplesperpixel, int(page.photometric)
    if dtype is None or dtype.kind not in "ui" or dtype.itemsize > 4:
        raise ValueError(f"{name}: samples of {page.dtype} ({page.bitspersample} bits) are not read; this snippet "
                         "reads unsigned and signed integers of 8, 16 or 32 bits")
    if not (photometric in (MINISBLACK, RGB) or (photometric == PALETTE and imagej and samples == 1)):
        raise ValueError(f"{name}: a page of {samples} sample(s) per pixel, photometric "
                         f"{getattr(page.photometric, 'name', photometric)}; this snippet reads grey pages "
                         "(MINISBLACK), pages of several samples (RGB) and, in ImageJ files only, grey pages "
                         "with a display colour map (PALETTE)")
    return page.imagelength, page.imagewidth, samples, dtype.name


def _stack_dims(tif: tifffile.TiffFile) -> tuple[int, int, int, int] | None:
    """(images, channels, slices, frames) of an ImageJ TIFF's description, or None in any other TIFF."""
    meta = tif.imagej_metadata if tif.is_imagej else None
    if not isinstance(meta, dict):
        return None
    try:
        return tuple(int(meta.get(key, 1)) for key in ("images", "channels", "slices", "frames"))
    except (TypeError, ValueError):
        return None


def _described_pages(page: tifffile.TiffPage) -> int | None:
    """The number of grey pages that tifffile's description of the array it saved states ({"shape": [pages,
    height, width]}, in the first page), or None."""
    try:
        found = json.loads(page.description) if page.description[:1] == "{" else None
    except ValueError:
        return None
    shape = found.get("shape") if isinstance(found, dict) else None
    if (isinstance(shape, list) and len(shape) == 3 and all(type(n) is int for n in shape) and shape[0] > 0
            and shape[1:] == [page.imagelength, page.imagewidth]):
        return shape[0]
    return None


def _tiff_layout(tif: tifffile.TiffFile, name: str, head: bytes | None) -> _Layout | None:
    """The layout of an opened TIFF. With `head`, `tif` is only the start of a file: None where its first IFD is
    not inside it or does not say how many pages the file has (the file is then fetched whole). A file this
    snippet does not read raises, saying what it is."""
    if head is not None:
        ifd = _first_ifd(head, tif)
        if ifd is None:
            return None
        page = tif.pages[0]
        # the values that do not fit an IFD entry (the description, the bits of three samples) lie elsewhere
        if any(tag.valueoffset + 8 * max(tag.count, 1) > len(head) for tag in page.tags.values()
               if tag.name in ("ImageDescription", "BitsPerSample", "SampleFormat")):
            return None
    else:
        ifd, page = None, tif.pages[0]
    height, width, samples, dtype = _page_kind(page, name, tif.is_imagej)
    dims = _stack_dims(tif)
    if dims is not None and (dims[2] > 1 or dims[3] > 1):
        raise ValueError(f"{name}: an ImageJ stack of {dims[2]} slices and {dims[3]} frames ({dims[0]} images, "
                         f"{dims[1]} channels); this snippet reads 2D images, whose pages are channels")
    if head is not None:
        if ifd[1] == 0:
            pages = 1
        elif dims is not None and dims[0] == dims[1] > 1 and samples == 1:
            pages = dims[0]       # ImageJ says so in the first page; checked against the file when it is read
        elif dims is None and samples == 1 and _described_pages(page) is not None:
            pages = _described_pages(page)      # tifffile says so; checked likewise
        else:
            return None
    else:
        pages = len(tif.pages)
        for i in range(1, pages):
            if _page_kind(tif.pages[i], f"{name} (page {i})", tif.is_imagej) != (height, width, samples, dtype):
                raise ValueError(f"{name}: page {i} is not like page 0 ({tif.pages[i].shape} {tif.pages[i].dtype}, "
                                 f"page 0 {page.shape} {page.dtype}); this snippet reads the pages of a file as "
                                 "the channels of one image, which have one size and type (no pyramid levels, "
                                 "no thumbnails)")
    if pages > 1 and samples > 1:
        raise ValueError(f"{name}: {pages} pages of {samples} samples each; this snippet reads one page of several "
                         "samples, or several grey pages, as the channels of one image")
    if samples > 1:
        return _Layout(height, width, samples, dtype, "samples")
    return _Layout(height, width, pages, dtype, "pages")


def _box(page: tifffile.TiffPage, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """Rows y0:y1 and columns x0:x1 of a page as (rows, columns, samples): only the strips or tiles that meet the
    box are read and decoded."""
    out = np.zeros((y1 - y0, x1 - x0, page.samplesperpixel), np.dtype(page.dtype).newbyteorder("="))
    fh = page.parent.filehandle
    for i, (offset, count) in enumerate(zip(page.dataoffsets, page.databytecounts)):
        _, (s, _, y, x, _), (_, h, w, _) = page.decode(None, i)     # where segment i lies; nothing is decoded
        ya, yb, xa, xb = max(y, y0), min(y + h, y1), max(x, x0), min(x + w, x1)
        if ya >= yb or xa >= xb or not count:
            continue
        fh.seek(offset)
        seg = page.decode(fh.read(count), i, jpegtables=page.jpegtables)[0]     # (1, rows, columns, samples)
        out[ya - y0:yb - y0, xa - x0:xb - x0, s:s + seg.shape[3]] = seg[0, ya - y:yb - y, xa - x:xb - x]
    return out


class _Files:
    """The images of one zip and what their headers say."""

    def __init__(self, io: IO, zip_url: str, zf: ZipFile, raw: RawIOBase | None, members: list[str]):
        self._io, self._zip_url, self._zf, self.members = io, zip_url, zf, members
        self._last: tuple[int, tifffile.TiffFile | np.ndarray] | None = None
        _warm(raw, zf, [(m, PNG_HEAD if m.lower().endswith(PNG_EXT) else HEAD) for m in members])
        self.layouts = [self._measure(k) for k in range(len(members))]

    def url(self, k: int) -> str:
        return f"{self._zip_url}::{self.members[k]}"

    def _measure(self, k: int) -> _Layout:
        """File k's layout from the start of its member, or from the whole file where a TIFF's first IFD is not
        there or does not tell its pages."""
        name = self.url(k)
        png = self.members[k].lower().endswith(PNG_EXT)
        with self._zf.open(self.members[k]) as fh:      # a deflated member is inflated as far as it is read
            head = fh.read(PNG_HEAD if png else HEAD)
        if png:
            return _png_layout(head, name)
        layout = None
        try:
            with tifffile.TiffFile(BytesIO(head)) as tif:
                layout = _tiff_layout(tif, name, head)
        except tifffile.TiffFileError as e:
            raise ValueError(f"{name} is not a TIFF file ({e})") from None
        except ValueError:          # a TIFF that this snippet does not read
            raise
        except Exception:           # cut short inside its first IFD or a value of it
            layout = None
        if layout is None:
            with tifffile.TiffFile(self._io.fetch(name)) as tif:
                layout = _tiff_layout(tif, name, None)
        return layout

    def _tiff(self, k: int) -> tifffile.TiffFile:
        """File k fetched and opened; the last one stays open, so the channels and patches of a file cost one
        fetch. Its layout must be the one its header gave at open."""
        last = self._last
        if last is None or last[0] != k:
            if last is not None and isinstance(last[1], tifffile.TiffFile):
                last[1].close()
            self._last = None
            tif = tifffile.TiffFile(self._io.fetch(self.url(k)))
            try:
                layout = _tiff_layout(tif, self.url(k), None)
                if layout != self.layouts[k]:
                    raise ValueError(f"{self.url(k)}: read whole it is {layout.offer()}, but its first IFD "
                                     f"stated {self.layouts[k].offer()}")
            except BaseException:
                tif.close()
                raise
            last = self._last = (k, tif)
        return last[1]

    def _png(self, k: int) -> np.ndarray:
        """File k decoded as (channels, height, width); a PNG is one deflate stream and is decoded whole. The
        last one is kept."""
        last = self._last
        if last is None or last[0] != k:
            if last is not None and isinstance(last[1], tifffile.TiffFile):
                last[1].close()
            self._last = None
            data = self._io.fetch(self.url(k)).read_bytes()
            lay = self.layouts[k]
            if _png_layout(data[:PNG_HEAD], self.url(k)) != lay:
                raise ValueError(f"{self.url(k)}: read whole, its header is not the one read at open")
            img = np.asarray(imagecodecs.png_decode(data))
            want = (lay.height, lay.width, 3) if lay.channels == 3 else (lay.height, lay.width)
            if img.dtype != np.dtype(lay.dtype) or img.shape != want:
                # e.g. a tRNS chunk, which the decoder turns into an alpha sample the IHDR does not announce
                raise ValueError(f"{self.url(k)}: decoded as {img.dtype} {img.shape}, not the {lay.dtype} {want} "
                                 "its header announces (a transparency chunk?); this snippet reads plain grey "
                                 "and RGB PNGs only")
            last = self._last = (k, np.moveaxis(img, 2, 0) if img.ndim == 3 else img[None])
        return last[1]

    def box(self, k: int, channels: list[int], y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Channels `channels`, rows y0:y1 and columns x0:x1 of file k (a box inside the file), as
        (channels, rows, columns)."""
        lay = self.layouts[k]
        if lay.form == "png":
            return self._png(k)[channels, y0:y1, x0:x1]
        tif = self._tiff(k)
        if lay.form == "samples":
            return np.moveaxis(_box(tif.pages[0], y0, y1, x0, x1), 2, 0)[channels]
        return np.stack([_box(tif.pages[c], y0, y1, x0, x1)[:, :, 0] for c in channels])


# -- arrays

def _span(index: int | slice, n: int) -> tuple[range, int | slice]:
    """An index along an axis of length n as (the positions it takes, the index that picks them from the run of
    positions between the lowest and the highest of them)."""
    if isinstance(index, slice):
        taken = range(n)[index]
        return taken, slice(None, None, taken.step)
    taken = range(n)[index:index + 1] if 0 <= index < n else range(n)[index:][:1]
    if not taken:
        raise IndexError(f"index {index} is out of bounds for an axis of size {n}")
    return taken, 0


class _Stack:
    """One file per z plane, each plane a canvas of zeros with the file at its top left (the canvas is the
    file's own size where the array holds one size)."""
    access = "plane"            # any y/x region of a plane costs fetching its file, a deflated zip member
    voxel_size_nm = None        # see the README: the pixel size differs from file to file and is not reported

    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def _part(self, k: int, channels: list[int], y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Channels `channels`, rows y0:y1 and columns x0:x1 of plane k as (channels, rows, columns)."""
        raise NotImplementedError

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        has_c = "c" in self.axes
        ny, nx = self.shape[-2:]
        cs, pick_c = _span(region.get("c", slice(None)), self.shape[1]) if has_c else (range(1), 0)
        ys, pick_y = _span(region.get("y", slice(None)), ny)
        xs, pick_x = _span(region.get("x", slice(None)), nx)
        pick = (pick_c if isinstance(pick_c, int) else slice(None), pick_y, pick_x)

        def plane(k: int) -> np.ndarray:
            if len(cs) and len(ys) and len(xs):
                part = self._part(k, list(cs), min(ys[0], ys[-1]), max(ys[0], ys[-1]) + 1,
                                  min(xs[0], xs[-1]), max(xs[0], xs[-1]) + 1)
            else:               # an empty range, as numpy
                part = np.zeros((len(cs), len(ys), len(xs)), self.dtype)
            return part[pick]

        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return np.array(plane(_span(z, self.shape[0])[0][0]))      # a copy, never a view of a kept file
        planes = [plane(k) for k in range(self.shape[0])[z]]
        if not planes:
            return np.zeros((0, *np.zeros((len(cs), len(ys), len(xs)), self.dtype)[pick].shape), self.dtype)
        return np.stack(planes)


class _Images(_Stack):
    """The images: (channels, Y, X) per plane."""
    axes = "zcyx"

    def __init__(self, files: _Files, chosen: list[int], canvas: tuple[int, int]):
        self._files, self._chosen = files, chosen
        first = files.layouts[chosen[0]]
        self.shape = (len(chosen), first.channels, *canvas)
        self.dtype = np.dtype(first.dtype)

    def _part(self, k: int, channels: list[int], y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        lay = self._files.layouts[self._chosen[k]]
        out = np.zeros((len(channels), y1 - y0, x1 - x0), self.dtype)
        yb, xb = min(y1, lay.height), min(x1, lay.width)       # the part of the box that the file holds
        if y0 < yb and x0 < xb:
            out[:, :yb - y0, :xb - x0] = self._files.box(self._chosen[k], channels, y0, yb, x0, xb)
        return out


class _Boxes(_Stack):
    """The boxes of each XML painted on its plane: uint16, 0 where no box is."""
    axes = "zyx"
    dtype = np.dtype("uint16")

    def __init__(self, boxes: list[list[Box]], sizes: list[tuple[int, int]], canvas: tuple[int, int], mode: str,
                 classes: list[str]):
        self._boxes, self._sizes, self._mode = boxes, sizes, mode
        self._ids = {label: i + 1 for i, label in enumerate(classes)}
        self.shape = (len(boxes), *canvas)

    def _part(self, k: int, channels: list[int], y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Boxes filled over pixels [ymin, ymax) x [xmin, xmax), cut to the image, largest first (by the area
        the XML gives), so the smaller of two overlapping boxes is on top; file order breaks ties, the later box
        on top. instance: 1-based object number in the file; semantic: 1-based index of the object's name in
        `classes`."""
        out = np.zeros((1, y1 - y0, x1 - x0), self.dtype)
        boxes, (ny, nx) = self._boxes[k], self._sizes[k]
        for i in sorted(range(len(boxes)), key=lambda i: -(boxes[i][3] - boxes[i][1]) * (boxes[i][4] - boxes[i][2])):
            label, xa, ya, xb, yb = boxes[i]
            ya, yb, xa, xb = max(ya, 0, y0), min(yb, ny, y1), max(xa, 0, x0), min(xb, nx, x1)
            if ya < yb and xa < xb:
                out[0, ya - y0:yb - y0, xa - x0:xb - x0] = i + 1 if self._mode == "instance" else self._ids[label]
        return out


# -- annotations

def _whole(node: ElementTree.Element | None, tag: str, name: str) -> int:
    text = node.findtext(tag) if node is not None else None
    try:
        value = float(text)
    except (TypeError, ValueError):
        raise ValueError(f"{name}: <{tag}> is missing or not a number: {text!r}") from None
    if not value.is_integer():
        raise ValueError(f"{name}: <{tag}> {text!r} is not a whole number of pixels")
    return int(value)


def _voc(data: bytes, name: str) -> list[Box]:
    """The <object> boxes of a Pascal VOC annotation, in file order. <size>, where a file has one, is not read
    (the grid is the image's own), nor are <filename>, <path> and <folder>: they name the file the annotator
    had."""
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
        boxes.append((label, *(_whole(bb, t, name) for t in ("xmin", "ymin", "xmax", "ymax"))))
    return boxes


def _check_boxes(boxes: list[Box], name: str, height: int, width: int) -> None:
    """A box that has an area and no pixel of it inside the image raises: the boxes are then not on this image's
    grid. A box without area (xmin = xmax or ymin = ymax, a click that drew nothing) is no pixel anywhere and is
    let be; one that reaches past an edge is cut to the image when it is painted."""
    for i, (label, x0, y0, x1, y1) in enumerate(boxes):
        if x0 < x1 and y0 < y1 and (max(x0, 0) >= min(x1, width) or max(y0, 0) >= min(y1, height)):
            raise ValueError(f"{name}: box {i + 1} ({label!r}, x {x0}..{x1}, y {y0}..{y1}) lies outside its "
                             f"image, which is {height}x{width} (height x width) by its header; the boxes of "
                             "this file are not on its image's grid")


# -- which files an array holds

def _choose(params: dict, layouts: list[_Layout], members: list[str]) -> list[int]:
    """The files the array holds, as indices into the sorted members: those of `params.channels` and
    `params.dtype`, and of them those of `params.size` or, with `canvas`, all. A param that is needed and
    missing, or that fits no file, raises with what the files are."""
    channels, dtype, size = params.get("channels"), params.get("dtype"), params.get("size")
    kinds: dict[tuple[int, str], list[int]] = {}
    for k, lay in enumerate(layouts):
        kinds.setdefault((lay.channels, lay.dtype), []).append(k)

    def sizes_of(ks: list[int]) -> str:
        count = Counter((layouts[k].height, layouts[k].width) for k in ks)
        first = {s: next(members[k] for k in ks if (layouts[k].height, layouts[k].width) == s) for s in count}
        return _cut([f"[{h}, {w}] ({n} file(s), the first {first[h, w].rpartition('/')[2]})"
                     for (h, w), n in sorted(count.items(), key=lambda item: (-item[1], item[0]))])

    def canvas_of(ks: list[int]) -> str:
        return f"[{max(layouts[k].height for k in ks)}, {max(layouts[k].width for k in ks)}]"

    offer = (f"The {len(layouts)} matched images are, by their headers: " + "; ".join(
        f"channels {c}, dtype {d}: {len(ks)} file(s) of {len({layouts[k][:2] for k in ks})} size(s) [height, "
        f"width], canvas {canvas_of(ks)}, sizes {sizes_of(ks)}" for (c, d), ks in sorted(kinds.items())))
    if channels is not None and (type(channels) is not int or channels not in {c for c, _ in kinds}):
        raise ValueError(f"params.channels {channels!r} is the channel count of no matched image. {offer}")
    if dtype is not None and (not isinstance(dtype, str) or dtype not in {d for _, d in kinds}):
        raise ValueError(f"params.dtype {dtype!r} is the sample type of no matched image. {offer}")
    kept = {kind: ks for kind, ks in kinds.items()
            if channels in (None, kind[0]) and dtype in (None, kind[1])}
    if not kept:
        raise ValueError(f"no matched image has params.channels {channels} and params.dtype {dtype!r}. {offer}")
    if len(kept) > 1:
        raise ValueError("the images differ in channel count or sample type and an array has one of each: give "
                         f"params.channels{'' if len({c for c, _ in kept}) > 1 else ' (not needed here)'} and "
                         f"params.dtype{'' if len({d for _, d in kept}) > 1 else ' (not needed here)'} to take "
                         f"the files of one kind, the same for an array of images and its boxes. {offer}")
    chosen = next(iter(kept.values()))
    how = (f"`size: [height, width]` takes the files of one size as they are, one array per size; `size: "
           f"{CANVAS}` takes all of them, each at the top left of a plane of the largest height and width "
           f"({canvas_of(chosen)}), 0 beyond the file. {offer}")
    if size is None:
        if len({layouts[k][:2] for k in chosen}) > 1:
            raise ValueError(f"params.size is required here: the images are of several sizes and an array has "
                             f"one shape. {how}")
        return chosen
    if size == CANVAS:
        return chosen
    if not (isinstance(size, (list, tuple)) and len(size) == 2 and all(type(n) is int for n in size)):
        raise ValueError(f"params.size must be [height, width] or '{CANVAS}', got {size!r}. {how}")
    of_size = [k for k in chosen if layouts[k][:2] == tuple(size)]
    if not of_size:
        raise ValueError(f"params.size {list(size)} is the size of no image of the chosen kind. {how}")
    return of_size


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    mode, classes = params.get("boxes"), params.get("classes")
    if mode is not None and mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (the array is then the boxes; leave it out "
                         f"for the images), got {mode!r}")
    if mode is None and classes is not None:
        raise ValueError(f"params.classes is given without params.boxes: set boxes to one of {BOX_MODES} for the "
                         "array of boxes, or drop classes for the array of images")
    zip_url, members = _members(list(src.urls), io)
    zf, raw = _open_zip(zip_url, io)
    have = set(zf.namelist())
    lone = [m for m in members if _xml_of(m) not in have]
    if lone:
        raise ValueError(f"{zip_url}: {len(lone)} of the {len(members)} matched images have no XML of their name "
                         f"beside them ({_cut(lone)}); a plane is an image and its boxes, so give urls that "
                         f"match annotated images only. {_offers(sorted(have), zip_url)}")
    files = _Files(io, zip_url, zf, raw, members)
    chosen = _choose(params, files.layouts, members)
    sizes = [files.layouts[k][:2] for k in chosen]
    canvas = (max(h for h, _ in sizes), max(w for _, w in sizes))
    if mode is None:
        return _Images(files, chosen, canvas)
    # every matched image's XML, in the order the zip stores them (a run of small members is a few blocks read
    # once), whatever the array holds: one list of names then gives the arrays of every kind and size the same ids
    parsed: dict[int, list[Box]] = {}
    _warm(raw, zf, [(_xml_of(m), None) for m in members])
    for k in sorted(range(len(members)), key=lambda k: zf.getinfo(_xml_of(members[k])).header_offset):
        xml = _xml_of(members[k])
        parsed[k] = _voc(zf.read(xml), f"{zip_url}::{xml}")
    every = Counter(label for boxes in parsed.values() for label, *_ in boxes)
    offer = ("The XMLs of the matched images (of every kind and size) use, with their object counts: "
             + _cut([f"{label!r} ({n})" for label, n in sorted(every.items())], SHOWN_CLASSES))
    if not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
            and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes is required with params.boxes: every object <name> the XMLs use, as a "
                         f"list of distinct names in class id order, got {classes!r}. {offer}")
    boxes = [parsed[k] for k in chosen]
    for k in chosen:
        _check_boxes(parsed[k], f"{zip_url}::{_xml_of(members[k])}", *files.layouts[k][:2])
    unknown = sorted({label for file in boxes for label, *_ in file} - set(classes))
    if unknown:
        raise ValueError(f"params.classes {classes} lacks {unknown}, which the XMLs of this array use. {offer}")
    most = max(range(len(boxes)), key=lambda i: len(boxes[i]))
    if len(boxes[most]) > 65535 or len(classes) > 65535:
        raise ValueError(f"{zip_url}::{_xml_of(members[chosen[most]])}: {len(boxes[most])} objects in one file, "
                         f"or {len(classes)} classes, exceed uint16 ids")
    return _Boxes(boxes, sizes, canvas, mode, classes)
