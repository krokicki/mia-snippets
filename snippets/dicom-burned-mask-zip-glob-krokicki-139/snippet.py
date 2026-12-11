"""Binary masks from DICOM files that are copies of the raw slices with a label burned into the pixels.

A segmentation exported as "the image with the region drawn on it" stores no mask: each DICOM file is the raw
slice again, with the marked pixels overwritten by one or two fixed grey values (a fill and an outline, say). The
mask is where the copy differs from its raw slice, so this snippet reads both: the single-frame DICOM files the
binding's urls name and, through `raw_urls`, the single-page grey TIFF each was drawn on. A file and its slice
pair by the number in their names, and the planes are in the order of the raw files, which is the order the raw
array has. A pixel is 1 where the stored values differ and 0 elsewhere (`uint8`); every pixel that differs must
hold one of `values`, so a copy that is not that slice with those marks raises instead of becoming a mask.

`open_array` lists the files and parses the first DICOM file's header; `read` fetches and compares the files of
the planes it is asked for. DICOM is parsed here (Part 10 files, implicit or explicit VR little endian,
uncompressed): no DICOM package is among the dependencies a snippet may use.
"""
import re
import struct
from io import BytesIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

GLOB_CHARS = "*?["
SHOWN = 8                    # names, numbers or values quoted in an error
UNDEFINED = 0xFFFFFFFF       # the length of a sequence or item that ends at a delimiter instead
ITEM, ITEM_END, SEQUENCE_END = (0xFFFE, 0xE000), (0xFFFE, 0xE00D), (0xFFFE, 0xE0DD)
TRANSFER_SYNTAX, PIXEL_DATA = (0x0002, 0x0010), (0x7FE0, 0x0010)
# transfer syntax uid -> whether its elements state their VR; both little endian with the pixels as they are
SYNTAXES = {"1.2.840.10008.1.2": False, "1.2.840.10008.1.2.1": True}
LONG_VR = {b"OB", b"OD", b"OF", b"OL", b"OV", b"OW", b"SQ", b"SV", b"UC", b"UN", b"UR", b"UT", b"UV"}   # 4-byte length
IMAGE = {(0x0028, 0x0002): "SamplesPerPixel", (0x0028, 0x0004): "PhotometricInterpretation",
         (0x0028, 0x0008): "NumberOfFrames", (0x0028, 0x0010): "Rows", (0x0028, 0x0011): "Columns",
         (0x0028, 0x0100): "BitsAllocated", (0x0028, 0x0103): "PixelRepresentation"}
Region = dict[str, int | slice]


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _file(url: str) -> str:
    """A file's own name, without the zip, the host and the folders."""
    return (_split(url)[1] or url).rsplit("/", 1)[-1]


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


def _expand(urls: object, io: IO, what: str) -> list[str]:
    """The files the urls stand for (`io.expand`: a glob's matches sorted by name, the urls in the order given),
    once each. A zip glob that matches nothing says what the zip holds."""
    if not (isinstance(urls, (list, tuple)) and urls and all(isinstance(u, str) and u for u in urls)):
        raise ValueError(f"{what} must be a list of urls (<zip url>::<member or glob>, <dir url>/::<glob>, or "
                         f"plain file urls), got {urls!r}")
    out: dict[str, None] = {}
    for url in urls:
        try:
            out.update(dict.fromkeys(io.expand(url)))
        except ValueError as e:
            if not any(ch in (_split(url)[1] or "") for ch in GLOB_CHARS):
                raise
            raise ValueError(f"{what}: {e}{_folders(io, url)}") from e
    return list(out)


def _numbered(urls: list[str], what: str) -> dict[int, str]:
    """{the number in a file's name: its url}. The number is the last run of digits before the extension
    (`endo_mask_rabbit0657.dcm` and `Vagus_Lugol_14_Rabbit_200902_1_0657.tiff` are both 657). A name without
    digits, and two files with one number, raise."""
    out: dict[int, str] = {}
    for url in urls:
        name = _file(url)
        runs = re.findall(r"\d+", name.rpartition(".")[0] or name)
        if not runs:
            raise ValueError(f"{what}: {name!r} has no number in its name. A DICOM file and its raw slice pair by "
                             "the last run of digits before the extension; narrow the urls to the numbered files")
        other = out.setdefault(int(runs[-1]), url)
        if other != url:
            raise ValueError(f"{what}: {_file(other)!r} and {name!r} both carry the number {int(runs[-1])} (the "
                             "last run of digits before the extension); a plane is one file. Narrow the urls to "
                             "one folder, one series")
    return out


