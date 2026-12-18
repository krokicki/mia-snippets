"""Colour JPEG pictures of one size, chosen by glob from the members of a zip, one per z plane; and their masks,
grey 8 bit TIFF or PNG members of another zip, kept and ordered by the pictures' names.

The two arrays of one binding:

- the pictures (no `params.pictures`): zcyx uint8, c = R, G, B. Every member that `params.glob` matches is one z
  plane, and the planes are ordered by stem: the base name without folders and without the extension, compared as
  strings. So test/b.jpg, train/a.jpg and val/c.jpg are the planes a, b, c, whatever folder each lies in;
- the masks (`params.pictures`, the pictures' glob, and `params.pictures_urls`, their zips): zyx uint8, the values
  as stored. Plane k is the mask whose stem is the stem of picture k, a TIFF or a PNG by its first bytes. A mask
  whose stem no picture has is left out, however many there are and wherever they lie between the others; a
  picture without a mask raises at open with the pictures' names.

The pictures have one height and width and the masks have it too: the first file's header gives the array's, and
a file of another size raises when it is read. Open reads the zips' directories and one header; `read` inflates
and decodes the files of the planes it is asked for and returns the region.
"""
import struct
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO, NamedTuple
from zipfile import BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SOI = b"\xff\xd8"
# the frame headers SOF0 to SOF15, which hold the size; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC) are other segments
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})    # markers with no length field: TEM, RSTn, SOI
PNG = b"\x89PNG\r\n\x1a\n"
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")     # classic and BigTIFF, either byte order
PNG_HEAD = 29               # a PNG's signature (8 bytes) and its IHDR chunk up to the interlace byte
PNG_COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
HEAD = 1 << 16              # bytes of a file read for its header; one whose header lies later is read whole
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
SHOWN = 5                   # names an error quotes
OFFER_MAX = 40              # folders or values an error lists
MASKS = ("this snippet reads masks of one grey plane of 8 unsigned bits: a PNG of colour type 0, or a TIFF of one "
         "page, axes YX, uint8, photometric MINISBLACK")


class _Held:
    """A zip's file with one run of its bytes held in memory, for zipfile to read through. `io` answers every
    read from 1 MiB blocks, each read anew for every few KiB zipfile asks for, so a member is taken in one read
    of the run it lies in; a read outside the run goes to the file."""

    def __init__(self, f: BinaryIO):
        self._f, self._start, self._run = f, 0, b""

    def hold(self, start: int, end: int) -> None:
        if not (self._start <= start and end <= self._start + len(self._run)):
            self._f.seek(start)
            self._start, self._run = start, self._f.read(end - start)      # short at the end of the zip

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
    """One zip: its directory through `zipfile`, read by range where it can be (a plain URL, a stored member of
    an outer zip), else from the staged file (a deflated member of an outer zip, a server without Range)."""

    def __init__(self, url: str, io: IO):
        self.url = url
        try:
            try:
                self._f = _Held(io.open(url))
                self.zf = ZipFile(self._f)      # zipfile needs seek, tell and read of its file, no more
            except NeedsFetch:
                self._f = _Held(open(io.fetch(url), "rb"))
                self.zf = ZipFile(self._f)
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}); a url names a zip, and a param the files inside it "
                             "(glob for the array's own files, pictures for the pictures of a masks array)") from e
        self.infos = [i for i in self.zf.infolist() if not i.is_dir()]

    def data(self, info: ZipInfo, limit: int | None = None) -> bytes:
        """A member inflated, whole (zipfile then checks its CRC) or its first `limit` bytes."""
        start = info.header_offset
        stored = info.compress_size if limit is None else min(info.compress_size, limit + SLACK)
        self._f.hold(start, start + 30 + len(info.filename.encode()) + SLACK + stored)
        if limit is None:
            return self.zf.read(info)           # raises for an encrypted member
        with self.zf.open(info) as member:
            return member.read(limit)


class _File(NamedTuple):
    zip: _Zip
    info: ZipInfo
    stem: str           # the base name without its extension: what orders the planes and pairs a mask

    @property
    def name(self) -> str:
        return f"{self.zip.url}::{self.info.filename}"


