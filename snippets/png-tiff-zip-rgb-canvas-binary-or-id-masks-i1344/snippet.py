"""Pictures of differing height and width that mix grey, RGB, RGB with alpha and palette files in one folder of a
zip, stored as PNG or TIFF whatever their names say, chosen by glob, and the PNG mask file of each: one picture per
z plane, read as the pictures (`array: pictures`) or as their masks (`array: masks`) on the same planes.

A picture is a PNG or a TIFF by its first bytes, never by its name: a TIFF named `.png` is read as the TIFF it is.
With `rgb: true` the pictures are `zcyx` uint8, c = R, G, B: a colour file gives its three samples, a palette file
the colour its palette gives each pixel, and a grey file its one sample in each of the three. Without `rgb` they are
`zyx` uint8 and every file must hold one value a pixel.

A picture's mask is the member whose name is the picture's with one piece of text replaced (`masks: [old, new]`).
The masks are `zyx` uint8, read as the binding says (`values`): `binary`, 255 where the mask's value is at least
`threshold` (128 unless given) and 0 elsewhere, or `ids`, the values as the file stores them (an id per object or
per class). A mask stored as 1 bit grey, 8 bit grey, or RGB with alpha or without is read as one value a pixel; a
mask whose R, G and B differ raises and lists its colours. Without `values` open fails with what a few of the masks
hold, which is what the choice is made from.

An array has one shape, so every plane is `params.canvas` (height, width). A file's pixels sit unchanged in the
centre of its plane, at row (height - h) // 2 and column (width - w) // 2, and the rest of the plane is
`params.fill` (0 unless given; always 0 in a mask). Nothing is cropped or resampled.

`open_array` reads each zip's directory and the header of every MASK, and of no picture: a picture is as high and
wide as its mask, masks are small and lie together in a zip, and a folder of them is one request where the
pictures' headers are one request each. So the sizes are known at open from a few requests: a missing or too small
canvas raises there with the sizes of the whole set, pictures larger than the canvas can be left out
(`skip_larger`) and pictures that fit a smaller size left to another array (`skip_fitting`), which binds one glob
as size classes. `read` inflates and decodes the files of the planes it is asked for; a picture that is not as high
and wide as its mask raises there, as does a file this snippet does not read, with what the file holds.
"""
import re
import struct
from collections import Counter
from collections.abc import Iterator
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO, NamedTuple
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF, PNG = "TIFF", "PNG"
# what a file's first bytes say it is; TIFF is classic or BigTIFF, of either byte order
MAGIC = ((b"II*\x00", TIFF), (b"MM\x00*", TIFF), (b"II+\x00", TIFF), (b"MM\x00+", TIFF), (b"\x89PNG\r\n\x1a\n", PNG))
PNG_HEAD = 29               # a PNG's signature (8 bytes) and its IHDR chunk up to the interlace byte
PNG_COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
HEAD = 64                   # bytes of a mask inflated for its header
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
GAP = 1 << 20               # members closer together than io's 1 MiB blocks are read in one request ...
RUN = 64 << 20              # ... of at most this many bytes
LISTED = 20                 # files an error lists
FOLDERS = 30                # folders an error lists
SAMPLED = 8                 # masks that open decodes to say what they hold, where params.values is missing
SHOWN = 8                   # values or colours of one mask that an error lists
FULL = 255                  # foreground in a binary mask plane, and an opaque alpha
ARRAYS = ("pictures", "masks")
VALUES = ("binary", "ids")
DTYPES = ("uint8", "uint16")

Size = tuple[int, int]      # (height, width)


class _NotRead(ValueError):
    """A file that is not a picture or a mask this snippet reads; the message says what the file is."""


class _Held:
    """A zip's file with one run of its bytes held in memory, for zipfile to read through. `io` serves every read
    of a file it reads by range from 1 MiB blocks, so the many small reads that zipfile makes of a member are
    answered from one read of the run they lie in; a read outside the run goes to the file. A file on disk (a
    zip in the raw cache, one fetched whole) is read as it is and holds nothing."""

    def __init__(self, f: BinaryIO):
        self._f, self._start, self._run = f, 0, b""
        try:
            f.fileno()
            self._on_disk = True
        except OSError:         # io's range file has no descriptor
            self._on_disk = False

    def hold(self, start: int, end: int) -> None:
        if not self._on_disk:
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
    """The zip at `url` and the file it is read through: by range when it can be (a plain URL, a stored member of
    an outer zip; `io` reads a zip that is in the raw cache in place) and fetched whole when it cannot (a deflated
    member of an outer zip, a server without Range)."""

    def __init__(self, url: str, io: IO):
        self.url = url
        try:                    # a server that ignores Range says so at the first read, of the zip's directory
            self.file = _Held(io.open(url))
            self.zip = ZipFile(self.file)       # zipfile needs seek, tell and read of its file, no more
        except NeedsFetch:
            self.file = _Held(open(io.fetch(url), "rb"))
            self.zip = ZipFile(self.file)

    def span(self, info: ZipInfo, data: int) -> tuple[int, int]:
        """The bytes of the zip that hold `info`'s local header and the first `data` bytes of its data."""
        return info.header_offset, info.header_offset + 30 + len(info.filename.encode()) + SLACK + data

    def runs(self, infos: list[ZipInfo], data: int) -> Iterator[ZipInfo]:
        """`infos` in the order they lie in the zip, each given while the bytes that hold its local header and the
        first `data` bytes of its data are held. Read by range, members that lie close together are read in one
        piece: a request for a long run is cheaper than one per member, and small members stored one after another
        (the masks of a folder) cost their part of the zip either way."""
        order = sorted(infos, key=lambda i: i.header_offset)
        spans = [self.span(i, min(data, i.compress_size)) for i in order]
        k = 0
        try:
            while k < len(order):
                start, end = spans[k]
                j = k + 1
                while j < len(order) and spans[j][0] - end < GAP and spans[j][1] - start <= RUN:
                    end, j = max(end, spans[j][1]), j + 1
                self.file.hold(start, end)
                yield from order[k:j]
                k = j
        finally:
            self.file.drop()

    def read(self, info: ZipInfo) -> bytes:
        """A member whole: its bytes in the zip in one read, inflated, its length and CRC checked by zipfile."""
        self.file.hold(*self.span(info, info.compress_size))
        try:
            return self.zip.read(info)
        finally:
            self.file.drop()


