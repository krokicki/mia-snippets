"""A set of Evotec / PerkinElmer Opera Flex files (`.flex`), one well per file, chosen by glob over an HTTP
directory index (or listed one by one): every field of every file is one plane with its channels (`zcyx`).

A Flex file is a TIFF whose pages are the images of one well, with no ImageJ or OME metadata: tifffile calls the
pages `I`. What each page is stands in the Flex XML of the first IFD (tag 65200): one `<Image BufferNo=...>` per
page, with the field it was taken at (`Sublayout`), the plane of the stack (`Stack`), the exposure and the camera
(`ExposureNo`, `CameraRef`) and the pixel size in the sample (`ImageResolutionX/Y`). This snippet reads that XML
of every file it opens and takes each page from where the XML puts it; it assumes no page order.

`open_array` lists the files and reads the first one's first IFD. `read` opens the files it needs, checks each
against the first (fields, channels, yx shape, dtype, pixel size) and, where a page is uncompressed strips,
fetches only the rows the region covers. The IFDs of a file are followed only as far as the last page a read
needs.
"""
import xml.etree.ElementTree as ElementTree
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-flex-fields-glob-i1103"
FLEX_TAG = 65200                    # the first IFD's Flex XML
XML_LIMIT = 16 << 20                # a Flex XML is some kB; one longer than this is not parsed
UNIT_NM = {"m": 1e9, "mm": 1e6, "um": 1e3, "µm": 1e3, "μm": 1e3, "nm": 1.0}     # the Unit of ImageResolutionX/Y
PIXEL_TOLERANCE = 1e-3              # relative difference in pixel size that counts as another pixel size
SHOWN = 8                           # how many names an error quotes

_Channel = tuple[int, str]          # (ExposureNo, CameraRef): what tells the channels of a field apart


class _Layout(NamedTuple):
    """What the Flex XML of one file says its pages are."""
    fields: tuple[int, ...]                     # the Sublayout numbers, ascending
    channels: tuple[_Channel, ...]              # ascending by exposure, then camera
    names: tuple[str, ...]                      # the name of each channel's pages in <Arrays>, e.g. Exp1Cam1
    pages: dict[tuple[int, _Channel], int]      # (field, channel) -> BufferNo, the page from 0
    pixel_nm: tuple[float, float] | None        # (y, x)

    def offers(self) -> str:
        chans = ", ".join(f"{n} (exposure {e}, {cam or 'no camera named'})"
                          for n, (e, cam) in zip(self.names, self.channels))
        return f"fields {_numbers(self.fields)} (Sublayout) and channels {chans}"


class _Strips(NamedTuple):
    """A page stored as uncompressed strips of whole rows, which `_rows` reads by range."""
    offsets: tuple[int, ...]        # where each strip begins in the file
    per: int                        # rows per strip (the last may have fewer)


_Plane = _Strips | tifffile.TiffPage | tifffile.TiffFrame      # by range, or a page to decode whole


class _File:
    """One open Flex file: its layout and the pages looked up so far."""

    def __init__(self, url: str, tif: tifffile.TiffFile, layout: _Layout):
        self.url, self.tif, self.layout = url, tif, layout
        self.planes: dict[int, _Plane] = {}