def _some(items: list, limit: int = SHOWN, sep: str = ", ") -> str:
    return sep.join(str(i) for i in items[:limit]) + (f"{sep}... ({len(items)} in all)" if len(items) > limit else "")


def _offer(z: _Zip) -> str:
    """What a zip holds, as file counts by folder and extension with a first name of each folder: an error's
    reader chooses a glob from it."""
    counts: dict[str, dict[str, int]] = {}
    first: dict[str, str] = {}
    for info in sorted(z.infos, key=lambda i: i.filename):
        folder, _, base = info.filename.rpartition("/")
        folder = folder + "/" if folder else "(top level)"
        ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
        counts.setdefault(folder, {})[ext] = counts.get(folder, {}).get(ext, 0) + 1
        first.setdefault(folder, info.filename)
    lines = [f"{folder!r}: " + ", ".join(f"{n} {ext}" for ext, n in sorted(by_ext.items())) + f", e.g. {first[folder]}"
             for folder, by_ext in sorted(counts.items())]
    return f"{z.url} holds {len(z.infos)} files: " + _some(lines, OFFER_MAX, "; ") if lines else f"{z.url} is empty"


def _chosen(zips: list[_Zip], glob: str, param: str) -> list[_File]:
    """The members a pattern chooses in the zips; a zip in which it chooses none raises with what the zip holds."""
    files: list[_File] = []
    for z in zips:
        matched = [i for i in z.infos if fnmatchcase(i.filename, glob)]
        if not matched:
            raise ValueError(f"params.{param} {glob!r} matches no member: {_offer(z)}")
        for info in matched:
            base = info.filename.rpartition("/")[2]
            files.append(_File(z, info, base.rpartition(".")[0] or base))
    return files


def _by_stem(files: list[_File], param: str) -> dict[str, _File]:
    """The files by stem; two files of one stem raise."""
    by: dict[str, _File] = {}
    for f in files:
        if f.stem in by:
            raise ValueError(f"{by[f.stem].name} and {f.name} have the same stem {f.stem!r} (the base name without "
                             f"folders and extension), which is what orders the planes and pairs a mask with its "
                             f"picture; choose with params.{param} files whose stems differ")
        by[f.stem] = f
    return by


def _frame(head: bytes, name: str) -> tuple[int, int, int] | None:
    """(height, width, components) from an 8 bit JPEG's frame header (SOFn), walking the segments before it; None
    when `head`, the start of the file, ends before the header does. Nothing is decoded."""
    if head[:2] != SOI:
        what = "a PNG" if head[:8] == PNG else "a TIFF" if head[:4] in TIFF else f"starts {head[:8]!r}"
        raise ValueError(f"{name} is not a JPEG ({what}). Without params.pictures the array is the pictures, colour "
                         "JPEGs; a masks array (TIFF or PNG) is bound with params.pictures, the pictures' glob")
    pos = 2
    while pos + 4 <= len(head):
        if head[pos] != 0xFF:
            raise ValueError(f"{name}: no JPEG marker at byte {pos} (found {head[pos:pos + 2]!r})")
        marker = head[pos + 1]
        if marker == 0xFF:              # a fill byte before a marker
            pos += 1
        elif marker in BARE:
            pos += 2
        elif marker in SOF:             # FF Cn, length (2), precision (1), height (2), width (2), components (1)
            if pos + 10 > len(head):
                return None
            bits, n = head[pos + 4], head[pos + 9]
            h, w = int.from_bytes(head[pos + 5:pos + 7], "big"), int.from_bytes(head[pos + 7:pos + 9], "big")
            if h == 0 or w == 0:        # height 0 means a DNL segment after the first scan gives it
                raise ValueError(f"{name}: the JPEG's frame header gives {h}x{w} (height x width); a height that "
                                 "is defined after the scan (DNL) is not read")
            if bits != 8 or n != 3:
                raise ValueError(f"{name}: a {bits} bit JPEG with {n} components; this snippet reads colour "
                                 "pictures, 8 bit JPEGs with three components")
            return h, w, n
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{name}: the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(head[pos + 2:pos + 4], "big")
    return None