def _bytes(io: IO, url: str) -> bytes:
    """The whole file: one file is one plane, a few hundred kilobytes."""
    try:
        with io.open(url) as f:
            return f.read()
    except NeedsFetch:          # a deflated member, or a server without Range: staged whole
        return io.fetch(url).read_bytes()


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


def _elements(data: bytes, where: str) -> tuple[dict[str, bytes], int, int]:
    """(the IMAGE elements of the file's top level by name, offset of its pixel data, length of its pixel data).
    The file meta group (0002) is explicit VR little endian in every file and names the transfer syntax of the
    rest. A sequence is skipped whole, so the pixel data of an icon nested in one is not taken for the image's."""
    if len(data) < 132 or data[128:132] != b"DICM":
        raise ValueError(f"{where} is not a DICOM file: a DICOM (Part 10) file has 'DICM' at byte 128, this one "
                         f"has {data[128:132]!r} and starts {data[:8]!r}. Narrow the urls to the DICOM files")
    found: dict[str, bytes] = {}
    pos, syntax = 132, None
    try:
        while pos < len(data) and struct.unpack_from("<H", data, pos)[0] == 0x0002:
            tag, at, length = _element(data, pos, True)
            if tag == TRANSFER_SYNTAX:
                syntax = data[at:at + length].decode("ascii", "replace").strip("\0 ")
            pos = at + length
        if syntax not in SYNTAXES:
            raise ValueError(f"{where} has the transfer syntax {syntax!r}; this snippet reads DICOM files whose "
                             "pixels are stored as they are, little endian: implicit VR (1.2.840.10008.1.2) and "
                             "explicit VR (1.2.840.10008.1.2.1). Compressed (JPEG, JPEG 2000, RLE), deflated and "
                             "big-endian files are not read")
        explicit = SYNTAXES[syntax]
        while pos < len(data):
            tag, at, length = _element(data, pos, explicit)
            if tag == PIXEL_DATA:
                return found, at, length
            if length == UNDEFINED:
                pos = _after(data, at, explicit, SEQUENCE_END)
                continue
            if tag in IMAGE:
                found[IMAGE[tag]] = data[at:at + length]
            pos = at + length
    except (struct.error, RecursionError):
        raise ValueError(f"{where}: the DICOM data set breaks off inside an element near byte {pos} of "
                         f"{len(data)}; the file is cut short or is not {syntax or 'DICOM'} as it says") from None
    raise ValueError(f"{where} has no pixel data (element 7FE0,0010): it is a DICOM file without an image (a "
                     "report, a structure set). Narrow the urls to the image files")


def _stored(data: bytes, where: str) -> np.ndarray:
    """The stored values of a single-frame grey DICOM file as (Rows, Columns), in the file's own integer dtype.
    Rescale slope and intercept, a window and the patient orientation are display and geometry: not applied."""
    found, at, length = _elements(data, where)

    def number(name: str, default: int | None = None) -> int:
        value = found.get(name)
        if value is None or not value.strip(b"\0 "):
            if default is None:
                raise ValueError(f"{where} has no {name}; an image has one")
            return default
        if name == "NumberOfFrames":        # an integer written as text (IS)
            return int(value.decode("ascii", "replace").strip("\0 "))
        return int.from_bytes(value[:2], "little")     # an unsigned short (US)

    samples, frames = number("SamplesPerPixel", 1), number("NumberOfFrames", 1)
    photometric = found.get("PhotometricInterpretation", b"").decode("ascii", "replace").strip("\0 ")
    rows, columns, bits = number("Rows"), number("Columns"), number("BitsAllocated")
    signed = number("PixelRepresentation", 0)
    if samples != 1 or photometric not in ("MONOCHROME1", "MONOCHROME2") or frames != 1:
        raise ValueError(f"{where} holds {frames} frame(s) of {samples} sample(s) per pixel, photometric "
                         f"interpretation {photometric!r}; this snippet reads single-frame grey files (one sample, "
                         "MONOCHROME1 or MONOCHROME2), one file per plane")
    if bits not in (8, 16, 32) or signed not in (0, 1):
        raise ValueError(f"{where} allocates {bits} bits per pixel with pixel representation {signed}; this "
                         "snippet reads 8, 16 and 32-bit integers, unsigned (0) or signed (1)")
    dtype = np.dtype(f"<{'i' if signed else 'u'}{bits // 8}")
    if length == UNDEFINED or length < rows * columns * dtype.itemsize or at + length > len(data):
        raise ValueError(f"{where}: {rows} rows x {columns} columns of {dtype.name} are "
                         f"{rows * columns * dtype.itemsize} bytes, but its pixel data is "
                         f"{'of undefined length (encapsulated)' if length == UNDEFINED else f'{length} bytes'}, "
                         f"{len(data) - at} of them in the file")
    return np.frombuffer(data, dtype, rows * columns, at).reshape(rows, columns).astype(dtype.newbyteorder("="))