class _Fields:
    dtype: np.dtype
    voxel_size_nm: dict[str, float] | None

    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        self._open: tuple[int, _File] | None = None     # the last file opened
        self._staged = False
        self._layout: _Layout | None = None             # file 0's: the others are compared with it
        self._yx: tuple[int, int] = (0, 0)
        first = self._file(0)       # sets _layout, _yx, dtype and voxel_size_nm
        layout = self._layout
        self._nf, self._nc = len(layout.fields), len(layout.channels)
        self.axes = "zcyx" if self._nc > 1 else "zyx"
        self.shape: tuple[int, ...] = ((len(urls) * self._nf,) + ((self._nc,) if self._nc > 1 else ())
                                       + self._yx)
        # uncompressed strips are read by range, only the rows of a region; anything else is decoded page by
        # page. A file staged with io.fetch (a deflated zip member) has been paid for whole
        self.access = ("file" if self._staged else
                       "chunk" if isinstance(first.planes[0], _Strips) else "plane")

    def __del__(self) -> None:      # the harness never closes arrays; the open file's handle goes with the array
        if getattr(self, "_open", None) is not None:
            self._open[1].tif.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"region names {unknown}, the array's axes are {self.axes!r}")
        sizes = dict(zip(self.axes, self.shape))
        sel = {a: region.get(a, slice(None)) for a in self.axes}
        # the indices read along each axis; an integer out of range is an IndexError, like numpy's
        idx = {a: range(sizes[a])[s] if isinstance(s, slice) else [range(sizes[a])[s]] for a, s in sel.items()}
        cs = idx.get("c", [0])
        out = np.empty((len(idx["z"]), len(cs), len(idx["y"]), len(idx["x"])), self.dtype)
        if out.size:
            for i, z in enumerate(idx["z"]):
                k, f = divmod(z, self._nf)
                for j, c in enumerate(cs):
                    out[i, j] = self._window(self._file(k), f, c, idx["y"], idx["x"])
        if "c" not in self.axes:
            out = out[:, 0]
        return out[tuple(slice(None) if isinstance(sel[a], slice) else 0 for a in self.axes)]

    def _window(self, file: _File, f: int, c: int, rows: range | list[int], cols: range | list[int]) -> np.ndarray:
        """Rows x cols of field f (from 0), channel c of an open file: only the rows between the first and
        the last asked for are fetched when the page is uncompressed strips."""
        plane = self._plane(file, file.layout.pages[self._layout.fields[f], self._layout.channels[c]])
        y0, y1 = min(rows), max(rows) + 1
        if isinstance(plane, _Strips):
            stored = self.dtype.newbyteorder(file.tif.byteorder)
            band = _rows(file, plane, stored, self._yx[1], y0, y1)
        else:
            band = np.asarray(plane.asarray())[y0:y1]
        return band[np.ix_(np.asarray(rows) - y0, np.asarray(cols))]

    def _file(self, k: int) -> _File:
        """File k, open and checked against file 0. It stays open until another is asked for."""
        if self._open is not None and self._open[0] == k:
            return self._open[1]
        if self._open is not None:
            self._open[1].tif.close()
            self._open = None
        url = self._urls[k]
        try:
            fh: BinaryIO = self._io.open(url)
            tif, staged = tifffile.TiffFile(fh), False
        except NeedsFetch:      # a deflated zip member: stage the whole file
            tif, staged = tifffile.TiffFile(self._io.fetch(url)), True
        try:
            file = _File(url, tif, _layout(tif, url))
            self._check(file)
        except BaseException:
            tif.close()
            raise
        self._staged = self._staged or staged
        self._open = (k, file)
        return file

    def _check(self, file: _File) -> None:
        """Set file 0 as what the array is; hold any other file against it."""
        layout, url, page = file.layout, file.url, file.tif.pages.first
        if page.dtype is None or page.samplesperpixel != 1 or len(page.shape) != 2:
            raise ValueError(f"{url}: the first page is {page.shape} {page.dtype}, {page.samplesperpixel} "
                             f"sample(s) a pixel; {NAME} reads pages of one sample a pixel (grey YX)")
        yx, dtype = (int(page.imagelength), int(page.imagewidth)), np.dtype(page.dtype)
        if self._layout is None:
            self._layout, self._yx, self.dtype = layout, yx, dtype
            self.voxel_size_nm = (None if layout.pixel_nm is None
                                  else {"y": layout.pixel_nm[0], "x": layout.pixel_nm[1]})
        else:
            first, at = self._layout, f"the first file's ({self._urls[0]})"
            apart = ("Bind the files that differ as another array (their own urls or glob): the files of one "
                     "array agree in fields, channels, yx shape, dtype and pixel size")
            if (layout.fields, layout.channels) != (first.fields, first.channels):
                raise ValueError(f"{url}: the Flex XML names {layout.offers()}; {at} names {first.offers()}. {apart}")
            if yx != self._yx or dtype != self.dtype:
                raise ValueError(f"{url}: pages of {yx} {dtype} (y, x), {at} are {self._yx} {self.dtype}. {apart}")
            if (layout.pixel_nm is None) != (first.pixel_nm is None) or (layout.pixel_nm is not None and any(
                    abs(a - b) > PIXEL_TOLERANCE * b for a, b in zip(layout.pixel_nm, first.pixel_nm))):
                raise ValueError(f"{url}: pixel size {layout.pixel_nm} nm (y, x), {at} is {first.pixel_nm}. {apart}")
        self._plane(file, 0)

    def _plane(self, file: _File, number: int) -> _Plane:
        """Page `number` of a file, of the array's yx shape and dtype. tifffile follows the IFDs up to it."""
        if number in file.planes:
            return file.planes[number]
        try:
            page = file.tif.pages[number]
        except IndexError:
            raise ValueError(f"{file.url}: the Flex XML names an image in page {number} (BufferNo), which the "
                             "TIFF does not have: the file is cut short or is not what its XML says") from None
        key = page.keyframe
        if ((int(key.imagelength), int(key.imagewidth)) != self._yx or key.samplesperpixel != 1
                or key.dtype is None or np.dtype(key.dtype) != self.dtype):
            raise ValueError(f"{file.url}: page {number} is {tuple(key.shape)} {key.dtype}, not the "
                             f"{self._yx} {self.dtype} of the array's other pages")
        plane: _Plane = (_Strips(tuple(int(o) for o in page.dataoffsets), _strip_rows(page))
                         if _plain(file.tif, page) else page)
        file.planes[number] = plane
        return plane