def _png_size(head: bytes, name: str) -> tuple[int, int]:
    """(height, width) of a grey 8 bit PNG from its IHDR; any other PNG raises and says what it is."""
    if len(head) < PNG_HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    bits, colour = head[24], head[25]
    if colour != 0 or bits != 8:
        raise ValueError(f"{name} is a PNG of {PNG_COLOURS.get(colour, f'colour type {colour}')}, {bits} bits a "
                         f"sample, {height}x{width} (height x width); {MASKS}")
    return height, width


def _tiff_size(data: bytes, name: str) -> tuple[tifffile.TiffFile, int, int]:
    """A TIFF of one grey 8 bit plane, open, and its (height, width); any other TIFF raises and says what it
    holds. `data` is the file or its start, where the tags lie as most writers lay them out."""
    try:
        # the first page's tags alone: ImageJ's series would be checked against the length of the file
        tif = tifffile.TiffFile(BytesIO(data), is_imagej=False)
    except (tifffile.TiffFileError, struct.error) as e:     # struct.error: cut short inside its header
        raise ValueError(f"{name} starts like a TIFF but cannot be read as one: {e}") from e
    try:
        if not len(tif.pages) or not len(tif.series):
            raise ValueError(f"{name} starts like a TIFF but holds no image")
        page, series = tif.pages[0], tif.series[0]
        axes = "".join(a for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX")
        sizes = dict(zip(series.axes, series.shape))
        if not (len(tif.pages) == 1 and len(tif.series) == 1 and axes == "YX" and np.dtype(series.dtype) == np.uint8
                and int(page.photometric) == 1):
            raise ValueError(f"{name}: a TIFF of {len(tif.pages)} pages in {len(tif.series)} series, the first with "
                             f"axes {series.axes!r} {tuple(series.shape)}, {np.dtype(series.dtype).name} samples, "
                             f"{int(page.samplesperpixel)} a pixel, photometric {page.photometric!r}; {MASKS}")
        return tif, int(sizes["Y"]), int(sizes["X"])
    except Exception:
        tif.close()
        raise


def _mask_size(file: _File) -> tuple[int, int]:
    """(height, width) of a mask from its header: a PNG's first 29 bytes, a TIFF's tags in its first 64 KiB or,
    where they are not all there (they may follow the pixels), in the whole file. Nothing is decoded."""
    head = file.zip.data(file.info, HEAD)
    if head[:8] == PNG:
        return _png_size(head, file.name)
    if head[:4] not in TIFF:
        raise ValueError(f"{file.name} is neither a PNG nor a TIFF: its first bytes are {head[:8]!r}. params.glob "
                         "chooses the masks; a file whose stem is a picture's is taken for that picture's mask")
    try:
        tif, h, w = _tiff_size(head, file.name)
    except Exception:
        if file.info.file_size <= len(head):
            raise
        tif, h, w = _tiff_size(file.zip.data(file.info), file.name)
    tif.close()
    return h, w


def _mask(file: _File) -> np.ndarray:
    """A mask decoded: (height, width) uint8, the values as stored."""
    data = file.zip.data(file.info)
    if data[:8] == PNG:
        h, w = _png_size(data, file.name)
        img = np.asarray(imagecodecs.png_decode(data))
        # a file that names a transparent grey (tRNS) decodes with one sample more than its header says
        if img.shape != (h, w) or img.dtype != np.uint8:
            raise ValueError(f"{file.name}: a grey PNG of {h}x{w} decoded as {img.dtype} {img.shape}; a grey PNG "
                             "with a transparent colour is not read")
        return img
    if data[:4] not in TIFF:
        raise ValueError(f"{file.name} is neither a PNG nor a TIFF: its first bytes are {data[:8]!r}")
    tif, h, w = _tiff_size(data, file.name)
    with tif:
        return np.asarray(tif.asarray(series=0)).reshape(h, w)


def _tally(img: np.ndarray) -> dict[int, int]:
    """The values a mask stores and the number of pixels of each."""
    counts = np.bincount(img.ravel(), minlength=256)
    return {int(v): int(counts[v]) for v in np.flatnonzero(counts)}


class _Planes:
    """One file per z plane, all of one height and width. A file is inflated and decoded when one of its regions
    is read; the last one decoded is kept, so the regions of one plane cost one decoding."""
    dtype = np.dtype("uint8")
    access = "plane"            # any y/x region of a plane costs inflating and decoding its file
    voxel_size_nm = None        # a JPEG's JFIF density is a print size; the files of an array need not share one

    def __init__(self, files: list[_File], axes: str, plane: tuple[int, ...]):
        self._files, self.axes, self.shape = files, axes, (len(files), *plane)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z, *rest = (region.get(a, slice(None)) for a in self.axes)
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[tuple(rest)].copy()  # IndexError out of range, as numpy
        planes = [self._plane(k)[tuple(rest)] for k in range(len(self._files))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.uint8(0), self.shape[1:])[tuple(rest)].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._decode(self._files[k]))
        return self._last[1]

    def _decode(self, file: _File) -> np.ndarray:
        raise NotImplementedError

    def _other_size(self, file: _File, h: int, w: int, what: str) -> ValueError:
        H, W = self.shape[-2:]
        return ValueError(f"{file.name} is {h}x{w} (height x width) and the array's first {what}, "
                          f"{self._files[0].name}, is {H}x{W}: this snippet reads {what}s of one size, each the "
                          "whole of its plane, and puts none on a canvas. Choose with the glob the files of one "
                          "size")