def _slice(data: bytes, where: str) -> np.ndarray:
    """The one grey page of a single-page TIFF, in its own dtype."""
    try:
        tif = tifffile.TiffFile(BytesIO(data))
    except tifffile.TiffFileError as e:
        raise ValueError(f"{where} is not a TIFF file ({e}); params.raw_urls names the raw slices, single-page "
                         "grey TIFF files") from None
    with tif:
        page = tif.pages[0]
        if len(tif.pages) != 1 or page.dtype is None or page.axes != "YX" or (
                page.photometric == tifffile.PHOTOMETRIC.PALETTE):
            raise ValueError(f"{where} has {len(tif.pages)} page(s), the first of axes {page.axes!r}, shape "
                             f"{tuple(page.shape)}, dtype {page.dtype}, photometric {page.photometric.name}; "
                             "params.raw_urls names the raw slices, single-page grey TIFF files, one per plane")
        return np.asarray(page.asarray()).astype(np.dtype(page.dtype).newbyteorder("="), copy=False)


def _held(values: np.ndarray) -> list[tuple[int, int]]:
    """(value, number of pixels) of an array's values, the most frequent first."""
    found, counts = np.unique(values, return_counts=True)
    return sorted(zip(found.tolist(), counts.tolist()), key=lambda vc: (-vc[1], vc[0]))


def _px(held: list[tuple[int, int]]) -> str:
    return _some([f"{v} ({n} px)" for v, n in held])