class Plane(NamedTuple):
    """One z plane: a picture, its mask, and what the mask's header states."""
    archive: _Zip
    picture: ZipInfo
    mask: ZipInfo
    kind: str               # the mask's colour type and bit depth, as its PNG header states them
    h: int                  # the mask's height and width, which are its picture's
    w: int

    def name(self, of_mask: bool) -> str:
        return f"{self.archive.url}::{(self.mask if of_mask else self.picture).filename}"


def _kind(head: bytes) -> str | None:
    return next((kind for magic, kind in MAGIC if head.startswith(magic)), None)


def _png_header(head: bytes, of_mask: bool) -> tuple[str, int, int]:
    """(kind, height, width) from a PNG's IHDR, of a PNG this snippet reads: grey and palette of 1, 2, 4 or 8
    bits, grey with alpha, RGB and RGB with alpha of 8 bits and, for a picture, any of them but palette of 16."""
    if len(head) < PNG_HEAD or head[12:16] != b"IHDR":
        raise _NotRead("is a PNG without an IHDR chunk")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    bits, colour = head[24], head[25]
    kind = f"{PNG_COLOURS.get(colour, f'colour type {colour}')}, {bits} bit"
    depths = ((1, 2, 4, 8) if colour in (0, 3) else (8,)) + ((16,) if colour != 3 and not of_mask else ())
    if colour not in PNG_COLOURS or bits not in depths or not height or not width:
        raise _NotRead(f"is a PNG of {kind}, {height}x{width} (height x width); this snippet reads PNGs of 8 bits a "
                       "sample (grey, RGB, with alpha or without, and palette), grey and palette PNGs of 1, 2 or 4 "
                       "bits and, as pictures, grey and RGB PNGs of 16 bits: a mask of 16 bits is not read")
    return kind, height, width


def _unreadable(info: ZipInfo) -> str | None:
    """Why a member cannot be taken out of its zip, if it cannot."""
    if info.flag_bits & 1:
        return "is encrypted"
    if info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
        return f"is compressed by zip method {info.compress_type}; this snippet reads stored and deflated members"
    return None


def _measure(z: _Zip, infos: list[ZipInfo]) -> tuple[dict[str, tuple[str, int, int]], dict[str, str]]:
    """By member name, the (kind, height, width) that each mask's PNG header states; and what each member is that
    is no mask this snippet reads. The header is in the first bytes of the member: nothing else is inflated."""
    stated: dict[str, tuple[str, int, int]] = {}
    refused: dict[str, str] = {}
    readable = []
    for info in infos:
        if why := _unreadable(info):
            refused[info.filename] = why
        else:
            readable.append(info)
    for info in z.runs(readable, HEAD):
        with z.zip.open(info) as member:    # zipfile reads the local header and inflates no more than it is asked
            head = member.read(HEAD)
        try:
            if _kind(head) != PNG:
                raise _NotRead(f"is not a PNG: its first bytes are {head[:8]!r}"
                               + (" (a TIFF)" if _kind(head) == TIFF else "") + "; this snippet reads PNG masks")
            stated[info.filename] = _png_header(head, True)
        except _NotRead as e:
            refused[info.filename] = str(e)
    return stated, refused