class _Pictures(_Planes):
    """zcyx: the colour JPEGs, c = R, G, B."""

    def __init__(self, files: list[_File], size: tuple[int, int]):
        super().__init__(files, "zcyx", (3, *size))

    def _decode(self, file: _File) -> np.ndarray:
        data = file.zip.data(file.info)
        frame = _frame(data, file.name)         # raises for a file that is not a colour JPEG of 8 bits
        if frame is None:
            raise ValueError(f"{file.name}: the JPEG ends after {len(data)} bytes, before a frame header (SOF)")
        if frame[:2] != self.shape[-2:]:
            raise self._other_size(file, frame[0], frame[1], "picture")
        img = np.asarray(imagecodecs.jpeg_decode(data))
        if img.shape != (*frame[:2], 3) or img.dtype != np.uint8:
            raise ValueError(f"{file.name}: decoded as {img.dtype} {img.shape}, but its frame header gives "
                             f"{frame[0]}x{frame[1]} (height x width) with three components of 8 bits")
        return np.ascontiguousarray(img.transpose(2, 0, 1))


class _Masks(_Planes):
    """zyx: the masks of the pictures, in the pictures' order, the values as stored."""

    def __init__(self, files: list[_File], size: tuple[int, int], values: list[int] | None):
        super().__init__(files, "zyx", size)
        self._values = values

    def _decode(self, file: _File) -> np.ndarray:
        img = _mask(file)
        if img.shape != self.shape[-2:]:
            raise self._other_size(file, img.shape[0], img.shape[1], "mask")
        if self._values is not None:
            found = _tally(img)
            other = sorted(set(found) - set(self._values))
            if other:
                raise ValueError(f"{file.name} stores {_some([f'{v} ({n} pixels)' for v, n in found.items()], 256)}"
                                 f", and {_some(other, OFFER_MAX)} is not in params.values {self._values}. List "
                                 "every value the masks store; params.values [] lists the values of every mask")
        return img


def _survey(files: list[_File]) -> str:
    """Every mask decoded: the values they store, with the files and pixels that hold each."""
    held: dict[int, list[str]] = {}
    pixels: dict[int, int] = {}
    for f in files:
        for v, n in _tally(_mask(f)).items():
            held.setdefault(v, []).append(f.info.filename)
            pixels[v] = pixels.get(v, 0) + n
    lines = [f"{v} in {len(held[v])} files, {pixels[v]} pixels"
             + (f" (the first: {held[v][0]})" if len(held[v]) < len(files) else "") for v in sorted(held)]
    return (f"the {len(files)} masks store these values: " + _some(lines, 256, "; ")
            + f". params.values lists every one of them: {sorted(held)}")