class _Marks:
    """The mask of each (DICOM copy, raw slice) pair, plane by plane. The last plane compared is kept, so the
    crops of one plane cost one comparison."""
    voxel_size_nm = None        # the mask lies on its raw's grid; see the README for the copies' PixelSpacing
    access = "plane"            # a plane is one DICOM file and one TIFF, each fetched and decoded whole
    dtype = np.dtype("uint8")

    def __init__(self, io: IO, pairs: list[tuple[str, str]], values: list[int]):
        self._io, self._pairs, self._values = io, pairs, values
        self._kept: tuple[int, np.ndarray] | None = None
        self._first = pairs[0][0]
        self._plane_shape = _stored(_bytes(io, self._first), self._first).shape     # the header; no pixel is used
        self.axes = "zyx" if len(pairs) > 1 else "yx"       # one file is yx, as the raw's snippet gives one slice
        self.shape = ((len(pairs),) if len(pairs) > 1 else ()) + self._plane_shape

    def differing(self, z: int) -> tuple[np.ndarray, list[tuple[int, int]]]:
        """(where plane z's DICOM copy differs from its raw slice, the values the copy holds there with their
        pixel counts). The two must be one shape and one dtype: a copy is compared, not converted."""
        url, raw_url = self._pairs[z]
        copy, raw = _stored(_bytes(self._io, url), url), _slice(_bytes(self._io, raw_url), raw_url)
        if copy.shape != self._plane_shape:
            raise ValueError(f"{url} is {copy.shape[0]}x{copy.shape[1]} (rows x columns), but the planes of the "
                             f"array are {self._plane_shape[0]}x{self._plane_shape[1]}, the size of its first "
                             f"file {self._first}; an array has one shape. Narrow the urls to the files of one size")
        if raw.shape != copy.shape or raw.dtype != copy.dtype:
            raise ValueError(f"{url} is {copy.shape[0]}x{copy.shape[1]} {copy.dtype.name} and the raw slice paired "
                             f"with it, {raw_url}, is {raw.shape[0]}x{raw.shape[1]} {raw.dtype.name}: the DICOM "
                             "file is not a copy of that slice, so the pixels that differ are not a label")
        marked = copy != raw
        return marked, _held(copy[marked])

    def _mask(self, z: int) -> np.ndarray:
        if self._kept is None or self._kept[0] != z:
            url, raw_url = self._pairs[z]
            marked, held = self.differing(z)
            other = [(v, n) for v, n in held if v not in self._values]
            if other:
                share = f"{int(marked.sum())} of its {marked.size} pixels"
                if len(held) > SHOWN:
                    raise ValueError(f"{url} differs from its raw slice {raw_url} in {share}, which hold "
                                     f"{len(held)} different values ({_px(held)}): it is not that slice with a "
                                     "label burned in as a few fixed values (another slice, or a rescaled or "
                                     "filtered copy), and this snippet draws no mask from it")
                raise ValueError(f"{url} differs from its raw slice {raw_url} in {share}, which hold {_px(held)}; "
                                 f"{_px(other)} is not in params.values {self._values}. values lists every value "
                                 "the label is burned in with: add it if it marks the label, and say in reasons "
                                 "what it marks")
            self._kept = (z, marked.astype(np.uint8))
        return self._kept[1]

    def read(self, region: Region) -> np.ndarray:
        ys, xs = region.get("y", slice(None)), region.get("x", slice(None))
        # the planes asked for, as numpy selects them: an index out of range is an IndexError
        zi = np.arange(len(self._pairs))[region.get("z", slice(None)) if "z" in self.axes else 0]
        yx = np.broadcast_to(np.zeros((), self.dtype), self._plane_shape)[ys, xs].shape
        out = np.empty((zi.size,) + yx, self.dtype)
        for i, z in enumerate(zi.ravel()):
            out[i] = self._mask(int(z))[ys, xs]
        return out.reshape(zi.shape + yx)


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    urls = _expand(list(src.urls), io, "the binding's urls")
    if params.get("raw_urls") is None:
        raise ValueError("params.raw_urls is not set: the urls of the raw slices these DICOM files are copies of "
                         "(single-page grey TIFF files, one per plane), as the binding's raw array names them. A "
                         "pixel of the mask is 1 where a DICOM file differs from its raw slice, and the planes "
                         f"are in the order of the raw files{_folders(io, src.urls[0])}")
    raw_urls = _expand(params["raw_urls"], io, "params.raw_urls")
    copies, raws = _numbered(urls, "the binding's urls"), _numbered(raw_urls, "params.raw_urls")
    if set(copies) != set(raws):
        here, there = sorted(set(copies) - set(raws)), sorted(set(raws) - set(copies))
        raise ValueError(f"the {len(copies)} DICOM files and the {len(raws)} raw slices of params.raw_urls do not "
                         f"pair one to one by the number in their names: {len(here)} numbers only among the DICOM "
                         f"files ({_some(here)}), {len(there)} only among the raw slices ({_some(there)}). Every "
                         "plane needs both; narrow the urls and raw_urls, and the raw array, to the same planes")
    pairs = [(copies[n], raws[n]) for n in raws]        # in the order of the raw files: the raw array's z order
    values = params.get("values")
    if not (isinstance(values, list) and values and all(isinstance(v, int) and not isinstance(v, bool)
                                                         for v in values)):
        # what the files offer: the values of the differing pixels on the first, the middle and the last plane
        array, seen = _Marks(io, pairs, []), []
        for z in sorted({0, len(pairs) // 2, len(pairs) - 1}):
            marked, held = array.differing(z)
            seen.append(f"plane {z} ({_file(pairs[z][0])} against {_file(pairs[z][1])}): {int(marked.sum())} of "
                        f"{marked.size} pixels differ" + (f", holding {_px(held)}" if held else ""))
        raise ValueError("params.values lists the stored values the label is burned in with, e.g. [26825, 46135]: "
                         "whole numbers, every one that a pixel differing from its raw slice may hold; got "
                         f"{values!r}. Of the planes of this array, " + "; ".join(seen) + ". A label burned in is "
                         "a few values on many pixels, and not every plane need hold each; a plane that differs "
                         "in most pixels, with many values, is not a copy of its raw slice")
    return _Marks(io, pairs, values)