def _strip_rows(page: tifffile.TiffPage | tifffile.TiffFrame) -> int:
    key = page.keyframe
    return max(1, min(int(key.rowsperstrip or key.imagelength), int(key.imagelength)))


def _plain(tif: tifffile.TiffFile, page: tifffile.TiffPage | tifffile.TiffFrame) -> bool:
    """True for a page of uncompressed strips, one sample of whole bytes per pixel, each strip as long as its
    rows: the layout `_rows` reads by range (as `_Strips`)."""
    key = page.keyframe
    if (key.is_tiled or key.compression != 1 or key.predictor != 1 or key.fillorder != 1
            or key.samplesperpixel != 1 or key.imagedepth != 1 or key.dtype is None
            or key.bitspersample != key.dtype.itemsize * 8 or tif.byteorder not in "<>"):
        return False
    ny, nx = key.imagelength, key.imagewidth
    per, row = _strip_rows(page), nx * key.dtype.itemsize
    offsets, counts = page.dataoffsets, page.databytecounts
    strips = -(-ny // per)
    return (len(offsets) == strips and len(counts) == strips
            and all(counts[i] == (min(ny, (i + 1) * per) - i * per) * row for i in range(strips)))


def _rows(file: _File, plane: _Strips, stored: np.dtype, nx: int, y0: int, y1: int) -> np.ndarray:
    """Rows y0..y1-1 of a page at full width, in the machine's byte order: one range read per strip touched."""
    fh, per, row = file.tif.filehandle, plane.per, nx * stored.itemsize
    parts = []
    for i in range(y0 // per, -(-y1 // per)):
        a, b = max(y0, i * per), min(y1, (i + 1) * per)
        fh.seek(plane.offsets[i] + (a - i * per) * row)
        data = fh.read((b - a) * row)
        if len(data) != (b - a) * row:
            raise ValueError(f"{file.url}: the file ends inside strip {i} of a page (rows {a}..{b - 1})")
        parts.append(np.frombuffer(data, stored).reshape(b - a, nx))
    band = parts[0] if len(parts) == 1 else np.concatenate(parts)
    return band.astype(stored.newbyteorder("="), copy=False)


def _numbers(values: tuple[int, ...] | list[int]) -> str:
    return ", ".join(str(v) for v in values[:SHOWN]) + (f", ... ({len(values)} in all)" if len(values) > SHOWN else "")


def _whole(text: str | None, default: int | None = None) -> int | None:
    """The whole number an element or attribute states; `default` where it is absent or not one."""
    try:
        return int((text or "").strip())
    except ValueError:
        return default


def _layout(tif: tifffile.TiffFile, url: str) -> _Layout:
    """Which page of a Flex file is which field and channel, from the Flex XML of its first IFD. Raises a
    ValueError that says what the XML offers when it is not one page per field and channel."""
    tag = tif.pages.first.tags.get(FLEX_TAG)
    if tag is None:
        raise ValueError(f"{url}: the first IFD has no Flex XML (TIFF tag {FLEX_TAG}): not an Opera Flex file, or "
                         f"one whose pages nothing names. {NAME} reads the pages the XML names")
    if tag.count > XML_LIMIT:
        raise ValueError(f"{url}: the Flex XML (TIFF tag {FLEX_TAG}) is {tag.count} bytes, more than {NAME} parses")
    value = tag.value
    raw = value.encode("utf-8") if isinstance(value, str) else bytes(value)
    try:
        root = ElementTree.fromstring(raw.strip(b"\0 \t\r\n"))
    except ElementTree.ParseError as e:
        raise ValueError(f"{url}: the Flex XML (TIFF tag {FLEX_TAG}) does not parse: {e}") from None
    arrays = list(root.iter("Array"))       # <Arrays>: one entry per page, in page order
    images = list(root.iter("Image"))       # <Well><Images>: one per page, naming it by BufferNo
    if not images:
        raise ValueError(f"{url}: the Flex XML has no <Image> element ({len(arrays)} <Array> entries): nothing "
                         "says which page is which field and channel")
    seen: dict[tuple[int, int, _Channel], int] = {}     # (field, plane, channel) -> page
    used: dict[int, tuple[int, int, _Channel]] = {}
    named: dict[_Channel, set[str]] = {}
    sizes: set[tuple[float, float] | None] = set()
    for im in images:
        page = _whole(im.get("BufferNo"))
        if page is None or page < 0:
            raise ValueError(f"{url}: an <Image> of the Flex XML has BufferNo {im.get('BufferNo')!r}, not the "
                             "number of a page")
        # an image without Sublayout or Stack has one field, one plane; the file says no more
        field, plane = _whole(im.findtext("Sublayout"), 1), _whole(im.findtext("Stack"), 1)
        channel: _Channel = (_whole(im.findtext("ExposureNo"), 1), (im.findtext("CameraRef") or "").strip())
        where = (field, plane, channel)
        if page in used or where in seen:
            raise ValueError(f"{url}: the Flex XML names page {page} (field {field}, plane {plane}, exposure "
                             f"{channel[0]}, {channel[1] or 'no camera'}) twice, or two pages for it: its "
                             f"{len(images)} images are not one page per field and channel")
        seen[where], used[page] = page, where
        array = arrays[page] if page < len(arrays) else None
        named.setdefault(channel, set()).add(
            (array.get("Name") if array is not None else None) or f"Exp{channel[0]}{channel[1] or 'Cam?'}")
        for text in (im.findtext("ImageFactor"), array.get("Factor") if array is not None else None):
            try:
                factor = float(text) if text and text.strip() else 1.0
            except ValueError:
                factor = float("nan")
            if factor != 1.0:
                raise ValueError(f"{url}: page {page} has a factor of {text!r} in the Flex XML: its counts are "
                                 f"the stored values times that, and {NAME} returns stored values only")
        sizes.add(_pixel(im))
    fields = tuple(sorted({f for f, _, _ in seen}))
    planes = sorted({p for _, p, _ in seen})
    channels = tuple(sorted(named))
    names = tuple("/".join(sorted(named[c])) for c in channels)
    pixel = next(iter(sizes)) if len(sizes) == 1 else None
    layout = _Layout(fields, channels, names, {(f, c): n for (f, _, c), n in seen.items()}, pixel)
    offers = f"the Flex XML names {len(images)} images: {layout.offers()}"
    if len(planes) > 1:
        raise ValueError(f"{url}: {offers}, at {len(planes)} planes a field (Stack {_numbers(planes)}). {NAME} "
                         "reads fields of one plane; a z stack per field needs another snippet")
    if len(set(names)) != len(names) or any(len(named[c]) > 1 for c in channels):
        raise ValueError(f"{url}: {offers}. The names in <Arrays> and the exposure and camera of <Image> do not "
                         "tell the same channels apart, so the file does not say which pages are one channel")
    missing = [(f, n) for f in fields for c, n in zip(channels, names) if (f, c) not in layout.pages]
    if missing:
        raise ValueError(f"{url}: {offers}, but not every channel at every field: no page for "
                         + ", ".join(f"field {f} {n}" for f, n in missing[:SHOWN])
                         + f" ({len(missing)} missing). {NAME} reads files with one page per field and channel")
    if len(sizes) > 1:
        raise ValueError(f"{url}: {offers}, with differing pixel sizes (ImageResolutionX/Y, as nm y, x: "
                         f"{sorted(sizes, key=str)[:SHOWN]}); one array has one pixel size")
    return layout


def _pixel(image: ElementTree.Element) -> tuple[float, float] | None:
    """(y, x) in nm of one <Image>: ImageResolutionY/X, the size of a pixel in the sample, in their Unit
    (metres where none is given, as Opera writes them). None when either is absent or not a positive number."""
    out = []
    for name in ("ImageResolutionY", "ImageResolutionX"):
        el = image.find(name)
        nm = UNIT_NM.get((el.get("Unit") or "m").strip()) if el is not None else None
        try:
            value = float(el.text) if nm else 0.0
        except (TypeError, ValueError):
            value = 0.0
        if not 0.0 < value < float("inf"):
            return None
        out.append(round(value * nm, 6))
    return out[0], out[1]


def _files(src: Source, io: IO) -> list[str]:
    """The urls of the files read, in z order: each glob url as its matches sorted by name, the urls in binding
    order."""
    if not src.urls:
        raise ValueError(f"{NAME} needs at least one url")
    files: list[str] = []
    for url in src.urls:
        matches = io.expand(url)
        if not matches:
            raise ValueError(f"{url}: no file matches")
        files += matches
    if len(set(files)) != len(files):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return files


def open_array(src: Source, io: IO) -> Array:
    return _Fields(io, _files(src, io))