def _zips(urls: list, io: IO, what: str) -> list[_Zip]:
    """The zips that `urls` name, an outer `<zip>::<glob>` over several inner zips expanded."""
    for url in urls:
        if not isinstance(url, str) or not url:
            raise ValueError(f"{what} must be zip urls, got {url!r}")
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url of {what} names a zip (at most one '::'); the pattern for the files "
                             "inside it is a param (glob for the array's own files, pictures for the pictures of "
                             "a masks array)")
    found = [u for url in urls for u in io.expand(url)]
    if not found:
        raise ValueError(f"{what} name no zip")
    if len(set(found)) != len(found):
        raise ValueError(f"{what} (after glob expansion) name the same zip twice")
    return [_Zip(u, io) for u in found]


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, pictures, pictures_urls, values = (p.get(k) for k in ("glob", "pictures", "pictures_urls", "values"))
    if pictures_urls is not None and (not isinstance(pictures_urls, list) or not pictures_urls):
        raise ValueError("params.pictures_urls must be a list of zip urls, the urls of the raw array these masks "
                         f"pair with, got {pictures_urls!r}")
    if values is not None and not (isinstance(values, list) and len(set(values)) == len(values) and all(
            isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 255 for v in values)):
        raise ValueError(f"params.values must be a list of different whole numbers from 0 to 255, got {values!r}")
    if pictures is None and (pictures_urls is not None or values is not None):
        raise ValueError("params.pictures_urls and params.values are for a masks array, which params.pictures (the "
                         "glob of the pictures the masks belong to, the raw array's glob) makes this one; without "
                         "params.pictures the array is the pictures themselves")
    zips = _zips(list(src.urls), io, "the urls")
    theirs = zips if pictures_urls is None else _zips(pictures_urls, io, "params.pictures_urls")
    for name, given, where in (("glob", glob, zips), ("pictures", pictures, theirs)):
        if (given is not None or name == "glob") and (not isinstance(given, str) or not given):
            raise ValueError(f"params.{name} must be a member name pattern (fnmatch; `*` also crosses `/`) such as "
                             f"'*/*.jpg', got {given!r}. " + "; ".join(_offer(z) for z in where))

    if pictures is None:
        by_stem = _by_stem(_chosen(zips, glob, "glob"), "glob")
        files = [by_stem[s] for s in sorted(by_stem)]
        first = files[0]
        frame = _frame(first.zip.data(first.info, HEAD), first.name)
        if frame is None and first.info.file_size > HEAD:      # behind a long EXIF block or colour profile
            frame = _frame(first.zip.data(first.info), first.name)
        if frame is None:
            raise ValueError(f"{first.name}: the JPEG ends after {first.info.file_size} bytes, before a frame "
                             "header (SOF)")
        return _Pictures(files, frame[:2])

    wanted = _by_stem(_chosen(theirs, pictures, "pictures"), "pictures")
    taken = {(f.zip.url, f.info.filename) for f in wanted.values()}    # in one zip, a picture is not its own mask
    masks = [f for f in _chosen(zips, glob, "glob") if (f.zip.url, f.info.filename) not in taken]
    if not masks:
        raise ValueError(f"params.glob {glob!r} chooses no file but the pictures that params.pictures {pictures!r} "
                         "chooses: glob names the masks, pictures the pictures they belong to. "
                         + "; ".join(_offer(z) for z in zips))
    by_stem = _by_stem([f for f in masks if f.stem in wanted], "glob")
    order = sorted(wanted)
    lone = [wanted[s].info.filename for s in order if s not in by_stem]
    if lone:
        raise ValueError(
            f"{len(lone)} of the {len(order)} pictures that params.pictures {pictures!r} chooses in "
            f"{_some([z.url for z in theirs])} have no mask among the {len(masks)} files that params.glob {glob!r} "
            f"chooses in {_some([z.url for z in zips])}: {_some(lone)}. A mask belongs to the picture whose stem "
            "(the base name without folders and extension) is its own, as a/b/x.jpg and x.tiff or x.png"
            f"; the files of params.glob are named e.g. {_some(sorted(f.info.filename for f in masks))}"
            ". Choose with params.pictures the pictures that have a mask, and bind the raw array with that glob")
    files = [by_stem[s] for s in order]
    if values is not None and not values:
        raise ValueError(f"params.values is empty, so every mask was decoded: {_survey(files)}")
    return _Masks(files, _mask_size(files[0]), values)