def _tiff_samples(data: bytes) -> np.ndarray:
    """A TIFF that holds one picture of 8 or 16 bits a sample, as (height, width) or (height, width, samples):
    grey (min-is-black, 1 sample a pixel, or 2 with alpha), RGB (3 samples, or 4 with alpha) or, of 8 bits, a
    palette of 8 bit entries (as RGB). Any other TIFF raises and says what the file holds. The file is read by its
    first page's tags; an ImageJ or OME description is not followed."""
    try:
        tif = tifffile.TiffFile(BytesIO(data))
    except (tifffile.TiffFileError, struct.error) as e:     # struct.error: cut short inside its header
        raise _NotRead(f"starts like a TIFF but cannot be read as one: {e}") from e
    with tif:
        if not len(tif.pages) or not len(tif.series):       # a file cut short after its header
            raise _NotRead("starts like a TIFF but holds no image")
        page, series = tif.pages[0], tif.series[0]
        kept = [(a, n) for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX"]
        axes = "".join(a for a, _ in kept)
        dtype, samples, photometric = np.dtype(series.dtype), int(page.samplesperpixel), int(page.photometric)
        what = (f"is a TIFF of {len(tif.pages)} pages in {len(tif.series)} series, the first with axes "
                f"{series.axes!r} {tuple(series.shape)}, {dtype.name} samples, {samples} a pixel, photometric "
                f"{getattr(page.photometric, 'name', page.photometric)}")
        if len(tif.pages) != 1 or len(tif.series) != 1 or sorted(axes) != sorted("YXS" if samples > 1 else "YX"):
            raise _NotRead(f"{what}; this snippet reads one picture per file, a single page with axes YX, or YXS "
                           "(SYX: the samples in separate planes)")
        if (dtype not in (np.uint8, np.uint16) or (photometric, samples) not in ((1, 1), (1, 2), (2, 3), (2, 4), (3, 1))
                or (photometric == 3 and dtype != np.uint8)):
            raise _NotRead(f"{what}; this snippet reads TIFFs of 8 or 16 bits a sample (unsigned) that are grey "
                           "(photometric MINISBLACK, 1 sample a pixel, or 2 with alpha) or RGB (3 samples a pixel, "
                           "or 4 with alpha), and palette TIFFs of 8 bits")
        img = np.asarray(tif.asarray(series=0)).reshape([n for _, n in kept])
        img = img.transpose([axes.index(a) for a in ("YXS" if "S" in axes else "YX")])       # separate planes: SYX
        if photometric == 3:
            table = page.colormap           # (3, 256) uint16: an 8 bit colour is stored as that value times 257
            if table is None or table.shape != (3, 256) or (table % 257).any():
                raise _NotRead(f"{what}, whose colour table is not one of 256 colours of 8 bits each")
            img = (table // 257).astype(np.uint8).T[img]
        return img


def _samples(plane: Plane, of_mask: bool) -> tuple[np.ndarray, str]:
    """The plane's picture, or its mask, decoded whole, and what its header says it is: uint8, or uint16 for a
    picture of 16 bits a sample, of (height, width) for a grey file, (height, width, 2) grey with alpha, (height, width, 3) for RGB and for a palette file, whose
    indices are replaced by their colours, and (height, width, 4) RGB with alpha. A PNG's grey samples of 1, 2 or
    4 bits come scaled to 0..255 (a 1 bit sample as 0 or 255), as PNG defines them."""
    info, name = (plane.mask if of_mask else plane.picture), plane.name(of_mask)
    if why := _unreadable(info):
        raise ValueError(f"{name} {why}")
    data = plane.archive.read(info)
    kind = _kind(data)
    try:
        if kind is None or (of_mask and kind != PNG):
            raise _NotRead(f"is not a PNG{'' if of_mask else ' or a TIFF'}: its first bytes are {data[:8]!r}")
        if kind == PNG:         # a PNG that names a transparent colour (tRNS) is decoded with an alpha sample
            what = f"PNG ({_png_header(data, of_mask)[0]})"
            img = np.asarray(imagecodecs.png_decode(data))
        else:
            what = TIFF
            img = _tiff_samples(data)
    except _NotRead as e:
        raise ValueError(f"{name} {e}") from e
    except MemoryError:
        raise
    except Exception as e:      # whatever a decoder raises for a file that is cut short or damaged
        raise ValueError(f"{name}: a {kind} by its first bytes and its header, but it cannot be decoded: "
                         f"{type(e).__name__}: {e}") from e
    if (img.dtype not in ((np.uint8,) if of_mask else (np.uint8, np.uint16)) or img.ndim not in (2, 3)
            or (img.ndim == 3 and img.shape[2] not in (1, 2, 3, 4))):
        raise ValueError(f"{name}: a {what} decoded as {img.dtype} {img.shape}; this snippet reads samples of 8 "
                         "bits (a picture's also of 16), 1 to 4 a pixel")
    if img.ndim == 3 and img.shape[2] == 1:
        img = img[:, :, 0]
    if img.shape[:2] != (plane.h, plane.w):
        if of_mask:
            raise ValueError(f"{name}: decoded as {img.shape[0]}x{img.shape[1]} (height x width), but its header "
                             f"gave {plane.h}x{plane.w} at open")
        raise ValueError(f"{name} is {img.shape[0]}x{img.shape[1]} (height x width), but its mask "
                         f"{plane.mask.filename} is {plane.h}x{plane.w}. This snippet takes a picture's size from "
                         "its mask at open, and reads no picture's header there: a pair of two sizes is not on one "
                         "grid, and no array of this snippet holds it. Leave the picture out with a params.glob "
                         "that does not match it")
    return img, what


def _share(n: int, of: int) -> str:
    return f"{n / of:.2%}" if n * 10000 >= of else f"{n} px"


def _holds(img: np.ndarray) -> str:
    """What a decoded mask holds, for an error message: its values, or its colours where R, G and B differ, each
    with its share of the pixels, and its alpha where it has one."""
    said = []
    if img.ndim == 3 and img.shape[2] in (2, 4):
        alpha = img[:, :, -1]
        clear = int((alpha != FULL).sum())
        said.append(f"alpha {int(alpha.min())}..{int(alpha.max())}, {clear} of {alpha.size} pixels not opaque "
                    f"({int((alpha == 0).sum())} of them alpha 0)" if clear else "alpha 255 on every pixel")
        img = img[:, :, :-1]
    if img.ndim == 3 and img.shape[2] == 3:
        if ((img[:, :, 0] != img[:, :, 1]) | (img[:, :, 1] != img[:, :, 2])).any():
            packed = (img[:, :, 0].astype(np.uint32) << 16) | (img[:, :, 1].astype(np.uint32) << 8) | img[:, :, 2]
            colours, counts = np.unique(packed, return_counts=True)
            top = np.argsort(-counts, kind="stable")[:SHOWN]
            listed = ", ".join(f"({int(colours[k]) >> 16}, {(int(colours[k]) >> 8) & 255}, {int(colours[k]) & 255}) "
                               f"{_share(int(counts[k]), packed.size)}" for k in top)
            return "; ".join([f"R, G and B differ; {len(colours)} colours: {listed}"
                              + (", ..." if len(colours) > SHOWN else "")] + said)
        said.insert(0, "R = G = B on every pixel")
    values, counts = np.unique(img.reshape(img.shape[0], img.shape[1], -1)[:, :, 0], return_counts=True)
    size = int(counts.sum())
    if len(values) <= SHOWN:
        listed = ", ".join(f"{int(v)} ({_share(int(n), size)})" for v, n in zip(values, counts))
    else:
        top = sorted(np.argsort(-counts, kind="stable")[:SHOWN].tolist())
        listed = (f"from {int(values[0])} to {int(values[-1])}"
                  + (", every whole number between" if len(values) == int(values[-1]) - int(values[0]) + 1 else "")
                  + "; the most frequent: " + ", ".join(f"{int(values[k])} ({_share(int(counts[k]), size)})"
                                                        for k in top))
    return "; ".join([f"{len(values)} value{'s' * (len(values) != 1)}: {listed}"] + said)


def _value(img: np.ndarray, name: str, what: str, of_mask: bool) -> np.ndarray:
    """The one value a pixel, (height, width), of a decoded file that is to hold one: its grey sample, or its R,
    G and B where they are equal on every pixel; a file with colour raises and says what it holds. An alpha
    sample is not read here."""
    if img.ndim == 2:
        return img
    colour = img[:, :, :-1] if img.shape[2] in (2, 4) else img
    if colour.shape[2] == 3:
        differ = (colour[:, :, 0] != colour[:, :, 1]) | (colour[:, :, 1] != colour[:, :, 2])
        if differ.any():
            if of_mask:
                raise ValueError(f"{name}: a {what} whose R, G and B differ on {int(differ.sum())} of its "
                                 f"{differ.size} pixels ({differ.mean():.2%}). It holds: {_holds(img)}. This "
                                 "snippet reads a mask of one value a pixel (grey, or R = G = B on every pixel): "
                                 "colours that stand for classes or objects are another snippet's")
            rgb = colour[differ]
            spread = int((rgb.max(axis=1).astype(np.int32) - rgb.min(axis=1)).max())
            raise ValueError(f"{name}: a {what} whose R, G and B differ on {int(differ.sum())} of its "
                             f"{differ.size} pixels ({differ.mean():.2%}), by up to {spread}; e.g. "
                             f"{tuple(int(v) for v in rgb[0])}. Without params.rgb the array is zyx, one value a "
                             "pixel, and holds no colour picture: give rgb: true (zcyx, c = R, G, B, a grey file "
                             "in each of the three), or a params.glob that does not match the colour pictures")
    return colour[:, :, 0]


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob, for an error message: its folders with the number of files of each extension (as
    written: a pattern is matched with the case of its letters) and a first file. Where there are more than
    FOLDERS folders, their names are written `*` from the deepest level up until the list is that short; the last
    level of the deepest folders keeps its name, as it is what tells pictures from masks (`set/*/image/` and
    `set/*/label/` for the folders of `set`)."""
    names = sorted(n for n in z.namelist() if not n.endswith("/"))
    depth = max((n.count("/") for n in names), default=0)
    found: dict[tuple[str, ...], tuple[Counter, set[str], str]] = {}
    for wild in range(depth, -1, -1):       # the folder levels from `wild` on are written *
        found = {}
        for n in names:
            *folder, file = n.split("/")
            key = tuple(part if level < wild or level == depth - 1 else "*" for level, part in enumerate(folder))
            exts, folders, _ = found.setdefault(key, (Counter(), set(), n))
            exts["." + file.rpartition(".")[2] if "." in file.strip(".") else "(no extension)"] += 1
            folders.add("/".join(folder))
        if len(found) <= FOLDERS:
            break
    lines = []
    # macOS sidecar folders last: their files have the pictures' names and are not pictures
    for key, (exts, folders, first) in sorted(found.items(), key=lambda kv: (kv[0][:1] == ("__MACOSX",), kv[0])):
        files = ", ".join(f"{n} {ext}" for ext, n in exts.most_common(8))
        lines.append(f"{'/'.join(key) + '/' if key else '(top level)'} ({files}"
                     f"{f' in {len(folders)} folders' * (len(folders) > 1)}; e.g. {first})")
    return "; ".join(lines[:FOLDERS]) + (f"; ... ({len(lines)} folders)" if len(lines) > FOLDERS else "")


def _fill_share(planes: list[Plane], canvas: Size) -> str:
    """The share of an array's pixels that would be fill, were `planes` its planes on `canvas`."""
    return f"{1 - sum(p.h * p.w for p in planes) / (len(planes) * canvas[0] * canvas[1]):.0%}"


def _kinds(planes: list[Plane]) -> str:
    return ", ".join(f"{n} {kind}" for kind, n in sorted(Counter(p.kind for p in planes).items()))


def _sizes(planes: list[Plane]) -> str:
    """What the pairs offer a canvas: the kinds of their masks, their sizes with the number of pairs of each and
    a first picture, and the smallest canvas that holds them all with its share of fill."""
    sizes = Counter((p.h, p.w) for p in planes)
    first = {}
    for p in planes:
        first.setdefault((p.h, p.w), p.picture.filename)
    listed = ", ".join(f"[{h}, {w}] {n} (e.g. {first[h, w]})" for (h, w), n in sorted(sizes.items())[:LISTED])
    H, W = max(p.h for p in planes), max(p.w for p in planes)
    return (f"the {len(planes)} pictures with a mask have, by their masks' PNG headers ({_kinds(planes)}), "
            f"{len(sizes)} [height, width]: {listed}" + (", ..." if len(sizes) > LISTED else "")
            + f". The smallest canvas that holds them all is canvas: [{H}, {W}], of which "
            f"{_fill_share(planes, (H, W))} would be fill")


CLASSES = ("An array whose planes are mostly fill gives crops without a picture: where the share of fill is high, "
           "bind one array per size, or group of sizes, instead: canvas: [H, W], skip_larger: true for the pictures "
           "that fit [H, W]; canvas: [H2, W2], skip_fitting: [H, W] for the larger ones, with skip_larger: true "
           "too where a still larger class follows. Each picture is then in exactly one array")

CHOICE = ("values: binary reads every mask as 0 and 255, 255 where its value is at least params.threshold (128 "
          "unless given): for masks that hold 0 and one other value, or black and white with a few values between "
          "them at smoothed edges. values: ids returns the values as the files store them: for masks that hold an "
          "id per object or per class (0, 1, 2, 3, ...)")


def _sampled(planes: list[Plane]) -> str:
    """What SAMPLED of the masks hold, decoded for an error message: the first mask of each kind, then masks
    spread evenly through the planes."""
    first: dict[str, int] = {}
    for k, p in enumerate(planes):
        first.setdefault(p.kind, k)
    picked = list(first.values())[:SAMPLED]
    for k in np.linspace(0, len(planes) - 1, SAMPLED).round().astype(int).tolist():
        if len(picked) < min(SAMPLED, len(planes)) and k not in picked:
            picked.append(k)
    lines = []
    for k in sorted(picked):
        try:
            img, what = _samples(planes[k], True)
            lines.append(f"{planes[k].mask.filename} ({what}, {planes[k].h}x{planes[k].w}): {_holds(img)}")
        except ValueError as e:
            lines.append(str(e))
    return " | ".join(lines)


class _Planes:
    """One file per z plane, each in the centre of a canvas of `fill`: the pictures (`values` None; with `rgb` as
    R, G, B along c), or their masks as 0 and 255 (`values` binary) or as stored (`values` ids). A file is decoded
    when a region that meets it is read; the last one decoded is kept, so the channels and patches of one plane
    cost one decoding."""
    access = "plane"            # one file per z plane: a y/x region that meets the file costs decoding it whole
    voxel_size_nm = None        # the files of one array need not share a pixel size, and most state none or a
                                # print resolution

    def __init__(self, planes: list[Plane], canvas: Size, fill: int, rgb: bool, dtype: str, values: str | None,
                 threshold: int):
        self._planes, self._canvas, self._fill, self._rgb = planes, canvas, fill, rgb
        self._values, self._threshold = values, threshold
        self.dtype = np.dtype(dtype)
        self.axes = "zcyx" if rgb else "zyx"
        self.shape = (len(planes), 3, *canvas) if rgb else (len(planes), *canvas)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise KeyError(f"the region names {sorted(set(region) - set(self.axes))}; the axes are {self.axes}")
        z, *rest = (region.get(axis, slice(None)) for axis in self.axes)
        if not isinstance(z, slice):
            return self._plane(range(len(self._planes))[z], rest)       # IndexError when out of range, like numpy
        planes = [self._plane(k, rest) for k in range(len(self._planes))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.uint8(0), self.shape[1:])[tuple(rest)].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, rest: list[int | slice]) -> np.ndarray:
        """The region of plane k (c, y, x, or y, x): file k's pixels where the region meets them, fill elsewhere."""
        (H, W), plane = self._canvas, self._planes[k]
        top, left = (H - plane.h) // 2, (W - plane.w) // 2
        asked = [np.arange(n)[index] for n, index in zip(self.shape[1:], rest)]     # channels, rows and columns
        *chans, rows, cols = (np.atleast_1d(a) for a in asked)
        chans = chans[0] if chans else np.zeros(1, int)
        on_y, on_x = (rows >= top) & (rows < top + plane.h), (cols >= left) & (cols < left + plane.w)
        out = np.full((len(chans), len(rows), len(cols)), self._fill, self.dtype)
        if len(chans) and on_y.any() and on_x.any():
            file = self._file(k)            # (1, h, w), or (3, h, w) of a colour picture
            out[:, on_y[:, None] & on_x[None, :]] = file[
                np.ix_(chans if len(file) == 3 else np.zeros_like(chans), rows[on_y] - top, cols[on_x] - left)
            ].reshape(len(chans), -1)
        if not self._rgb:
            out = out[0]
        return out[tuple(0 if np.ndim(a) == 0 else slice(None) for a in asked)]

    def _file(self, k: int) -> np.ndarray:
        """File k decoded: a picture as (3, h, w), R, G and B, or (1, h, w) where it holds one value a pixel; a
        mask as (1, h, w), 0 and 255 or its ids."""
        if self._last is None or self._last[0] != k:
            self._last = None                   # the file kept is let go before the next is decoded
            self._last = (k, self._mask(self._planes[k]) if self._values else self._picture(self._planes[k]))
        return self._last[1]

    def _picture(self, plane: Plane) -> np.ndarray:
        img, what = _samples(plane, False)
        name = plane.name(False)
        if img.dtype != self.dtype and img.dtype != np.uint8:      # 16 bit samples, and the array is uint8
            raise ValueError(f"{name}: a {what} of {img.dtype.name} samples, {int(img.min())}..{int(img.max())}, "
                             f"and the array is {self.dtype.name}. Nothing is rescaled: give dtype: uint16, an "
                             "array that holds the 16 bit pictures and the 8 bit ones each with the values its "
                             "file stores (an 8 bit picture within 0..255 of it), or a params.glob that does not "
                             "match the 16 bit pictures")
        if img.ndim == 3 and img.shape[2] in (2, 4) and (img[:, :, -1] != np.iinfo(img.dtype).max).any():
            alpha, full = img[:, :, -1], np.iinfo(img.dtype).max
            raise ValueError(f"{name}: a {what}; {int((alpha != full).sum())} of its {alpha.size} pixels are not "
                             f"opaque: its alpha is {int(alpha.min())}..{int(alpha.max())} "
                             f"({int((alpha == 0).sum())} pixels are 0). This snippet reads a picture with alpha "
                             f"only where it is {full} on every pixel: the file does not say what a transparent "
                             "pixel is in the picture")
        if self._rgb and img.ndim == 3 and img.shape[2] >= 3:
            return img[:, :, :3].transpose(2, 0, 1).astype(self.dtype)
        return _value(img, name, what, False)[None].astype(self.dtype)

    def _mask(self, plane: Plane) -> np.ndarray:
        img, what = _samples(plane, True)
        name = plane.name(True)
        if self._values == "ids" and img.ndim == 3 and img.shape[2] in (2, 4) and (img[:, :, -1] != FULL).any():
            alpha = img[:, :, -1]
            raise ValueError(f"{name}: a {what}; {int((alpha != FULL).sum())} of its {alpha.size} pixels are not "
                             f"opaque: its alpha is {int(alpha.min())}..{int(alpha.max())} "
                             f"({int((alpha == 0).sum())} pixels are 0). With values: ids a mask with alpha is "
                             "read only where it is 255 on every pixel: the file does not say whether a "
                             "transparent pixel's id counts. It holds: " + _holds(img))
        value = _value(img, name, what, True)
        if self._values == "ids":
            return np.ascontiguousarray(value)[None]
        top = int(value.max())
        if 0 < top < self._threshold:
            raise ValueError(f"{name}: a {what} that holds {_holds(img)}. None of its values reaches "
                             f"params.threshold {self._threshold}, so values: binary would read it as background "
                             "everywhere. Masks that hold ids are read with values: ids; a binary mask stored "
                             "with a small value for foreground (0 and 1) with threshold: 1")
        return np.where(value >= self._threshold, FULL, 0).astype(self.dtype)[None]

def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def _natural(name: str) -> tuple[list[list[tuple[int, int, str]]], str]:
    """Sort key of a member name: folder by folder, digit runs comparing as numbers (9.png before 10.png) and
    before any other text; names that differ only in how a number is written keep the order of their strings."""
    return [[(0, int(t), "") if "0" <= t[0] <= "9" else (1, 0, t) for t in re.split(r"([0-9]+)", part) if t]
            for part in name.split("/")], name


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    array, glob, masks, canvas = p.get("array"), p.get("glob"), p.get("masks"), p.get("canvas")
    fill, threshold, count, unpaired = p.get("fill"), p.get("threshold"), p.get("count"), p.get("unpaired")
    skip_larger, skip_fitting = p.get("skip_larger", False), p.get("skip_fitting")
    rgb, values, dtype = p.get("rgb", False), p.get("values"), p.get("dtype")
    if array not in ARRAYS:
        raise ValueError(f"params.array must be 'pictures' (the files that params.glob chooses) or 'masks' (the "
                         f"mask file of each of them), got {array!r}. A raw and its label take the same urls, glob, "
                         "masks and size params, and differ in this one (and in rgb, dtype and fill, values and threshold)")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'set/images/*.png', got {glob!r}")
    if masks is not None and not (isinstance(masks, list) and len(masks) == 2
                                  and all(isinstance(m, str) for m in masks) and masks[0] and masks[0] != masks[1]):
        raise ValueError("params.masks must be [old, new], two different pieces of text, the first not empty: a "
                         "picture's mask is the member whose name is the picture's with `old` replaced by `new`, "
                         f"e.g. ['/images/', '/masks/']; got {masks!r}")
    if canvas is not None and not _size(canvas):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if _size(skip_fitting):
        skip_fitting = [skip_fitting]
    if skip_fitting is not None and not (isinstance(skip_fitting, list) and skip_fitting
                                         and all(_size(s) for s in skip_fitting)):
        raise ValueError("params.skip_fitting must be [height, width], two positive whole numbers, or a list of "
                         f"such sizes [[height, width], ...], got {p.get('skip_fitting')!r}")
    if not isinstance(rgb, bool):
        raise ValueError(f"params.rgb must be true or false, got {rgb!r}")
    if rgb and array == "masks":
        raise ValueError("params.rgb is for array: pictures; a mask is one value a pixel (zyx)")
    if dtype is not None and dtype not in DTYPES:
        raise ValueError(f"params.dtype must be 'uint8' or 'uint16', got {dtype!r}: the sample type of the "
                         "pictures' array (uint8 when absent). Nothing is rescaled: a uint16 array holds 16 bit "
                         "pictures and 8 bit ones, each with the values its file stores")
    if dtype is not None and array == "masks":
        raise ValueError("params.dtype is for array: pictures; the masks are uint8")
    if fill is not None and (not isinstance(fill, int) or isinstance(fill, bool) or not 0 <= fill <= FULL):
        raise ValueError(f"params.fill must be a whole number from 0 to {FULL}, got {fill!r}")
    if fill is not None and array == "masks":
        raise ValueError("params.fill is for array: pictures; a mask's plane is 0, background, outside the mask")
    if values is not None and values not in VALUES:
        raise ValueError(f"params.values must be 'binary' or 'ids', got {values!r}. {CHOICE}")
    if values is not None and array == "pictures":
        raise ValueError("params.values is for array: masks; the pictures are returned as stored")
    if threshold is not None and (not isinstance(threshold, int) or isinstance(threshold, bool)
                                  or not 1 <= threshold <= FULL):
        raise ValueError(f"params.threshold must be a whole number from 1 to {FULL}: with values: binary a mask "
                         f"pixel is foreground when its value is at least this (128 when absent; 1 makes every "
                         f"nonzero pixel foreground); got {threshold!r}")
    if threshold is not None and (array == "pictures" or values == "ids"):
        raise ValueError("params.threshold is for array: masks with values: binary; the pictures, and a mask's "
                         "ids, are returned as stored")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if not isinstance(skip_larger, bool):
        raise ValueError(f"params.skip_larger must be true or false, got {skip_larger!r}")
    if unpaired is not None and unpaired != "skip":
        raise ValueError(f"params.unpaired is 'skip' or absent, got {unpaired!r}: without it a picture that has "
                         "no mask makes open fail, with 'skip' it is left out of both arrays")
    if not src.urls:
        raise ValueError("no urls: each url names a zip that holds the pictures and their masks, and params.glob "
                         "the pictures inside it")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the pictures (at most one '::'); the pattern "
                             "for the pictures inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")

    found: list[Plane] = []
    matched, alone = 0, []      # the pictures the glob chooses, and those of them without a mask
    for url in urls:
        z = _Zip(url, io)
        if glob is None:
            raise ValueError("params.glob is required: the member name pattern of the pictures, such as "
                             "'set/images/*.png' (the letters of a pattern match in their own case only; `*` also "
                             f"crosses `/`); {url} has {_folders(z.zip)}")
        # a name the directory lists twice is read as zipfile reads it, from its last entry
        members = {i.filename: i for i in z.zip.infolist() if not i.is_dir()}
        pictures = sorted((n for n in members if fnmatchcase(n, glob)), key=_natural)
        if not pictures:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; the zip has {_folders(z.zip)}")
        if masks is None:
            raise ValueError("params.masks is required, for the pictures and for the masks: [old, new], two pieces "
                             "of text. A picture's mask is the member whose name is the picture's with `old` "
                             "replaced by `new`, e.g. ['/images/', '/masks/']. The pictures' sizes are read from "
                             f"their masks' headers. params.glob chooses {len(pictures)} files of {url}, the "
                             f"first {pictures[0]}; the zip has {_folders(z.zip)}")
        old, new = masks
        odd = [n for n in pictures if n.count(old) != 1]
        if odd:
            raise ValueError(f"params.masks {masks!r}: {old!r} must occur exactly once in a picture's member name, "
                             f"and occurs {odd[0].count(old)} times in {odd[0]}"
                             + (f" (and not once in {len(odd) - 1} more)" if len(odd) > 1 else ""))
        pairs = [(n, n.replace(old, new)) for n in pictures]
        matched += len(pairs)
        alone += [f"{n} (no member {m})" for n, m in pairs if m not in members]
        pairs = [(n, m) for n, m in pairs if m in members]
        stated, refused = _measure(z, [members[m] for _, m in pairs])
        if refused:
            listed = "; ".join(f"{n} {why}" for n, why in list(refused.items())[:LISTED])
            raise ValueError(f"of the {len(pairs)} masks of {url} that params.glob and params.masks choose, "
                             f"{len(refused)} are not masks this snippet reads: {listed}"
                             + (f"; ... ({len(refused)} in all)" if len(refused) > LISTED else "")
                             + ". A mask is a PNG by its first bytes, whatever its name. Choose a params.glob that "
                             "does not match their pictures (a macOS sidecar ._<name> is avoided by a pattern for "
                             "the first character, images/[0-9]*.png)")
        found += [Plane(z, members[n], members[m], *stated[m]) for n, m in pairs]

    if not found:
        raise ValueError(f"none of the {matched} files that params.glob chooses has a mask by params.masks "
                         f"{masks!r}: {'; '.join(alone[:LISTED])}" + ("; ..." if len(alone) > LISTED else ""))
    if alone and unpaired != "skip":
        raise ValueError(f"{len(alone)} of the {matched} files that params.glob chooses have no mask by "
                         f"params.masks {masks!r}: {'; '.join(alone[:LISTED])}"
                         + ("; ..." if len(alone) > LISTED else "")
                         + ". Choose a params.glob that does not match them, or give unpaired: skip, which leaves "
                         "a picture without a mask out of both arrays")
    rest = found
    left = f"; {len(alone)} of the {matched} files have no mask and are left out (unpaired: skip)" if alone else ""
    if skip_fitting is not None:
        rest = [i for i in found if not any(i.h <= s[0] and i.w <= s[1] for s in skip_fitting)]
        fitting = " or ".join(f"{s[0]}x{s[1]}" for s in skip_fitting)
        left += f"; {len(found) - len(rest)} of the {len(found)} fit params.skip_fitting {fitting} and are left out"
        if not rest:
            raise ValueError(f"no picture is left: all fit params.skip_fitting {fitting}; {_sizes(found)}")
    if canvas is None:
        raise ValueError(f"params.canvas is required: [height, width] of every plane; {_sizes(rest)}{left}. "
                         f"Pictures larger than the canvas raise, or are left out with skip_larger: true. {CLASSES}")
    H, W = canvas
    larger = [i for i in rest if i.h > H or i.w > W]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of the pictures are larger than params.canvas {H}x{W}, e.g. "
                         f"{larger[0].name(False)} ({larger[0].h}x{larger[0].w}); {_sizes(rest)}{left}. Nothing is "
                         "cropped: give a canvas that holds them, or skip_larger: true to leave them out of the "
                         f"array. {CLASSES}")
    chosen = [i for i in rest if i.h <= H and i.w <= W]
    if not chosen:
        raise ValueError(f"no picture is left: all {len(larger)} are larger than params.canvas {H}x{W}; "
                         f"{_sizes(rest)}{left}")
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but the urls, params.glob, params.masks and the size params "
                         f"choose {len(chosen)} pictures (of {matched} the glob matches{left}; on canvas {H}x{W} "
                         f"{_fill_share(chosen, (H, W))} of the array is fill)")
    if array == "pictures":
        return _Planes(chosen, (H, W), fill or 0, rgb, dtype or "uint8", None, 0)
    if values is None:
        raise ValueError(f"params.values is required for array: masks: 'binary' or 'ids'. {CHOICE}. The "
                         f"{len(chosen)} masks are, by their PNG headers, {_kinds(chosen)}; "
                         f"{min(SAMPLED, len(chosen))} of them were decoded and hold: {_sampled(chosen)}")
    if values == "ids":
        low = [i for i in chosen if not i.kind.endswith(", 8 bit")]
        if low:
            raise ValueError(f"values: ids, but {len(low)} of the {len(chosen)} masks have fewer than 8 bits a "
                             f"sample, e.g. {low[0].name(True)} ({low[0].kind}); the masks are {_kinds(chosen)}. A "
                             "1 bit mask holds 0 and 1, background and foreground, and no ids: values: binary "
                             "reads it")
    return _Planes(chosen, (H, W), 0, False, "uint8", values, 128 if threshold is None else threshold)
